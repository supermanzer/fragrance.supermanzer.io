"""
Where main's pre-filter pipeline meets the retry chain: dedup exhaustion ends a
chain at once, other pipeline failures wait for the next day, and neither path
may lose the run's time limit or reach across users.
"""

from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from fragrance.llm import DedupExhaustedError, generate_email_content
from fragrance.models import (
    AIModelConfig,
    FragranceConfig,
    PreferenceProfile,
    Recommendation,
    RecommendationRun,
    Subscription,
)
from fragrance.services import MAX_RUN_RETRIES, quota_snapshot, record_run_failure
from fragrance.tasks import (
    STALE_RUN_TIMEOUT_MESSAGE,
    fail_run_and_notify,
    monthly_fragrance_run,
    retry_failed_runs,
    send_run_failure_notice,
)
from fragrance.tests.support.factories import active_subscription_for


class _RaisingOnReask:
    """First email answer is unusable (forcing the re-ask); the re-ask raises `error`."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    def generate_structured(
        self, *, prompt: str, tool_name: str, description: str, schema: dict, max_tokens: int
    ) -> dict:
        self.calls += 1
        if self.calls == 1:
            return {"intro": "", "rationales": []}
        raise self.error


def _profile(*, user: User) -> PreferenceProfile:
    return PreferenceProfile.objects.create(
        user=user, loved_notes="oud", liked_notes="", disliked_notes="",
        owns_list=[], search_angle_1="a", search_angle_2="b",
    )


class FinalFailureChainTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", email="dave@example.com", password="x")
        active_subscription_for(self.user)
        FragranceConfig.objects.create(user=self.user, recipient_email="dave@example.com")

    def _running_run(self) -> RecommendationRun:
        return RecommendationRun.objects.create(user=self.user, status="running")

    def test_a_final_failure_ends_the_chain_on_the_first_attempt(self) -> None:
        run = self._running_run()

        with (
            patch("fragrance.tasks.send_run_failure_notice.delay") as notice,
            patch("fragrance.tasks.send_operator_run_exhausted_alert.delay") as alert,
        ):
            outcome = fail_run_and_notify(run_id=run.id, error_message="x", final=True)

        run.refresh_from_db()
        self.assertEqual(outcome, "exhausted")
        self.assertEqual((run.status, run.retry_state, run.next_retry_at), ("failed", "exhausted", None))
        notice.assert_called_once_with(run_id=run.id, kind="exhausted")
        alert.assert_called_once_with(run_id=run.id)
        with patch("fragrance.tasks.monthly_fragrance_run.delay") as delay:
            self.assertEqual(retry_failed_runs(), 0)
        delay.assert_not_called()

    def test_a_lapsed_user_is_stopped_even_when_the_failure_is_final(self) -> None:
        run = self._running_run()
        Subscription.objects.filter(user=self.user).update(status="none", access_expires_at=None)

        self.assertEqual(record_run_failure(run_id=run.id, error_message="x", final=True), "stopped")

    def test_final_failures_burn_no_allowance_but_two_of_them_use_up_the_grace(self) -> None:
        subscription = Subscription.objects.get(user=self.user)
        record_run_failure(run_id=self._running_run().id, error_message="x", final=True)

        first = quota_snapshot(user=self.user, subscription=subscription)
        self.assertEqual((first["runs_used"], first["can_trigger"]), (0, True))

        record_run_failure(run_id=self._running_run().id, error_message="x", final=True)

        second = quota_snapshot(user=self.user, subscription=subscription)
        self.assertEqual((second["runs_used"], second["can_trigger"]), (0, False))

    def test_a_scheduled_retry_blocks_a_second_run_and_burns_no_allowance(self) -> None:
        record_run_failure(run_id=self._running_run().id, error_message="x")

        snapshot = quota_snapshot(user=self.user, subscription=Subscription.objects.get(user=self.user))

        self.assertEqual((snapshot["runs_used"], snapshot["can_trigger"]), (0, False))

    def test_the_exhausted_email_claims_several_tries_only_when_there_were_several(self) -> None:
        for attempt, expected in ((1, False), (MAX_RUN_RETRIES + 1, True)):
            with self.subTest(attempt=attempt):
                run = RecommendationRun.objects.create(
                    user=self.user, status="failed", retry_state="exhausted", attempt=attempt
                )

                send_run_failure_notice(run_id=run.id, kind="exhausted")

                message = mail.outbox[-1]
                for body in (message.body, message.alternatives[0][0]):
                    self.assertEqual("several times" in body, expected)


class RunTaskBoundaryTests(TestCase):
    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()
        AIModelConfig.objects.create(
            family="anthropic", model_id="claude-haiku-4-5-20251001",
            is_active=True, supports_enum_enforcement=True,
        )
        self.user = User.objects.create_user(username="dave", password="x")
        active_subscription_for(self.user)
        self.profile = _profile(user=self.user)
        self.run = RecommendationRun.objects.create(user=self.user, status="running", profile=self.profile)
        self.pick = Recommendation.objects.create(
            user=self.user, run=self.run, name="Aventus", house="Creed", status="confirmed", rationale=""
        )

    def test_the_email_re_ask_does_not_swallow_the_soft_time_limit(self) -> None:
        provider = _RaisingOnReask(error=SoftTimeLimitExceeded())

        with self.assertRaises(SoftTimeLimitExceeded):
            generate_email_content(
                user_id=self.user.id, run_id=self.run.id,
                verified_picks=[{"name": "Aventus", "house": "Creed", "status": "confirmed"}],
                provider=provider,
            )

        self.assertEqual(provider.calls, 2)

    def test_an_ordinary_re_ask_failure_is_still_absorbed(self) -> None:
        generate_email_content(
            user_id=self.user.id, run_id=self.run.id,
            verified_picks=[{"name": "Aventus", "house": "Creed", "status": "confirmed"}],
            provider=_RaisingOnReask(error=TimeoutError()),
        )

        self.run.refresh_from_db()
        self.assertTrue(self.run.intro)

    def test_an_overrun_during_the_email_step_is_recorded_as_a_timeout(self) -> None:
        with (
            patch("fragrance.tasks.registry.build_provider", return_value=_RaisingOnReask(error=SoftTimeLimitExceeded())),
            patch("fragrance.tasks._resolve_profile", return_value=self.profile),
            patch("fragrance.tasks.run_discovery_searches", return_value=[]),
            patch("fragrance.tasks.extract_fragrances", return_value=[]),
            patch("fragrance.tasks.build_candidate_pool", return_value=[]),
            patch("fragrance.tasks.select_candidates", return_value=([], [])),
            patch("fragrance.tasks.verify_candidates", return_value=[]),
            patch("fragrance.tasks.send_recommendation_email.delay") as send,
        ):
            monthly_fragrance_run(user_id=self.user.id, run_id=self.run.id)

        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.error_message), ("failed", STALE_RUN_TIMEOUT_MESSAGE))
        self.assertEqual(self.run.retry_state, "scheduled")
        send.assert_not_called()

    def test_another_users_run_id_is_refused_and_left_untouched(self) -> None:
        other = User.objects.create_user(username="frank", password="x")

        with self.assertRaises(RecommendationRun.DoesNotExist):
            monthly_fragrance_run(user_id=other.id, run_id=self.run.id)

        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "running")
        self.assertTrue(Recommendation.objects.filter(pk=self.pick.pk).exists())

    def test_dedup_exhaustion_ends_the_chain_through_the_task(self) -> None:
        with (
            patch("fragrance.tasks.registry.build_provider", return_value=object()),
            patch("fragrance.tasks._resolve_profile", side_effect=DedupExhaustedError("exhausted")),
        ):
            with self.assertRaises(DedupExhaustedError):
                monthly_fragrance_run(user_id=self.user.id, run_id=self.run.id)

        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.retry_state), ("failed", "exhausted"))

    def test_a_blown_call_budget_ends_the_chain_through_the_task(self) -> None:
        from fragrance.deadline import LLMCallBudgetExceeded

        with (
            patch("fragrance.tasks.registry.build_provider", return_value=object()),
            patch("fragrance.tasks._resolve_profile", side_effect=LLMCallBudgetExceeded()),
        ):
            with self.assertRaises(LLMCallBudgetExceeded):
                monthly_fragrance_run(user_id=self.user.id, run_id=self.run.id)

        self.run.refresh_from_db()
        self.assertEqual((self.run.status, self.run.retry_state), ("failed", "exhausted"))
        self.assertNotIn("\n", self.run.error_message)

    def test_a_blown_budget_on_an_email_reask_is_not_swallowed(self) -> None:
        from fragrance.deadline import LLMCallBudgetExceeded

        class _SecondCallOverBudget:
            calls = 0

            def generate_structured(self, **kwargs: object) -> dict:
                type(self).calls += 1
                if type(self).calls == 1:
                    return {"intro": "Hi.", "rationales": [{"name": "Aventus", "rationale": ""}]}
                raise LLMCallBudgetExceeded()

        with self.assertRaises(LLMCallBudgetExceeded):
            generate_email_content(
                user_id=self.user.id,
                run_id=self.run.id,
                verified_picks=[{"name": "Aventus", "house": "Creed", "status": "confirmed"}],
                provider=_SecondCallOverBudget(),
            )
        self.assertEqual(_SecondCallOverBudget.calls, 2)
