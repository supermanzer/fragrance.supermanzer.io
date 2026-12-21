"""/api/v1/evaluations/: auth, subscription gate, state machine, isolation, guards."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from fragrance.models import FragranceEvaluation
from django.test import override_settings
from fragrance.services import EVALUATION_IN_FLIGHT_MAX_AGE, EVALUATION_QUEUE_EXPIRES_SECONDS
from fragrance.views import FailOpenScopedRateThrottle
from fragrance.tests.evaluations.helpers import client_for, evaluation_for, own, subscribed_user
from kombu.exceptions import OperationalError
from rest_framework.test import APIClient

CANDIDATES = [
    {"name": "Sauvage", "house": "Dior", "source_url": "https://www.fragrantica.com/s", "snippet": "Bergamot."},
    {"name": "Sauvage", "house": "Rampage", "source_url": "", "snippet": ""},
]


def _lookup_delay():
    return patch("fragrance.tasks.lookup_evaluation_candidates.apply_async", return_value=SimpleNamespace(id="t-look"))


def _evaluate_delay():
    return patch("fragrance.tasks.evaluate_confirmed_fragrance.apply_async", return_value=SimpleNamespace(id="t-eval"))


class _Base(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = subscribed_user(username="alice")
        self.client = client_for(user=self.user)
        self.list_url = reverse("evaluation-list")

    def _detail(self, *, evaluation: FragranceEvaluation) -> str:
        return reverse("evaluation-detail", args=[evaluation.pk])

    def _confirm_url(self, *, evaluation: FragranceEvaluation) -> str:
        return reverse("evaluation-confirm", args=[evaluation.pk])

    def _awaiting(self, *, user: User | None = None) -> FragranceEvaluation:
        return evaluation_for(user=user or self.user, status="awaiting_confirmation", candidates=CANDIDATES)


class AuthTests(_Base):
    def test_every_endpoint_requires_authentication(self) -> None:
        anonymous = APIClient()
        evaluation = self._awaiting()
        calls = [
            anonymous.get(self.list_url),
            anonymous.post(self.list_url, {"query": "sauvage"}, format="json"),
            anonymous.get(self._detail(evaluation=evaluation)),
            anonymous.delete(self._detail(evaluation=evaluation)),
            anonymous.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json"),
        ]
        self.assertEqual([c.status_code for c in calls], [401] * 5)
        self.assertTrue(FragranceEvaluation.objects.filter(pk=evaluation.pk).exists())

    def test_spending_endpoints_need_an_active_subscription_but_reading_does_not(self) -> None:
        lapsed = User.objects.create_user(username="lapsed", password="pw12345!")
        client = client_for(user=lapsed)
        evaluation = self._awaiting(user=lapsed)

        with _lookup_delay() as delay:
            create = client.post(self.list_url, {"query": "sauvage"}, format="json")
        confirm = client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")

        self.assertEqual((create.status_code, confirm.status_code), (402, 402))
        self.assertEqual(create.json()["code"], "subscription_required")
        self.assertEqual(confirm.json()["code"], "subscription_required")
        delay.assert_not_called()
        evaluation.refresh_from_db()
        self.assertEqual(evaluation.status, "awaiting_confirmation")
        self.assertEqual(client.get(self.list_url).status_code, 200)
        self.assertEqual(client.get(self._detail(evaluation=evaluation)).status_code, 200)
        self.assertEqual(client.delete(self._detail(evaluation=evaluation)).status_code, 204)

    def test_staff_bypass_the_subscription_gate(self) -> None:
        staff = User.objects.create_user(username="staff", password="pw12345!", is_staff=True)
        with _lookup_delay():
            response = client_for(user=staff).post(self.list_url, {"query": "sauvage"}, format="json")
        self.assertEqual(response.status_code, 202)

    def test_staff_bypass_the_gate_on_confirm_too(self) -> None:
        staff = User.objects.create_user(username="staff2", password="pw12345!", is_staff=True)
        evaluation = self._awaiting(user=staff)
        with _evaluate_delay():
            response = client_for(user=staff).post(
                self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json"
            )
        self.assertEqual(response.status_code, 202)


class CreateTests(_Base):
    def test_create_queues_the_lookup_and_returns_the_row(self) -> None:
        with _lookup_delay() as delay:
            response = self.client.post(self.list_url, {"query": "  Dior   Sauvage "}, format="json")

        self.assertEqual(response.status_code, 202)
        evaluation = FragranceEvaluation.objects.get(user=self.user)
        self.assertEqual(response.json()["id"], evaluation.id)
        self.assertEqual(response.json()["status"], "looking_up")
        self.assertEqual(evaluation.query, "Dior Sauvage")
        self.assertEqual(evaluation.celery_task_id, "t-look")
        delay.assert_called_once_with(
            kwargs={"evaluation_id": evaluation.id, "user_id": self.user.id}, expires=EVALUATION_QUEUE_EXPIRES_SECONDS
        )

    def test_invalid_queries_are_400_and_create_nothing(self) -> None:
        for body in ({}, {"query": ""}, {"query": "a"}, {"query": "x" * 201}, {"query": "!g :fr"}, {"query": 5}, {"query": None}):
            cache.clear()
            with self.subTest(body=body), _lookup_delay() as delay:
                response = self.client.post(self.list_url, body, format="json")
                self.assertEqual(response.status_code, 400)
                delay.assert_not_called()
        self.assertEqual(FragranceEvaluation.objects.count(), 0)

    def test_broker_down_marks_the_row_failed_and_does_not_block_the_next_try(self) -> None:
        with patch("fragrance.tasks.lookup_evaluation_candidates.apply_async", side_effect=OperationalError("down")):
            response = self.client.post(self.list_url, {"query": "sauvage"}, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(FragranceEvaluation.objects.get(user=self.user).status, "failed")
        with _lookup_delay():
            self.assertEqual(self.client.post(self.list_url, {"query": "sauvage"}, format="json").status_code, 202)

    def test_throttled_after_the_scope_limit_with_the_rate_limited_body(self) -> None:
        with patch.object(FailOpenScopedRateThrottle, "cache", LocMemCache("eval-throttle", {})), patch.object(
            FailOpenScopedRateThrottle, "THROTTLE_RATES", {"evaluate": "1/min"}
        ), _lookup_delay():
            first = self.client.post(self.list_url, {"query": "sauvage"}, format="json")
            FragranceEvaluation.objects.filter(user=self.user).update(status="done")
            second = self.client.post(self.list_url, {"query": "aventus"}, format="json")
            polls = [self.client.get(self.list_url).status_code for _ in range(5)]
        self.assertEqual((first.status_code, second.status_code), (202, 429))
        self.assertEqual(second.json()["code"], "rate_limited")
        self.assertNotIn("limit", second.json())
        self.assertEqual(polls, [200] * 5)


class InFlightTests(_Base):
    def _post(self, *, client: APIClient | None = None):
        with _lookup_delay():
            return (client or self.client).post(self.list_url, {"query": "sauvage"}, format="json")

    def test_second_start_while_one_is_in_flight_is_409_and_has_no_limit_field(self) -> None:
        for in_flight in ("looking_up", "evaluating"):
            with self.subTest(status=in_flight):
                FragranceEvaluation.objects.all().delete()
                evaluation_for(user=self.user, status=in_flight)
                response = self._post()
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "evaluation_in_progress")
                self.assertNotIn("limit", response.json())
                self.assertEqual(FragranceEvaluation.objects.count(), 1)

    def test_a_row_waiting_for_the_user_does_not_block_a_new_search(self) -> None:
        self._awaiting()
        self.assertEqual(self._post().status_code, 202)

    def test_finished_rows_do_not_block(self) -> None:
        evaluation_for(user=self.user, status="done")
        evaluation_for(user=self.user, status="failed")
        self.assertEqual(self._post().status_code, 202)

    def test_another_users_in_flight_row_does_not_block(self) -> None:
        evaluation_for(user=subscribed_user(username="bob"), status="looking_up")
        self.assertEqual(self._post().status_code, 202)

    def test_a_stranded_row_stops_blocking_and_is_failed(self) -> None:
        stuck = evaluation_for(user=self.user, status="evaluating")
        FragranceEvaluation.objects.filter(pk=stuck.pk).update(
            state_changed_at=timezone.now() - EVALUATION_IN_FLIGHT_MAX_AGE - timedelta(minutes=1)
        )
        self.assertEqual(self._post().status_code, 202)
        stuck.refresh_from_db()
        self.assertEqual(stuck.status, "failed")


class ConfirmTests(_Base):
    def test_confirm_by_index_takes_identity_and_description_from_the_stored_candidate(self) -> None:
        evaluation = self._awaiting()
        with _evaluate_delay() as delay:
            response = self.client.post(
                self._confirm_url(evaluation=evaluation),
                # Fields the client must not be able to set are ignored.
                {"candidate_index": 0, "name": "Hacked", "house": "Hacked", "description": "Hacked"},
                format="json",
            )

        self.assertEqual(response.status_code, 202)
        evaluation.refresh_from_db()
        self.assertEqual((evaluation.status, evaluation.name, evaluation.house), ("evaluating", "Sauvage", "Dior"))
        self.assertEqual(evaluation.source_url, "https://www.fragrantica.com/s")
        self.assertEqual(evaluation.description, "Bergamot.")
        self.assertTrue(evaluation.description_grounded)
        self.assertEqual(evaluation.name_slug, "sauvage")
        self.assertEqual(evaluation.celery_task_id, "t-eval")
        delay.assert_called_once_with(
            kwargs={"evaluation_id": evaluation.id, "user_id": self.user.id}, expires=EVALUATION_QUEUE_EXPIRES_SECONDS
        )

    def test_manual_entry_is_ungrounded(self) -> None:
        evaluation = self._awaiting()
        with _evaluate_delay():
            response = self.client.post(
                self._confirm_url(evaluation=evaluation),
                {"manual": {"name": "Aventus", "house": "Creed"}},
                format="json",
            )
        self.assertEqual(response.status_code, 202)
        evaluation.refresh_from_db()
        self.assertEqual((evaluation.name, evaluation.house, evaluation.source_url), ("Aventus", "Creed", ""))
        self.assertFalse(evaluation.description_grounded)

    def test_invalid_selections_are_400_and_leave_the_row_alone(self) -> None:
        evaluation = self._awaiting()
        bodies = [
            {},
            {"candidate_index": 2},
            {"candidate_index": -1},
            {"candidate_index": "x"},
            {"candidate_index": True},
            {"candidate_index": 0, "manual": {"name": "A B", "house": ""}},
            {"manual": {"name": "", "house": ""}},
            {"manual": {"name": "Evil https://evil.example", "house": ""}},
            {"manual": {"name": "Fine", "house": "see evil.com/x"}},
            {"manual": {"name": "x" * 101, "house": ""}},
            {"manual": "Aventus"},
        ]
        for body in bodies:
            cache.clear()  # eleven posts would otherwise trip the 10/min throttle
            with self.subTest(body=body), _evaluate_delay() as delay:
                response = self.client.post(self._confirm_url(evaluation=evaluation), body, format="json")
                self.assertEqual(response.status_code, 400)
                delay.assert_not_called()
        evaluation.refresh_from_db()
        self.assertEqual(evaluation.status, "awaiting_confirmation")
        self.assertEqual(evaluation.name, "")

    def test_confirm_in_any_other_state_is_409(self) -> None:
        for state in ("looking_up", "evaluating", "done", "failed"):
            with self.subTest(status=state), _evaluate_delay() as delay:
                evaluation = evaluation_for(user=self.user, status=state, candidates=CANDIDATES)
                response = self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "invalid_state")
                delay.assert_not_called()
                evaluation.refresh_from_db()
                self.assertEqual(evaluation.status, state)

    def test_double_confirm_queues_one_task(self) -> None:
        evaluation = self._awaiting()
        with _evaluate_delay() as delay:
            statuses = [
                self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json").status_code
                for _ in range(2)
            ]
        self.assertEqual(statuses, [202, 409])
        self.assertEqual(delay.call_count, 1)

    def test_broker_down_returns_the_row_to_awaiting_so_the_user_can_retry(self) -> None:
        evaluation = self._awaiting()
        with patch("fragrance.tasks.evaluate_confirmed_fragrance.apply_async", side_effect=OperationalError("down")):
            response = self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")
        self.assertEqual(response.status_code, 503)
        evaluation.refresh_from_db()
        self.assertEqual(evaluation.status, "awaiting_confirmation")
        self.assertEqual((evaluation.name, evaluation.house, evaluation.description), ("", "", ""))
        with _evaluate_delay():
            retry = self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")
        self.assertEqual(retry.status_code, 202)

    def test_non_numeric_id_is_404_not_500(self) -> None:
        response = self.client.post("/api/v1/evaluations/abc/confirm/", {"candidate_index": 0}, format="json")
        self.assertEqual(response.status_code, 404)

    def test_confirm_is_409_while_another_row_is_in_flight(self) -> None:
        evaluation_for(user=self.user, status="evaluating")
        waiting = self._awaiting()
        with _evaluate_delay() as delay:
            response = self.client.post(self._confirm_url(evaluation=waiting), {"candidate_index": 0}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "evaluation_in_progress")
        delay.assert_not_called()
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "awaiting_confirmation")

    def test_confirm_ignores_another_users_in_flight_row(self) -> None:
        evaluation_for(user=subscribed_user(username="bob"), status="evaluating")
        with _evaluate_delay():
            response = self.client.post(
                self._confirm_url(evaluation=self._awaiting()), {"candidate_index": 0}, format="json"
            )
        self.assertEqual(response.status_code, 202)

    def test_confirm_clears_a_stranded_in_flight_row_instead_of_blocking(self) -> None:
        stuck = evaluation_for(user=self.user, status="evaluating")
        FragranceEvaluation.objects.filter(pk=stuck.pk).update(
            state_changed_at=timezone.now() - EVALUATION_IN_FLIGHT_MAX_AGE - timedelta(minutes=1)
        )
        with _evaluate_delay():
            response = self.client.post(
                self._confirm_url(evaluation=self._awaiting()), {"candidate_index": 0}, format="json"
            )
        self.assertEqual(response.status_code, 202)
        stuck.refresh_from_db()
        self.assertEqual(stuck.status, "failed")

    def test_a_deleted_row_cannot_be_confirmed(self) -> None:
        evaluation = self._awaiting()
        self.assertEqual(self.client.delete(self._detail(evaluation=evaluation)).status_code, 204)
        with _evaluate_delay():
            response = self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")
        self.assertEqual(response.status_code, 404)

    def test_an_empty_candidate_list_can_only_be_confirmed_manually(self) -> None:
        evaluation = evaluation_for(user=self.user, status="awaiting_confirmation", candidates=[])
        with _evaluate_delay():
            by_index = self.client.post(self._confirm_url(evaluation=evaluation), {"candidate_index": 0}, format="json")
            manual = self.client.post(
                self._confirm_url(evaluation=evaluation), {"manual": {"name": "Aventus"}}, format="json"
            )
        self.assertEqual((by_index.status_code, manual.status_code), (400, 202))


class IsolationTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.other = subscribed_user(username="mallory")
        self.theirs = evaluation_for(
            user=self.other, status="awaiting_confirmation", candidates=CANDIDATES, query="secret query"
        )

    def test_another_users_evaluation_is_a_404_everywhere_and_untouched(self) -> None:
        with _evaluate_delay() as delay:
            responses = [
                self.client.get(self._detail(evaluation=self.theirs)),
                self.client.post(self._confirm_url(evaluation=self.theirs), {"candidate_index": 0}, format="json"),
                self.client.delete(self._detail(evaluation=self.theirs)),
            ]
        self.assertEqual([r.status_code for r in responses], [404, 404, 404])
        delay.assert_not_called()
        self.theirs.refresh_from_db()
        self.assertEqual((self.theirs.status, self.theirs.name), ("awaiting_confirmation", ""))

    def test_the_list_and_its_candidates_never_include_other_users_rows(self) -> None:
        mine = self._awaiting()
        body = self.client.get(self.list_url).json()
        self.assertEqual([row["id"] for row in body], [mine.id])
        self.assertNotIn("secret query", str(body))

    def test_collection_match_never_names_another_users_fragrance(self) -> None:
        theirs = own(user=self.other, name="Aventus", house="Creed")
        mine = evaluation_for(user=self.user, status="done")
        self.assertIsNone(self.client.get(self._detail(evaluation=mine)).json()["collection_match"])
        self.assertTrue(theirs.pk)


class ReadAndDeleteTests(_Base):
    def test_list_is_newest_first_and_delete_removes_only_that_row(self) -> None:
        first = evaluation_for(user=self.user, status="done", query="first")
        second = evaluation_for(user=self.user, status="done", query="second")
        self.assertEqual([r["id"] for r in self.client.get(self.list_url).json()], [second.id, first.id])

        self.assertEqual(self.client.delete(self._detail(evaluation=second)).status_code, 204)
        self.assertEqual([r["id"] for r in self.client.get(self.list_url).json()], [first.id])

    def test_delete_hides_the_row_but_keeps_it(self) -> None:
        evaluation = evaluation_for(user=self.user, status="done")
        self.client.delete(self._detail(evaluation=evaluation))
        self.assertEqual(self.client.get(self._detail(evaluation=evaluation)).status_code, 404)
        evaluation.refresh_from_db()
        self.assertIsNotNone(evaluation.hidden_at)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_delete_then_create_at_the_cap_is_still_429(self) -> None:
        evaluation = evaluation_for(user=self.user, status="done")
        self.client.delete(self._detail(evaluation=evaluation))
        with _lookup_delay():
            response = self.client.post(self.list_url, {"query": "sauvage"}, format="json")
        self.assertEqual(response.status_code, 429)

    def test_deleting_an_in_flight_row_is_409_and_leaves_it_visible(self) -> None:
        for state in ("looking_up", "evaluating"):
            with self.subTest(status=state):
                FragranceEvaluation.objects.filter(user=self.user).delete()
                evaluation = evaluation_for(user=self.user, status=state)
                response = self.client.delete(self._detail(evaluation=evaluation))
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "evaluation_in_progress")
                evaluation.refresh_from_db()
                self.assertIsNone(evaluation.hidden_at)
                self.assertEqual(self.client.get(self._detail(evaluation=evaluation)).status_code, 200)

    def test_delete_is_204_for_every_settled_status(self) -> None:
        for state in ("awaiting_confirmation", "done", "failed"):
            with self.subTest(status=state):
                evaluation = evaluation_for(user=self.user, status=state)
                self.assertEqual(self.client.delete(self._detail(evaluation=evaluation)).status_code, 204)
                evaluation.refresh_from_db()
                self.assertIsNotNone(evaluation.hidden_at)

    def test_reads_release_a_stranded_row(self) -> None:
        stuck = evaluation_for(user=self.user, status="looking_up")
        FragranceEvaluation.objects.filter(pk=stuck.pk).update(
            state_changed_at=timezone.now() - EVALUATION_IN_FLIGHT_MAX_AGE - timedelta(minutes=1)
        )
        self.assertEqual(self.client.get(self._detail(evaluation=stuck)).json()["status"], "failed")
        other = evaluation_for(user=self.user, status="evaluating")
        FragranceEvaluation.objects.filter(pk=other.pk).update(
            state_changed_at=timezone.now() - EVALUATION_IN_FLIGHT_MAX_AGE - timedelta(minutes=1)
        )
        statuses = {r["id"]: r["status"] for r in self.client.get(self.list_url).json()}
        self.assertEqual(statuses[other.id], "failed")

    def test_payload_shape_for_a_finished_evaluation(self) -> None:
        owned = own(user=self.user, name="Aventus", house="Creed")
        evaluation = evaluation_for(
            user=self.user,
            status="done",
            name="Sauvage",
            house="Dior",
            would_enjoy="likely",
            enjoy_reasoning="Fits.",
            summary="Good.",
            is_duplicative=True,
            duplicates=[{"fragrance_id": owned.id, "name": "Aventus", "house": "Creed", "overlap": "high", "reason": "Same."}],
            profile_missing=True,
            previously_recommended=True,
        )
        body = self.client.get(self._detail(evaluation=evaluation)).json()
        self.assertEqual(
            sorted(body),
            sorted(
                [
                    "id", "query", "status", "candidates", "name", "house", "source_url", "description_grounded",
                    "would_enjoy", "enjoy_reasoning", "summary", "is_duplicative", "duplicates",
                    "already_in_collection", "collection_match", "previously_recommended", "profile_missing",
                    "error_message", "created_at",
                ]
            ),
        )
        self.assertEqual(body["duplicates"][0]["name"], "Aventus")
        self.assertTrue(body["profile_missing"])
        self.assertTrue(body["previously_recommended"])

    def test_unfinished_evaluation_has_a_null_verdict(self) -> None:
        evaluation = evaluation_for(user=self.user)
        self.assertIsNone(self.client.get(self._detail(evaluation=evaluation)).json()["would_enjoy"])

    def test_error_message_is_generic_for_the_owner_and_real_for_staff(self) -> None:
        evaluation = evaluation_for(user=self.user, status="failed", error_message="internal detail")
        owner_body = self.client.get(self._detail(evaluation=evaluation)).json()
        self.assertNotIn("internal", owner_body["error_message"])
        self.assertTrue(owner_body["error_message"])

        staff = User.objects.create_user(username="staff2", password="pw12345!", is_staff=True)
        own_row = evaluation_for(user=staff, status="failed", error_message="internal detail")
        staff_body = client_for(user=staff).get(self._detail(evaluation=own_row)).json()
        self.assertEqual(staff_body["error_message"], "internal detail")

    def test_a_row_that_did_not_fail_never_shows_an_error(self) -> None:
        evaluation = evaluation_for(user=self.user, status="done", error_message="stale text")
        self.assertEqual(self.client.get(self._detail(evaluation=evaluation)).json()["error_message"], "")
