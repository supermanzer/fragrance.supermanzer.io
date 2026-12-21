"""EVALUATION_DAILY_CAP: parsing, evaluation_allowed, and the 429 it produces."""

import os
import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from config.settings import _parse_evaluation_daily_cap
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from fragrance.models import FragranceEvaluation
from fragrance.services import QuotaResult, evaluation_allowed
from fragrance.tests.evaluations.helpers import client_for, evaluation_for, subscribed_user


def _age(*, evaluation: FragranceEvaluation, hours: float) -> None:
    FragranceEvaluation.objects.filter(pk=evaluation.pk).update(created_at=timezone.now() - timedelta(hours=hours))


class ParseCapTests(TestCase):
    def test_unset_or_blank_means_no_cap(self) -> None:
        for raw in (None, "", "   "):
            self.assertIsNone(_parse_evaluation_daily_cap(raw=raw))

    def test_non_negative_integers(self) -> None:
        self.assertEqual(_parse_evaluation_daily_cap(raw="0"), 0)
        self.assertEqual(_parse_evaluation_daily_cap(raw=" 12 "), 12)

    def test_anything_else_fails_startup(self) -> None:
        for raw in ("-1", "abc", "1.5", "1e3", "none", "None", "٣", "5 5"):
            with self.subTest(raw=raw), self.assertRaises(ImproperlyConfigured):
                _parse_evaluation_daily_cap(raw=raw)

    def test_settings_module_refuses_to_load_with_a_bad_env_value(self) -> None:
        env = {**os.environ, "EVALUATION_DAILY_CAP": "-3"}
        done = subprocess.run(
            [sys.executable, "-c", "import config.settings"], env=env, capture_output=True, text=True
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("EVALUATION_DAILY_CAP", done.stderr)

    def test_settings_module_reads_a_good_env_value(self) -> None:
        env = {**os.environ, "EVALUATION_DAILY_CAP": "7"}
        done = subprocess.run(
            [sys.executable, "-c", "import config.settings as s; print(s.EVALUATION_DAILY_CAP)"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(done.stdout.strip().splitlines()[-1], "7")

    def test_the_shipped_default_is_no_cap(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "EVALUATION_DAILY_CAP"}
        done = subprocess.run(
            [sys.executable, "-c", "import config.settings as s; print(s.EVALUATION_DAILY_CAP)"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(done.stdout.strip().splitlines()[-1], "None")


class EvaluationAllowedTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="quota", password="pw12345!")

    @override_settings(EVALUATION_DAILY_CAP=None)
    def test_none_never_blocks_and_does_not_count(self) -> None:
        for _ in range(40):
            evaluation_for(user=self.user, status="done")
        with self.assertNumQueries(0):
            result = evaluation_allowed(user=self.user)
        self.assertEqual(result, QuotaResult(allowed=True, limit=None, used=0, resets_at=None))

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_cap_blocks_the_next_one_within_24_hours_and_reports_when_a_slot_frees(self) -> None:
        older = evaluation_for(user=self.user, status="done")
        newer = evaluation_for(user=self.user, status="done")
        _age(evaluation=older, hours=10)
        _age(evaluation=newer, hours=1)
        older.refresh_from_db()

        result = evaluation_allowed(user=self.user)

        self.assertFalse(result.allowed)
        self.assertEqual((result.limit, result.used), (2, 2))
        self.assertEqual(result.resets_at, older.created_at + timedelta(hours=24))

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_under_the_cap_is_allowed(self) -> None:
        evaluation_for(user=self.user, status="done")
        result = evaluation_allowed(user=self.user)
        self.assertEqual((result.allowed, result.used, result.resets_at), (True, 1, None))

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_rows_leave_the_window_after_24_hours(self) -> None:
        rows = [evaluation_for(user=self.user, status="done") for _ in range(2)]
        self.assertFalse(evaluation_allowed(user=self.user).allowed)
        _age(evaluation=rows[0], hours=24.5)
        result = evaluation_allowed(user=self.user)
        self.assertTrue(result.allowed)
        self.assertEqual(result.used, 1)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_failed_rows_count(self) -> None:
        evaluation_for(user=self.user, status="failed")
        self.assertFalse(evaluation_allowed(user=self.user).allowed)

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_the_slot_frees_when_enough_old_rows_have_expired_not_the_oldest_alone(self) -> None:
        rows = [evaluation_for(user=self.user, status="done") for _ in range(3)]
        for row, hours in zip(rows, (20, 10, 1)):
            _age(evaluation=row, hours=hours)
        rows[1].refresh_from_db()
        result = evaluation_allowed(user=self.user)
        self.assertEqual((result.used, result.allowed), (3, False))
        # Three counted against a cap of two: two must expire, so it is the second oldest.
        self.assertEqual(result.resets_at, rows[1].created_at + timedelta(hours=24))

    @override_settings(EVALUATION_DAILY_CAP=0)
    def test_zero_blocks_everything_with_no_reset_time(self) -> None:
        result = evaluation_allowed(user=self.user)
        self.assertEqual(result, QuotaResult(allowed=False, limit=0, used=0, resets_at=None))
        evaluation_for(user=self.user, status="done")
        self.assertIsNone(evaluation_allowed(user=self.user).resets_at)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_the_cap_is_per_user(self) -> None:
        other = User.objects.create_user(username="quota2", password="pw12345!")
        evaluation_for(user=other, status="done")
        self.assertTrue(evaluation_allowed(user=self.user).allowed)
        self.assertFalse(evaluation_allowed(user=other).allowed)


class QuotaApiTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = subscribed_user(username="qa")
        self.client = client_for(user=self.user)
        self.url = reverse("evaluation-list")

    def _post(self):
        with patch("fragrance.tasks.lookup_evaluation_candidates.apply_async", return_value=SimpleNamespace(id="t")):
            return self.client.post(self.url, {"query": "sauvage"}, format="json")

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_the_third_evaluation_is_a_429_with_limit_used_and_resets_at(self) -> None:
        first = evaluation_for(user=self.user, status="done")
        evaluation_for(user=self.user, status="done")
        _age(evaluation=first, hours=5)
        first.refresh_from_db()

        response = self._post()

        self.assertEqual(response.status_code, 429)
        body = response.json()
        self.assertEqual((body["limit"], body["used"]), (2, 2))
        self.assertEqual(body["code"], "evaluation_quota_exceeded")
        self.assertTrue(body["detail"])
        self.assertEqual(
            timezone.datetime.fromisoformat(body["resets_at"].replace("Z", "+00:00")),
            first.created_at + timedelta(hours=24),
        )
        self.assertEqual(FragranceEvaluation.objects.filter(user=self.user).count(), 2)

    @override_settings(EVALUATION_DAILY_CAP=2)
    def test_requests_are_allowed_up_to_the_cap_then_blocked_then_freed_by_the_window(self) -> None:
        self.assertEqual(self._post().status_code, 202)
        FragranceEvaluation.objects.filter(user=self.user).update(status="done")
        self.assertEqual(self._post().status_code, 202)
        FragranceEvaluation.objects.filter(user=self.user).update(status="done")
        self.assertEqual(self._post().status_code, 429)

        oldest = FragranceEvaluation.objects.filter(user=self.user).order_by("created_at").first()
        _age(evaluation=oldest, hours=25)
        self.assertEqual(self._post().status_code, 202)

    @override_settings(EVALUATION_DAILY_CAP=0)
    def test_zero_blocks_the_endpoint(self) -> None:
        response = self._post()
        self.assertEqual(response.status_code, 429)
        self.assertEqual((response.json()["limit"], response.json()["resets_at"]), (0, None))

    @override_settings(EVALUATION_DAILY_CAP=None)
    def test_no_cap_never_blocks_however_many_have_run(self) -> None:
        for _ in range(25):
            evaluation_for(user=self.user, status="done")
        self.assertEqual(self._post().status_code, 202)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_confirm_is_not_charged_again(self) -> None:
        evaluation = evaluation_for(
            user=self.user,
            status="awaiting_confirmation",
            candidates=[{"name": "Sauvage", "house": "Dior", "source_url": "", "snippet": ""}],
        )
        with patch("fragrance.tasks.evaluate_confirmed_fragrance.apply_async", return_value=SimpleNamespace(id="t")):
            response = self.client.post(
                reverse("evaluation-confirm", args=[evaluation.pk]), {"candidate_index": 0}, format="json"
            )
        self.assertEqual(response.status_code, 202)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_one_users_usage_does_not_limit_another(self) -> None:
        evaluation_for(user=subscribed_user(username="qb"), status="done")
        self.assertEqual(self._post().status_code, 202)

    @override_settings(EVALUATION_DAILY_CAP=1)
    def test_in_flight_conflict_is_distinguishable_from_the_quota_429(self) -> None:
        evaluation_for(user=self.user, status="looking_up")
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("limit", response.json())
