"""The run's monotonic deadline, which stops a run the SDKs' retry loops would not."""

import json
from unittest.mock import patch

import httpx
from anthropic import Anthropic
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from .ai_providers.anthropic_provider import AnthropicProvider
from .deadline import (
    _deadline,
    RUN_SOFT_TIME_LIMIT,
    DeadlineProvider,
    check_deadline,
    clear_deadline,
    start_deadline,
)
from .models import AIModelConfig, FragranceConfig, PreferenceProfile, RecommendationRun
from .search import searxng_search, verify_candidates
from .tasks import RUN_TIMEOUT_MESSAGE, monthly_fragrance_run

_PROFILE_RESPONSE = {
    "loved_notes": "oud, amber",
    "liked_notes": "citrus",
    "disliked_notes": "aquatic",
    "owns_list": ["Aventus"],
    "search_angle_1": "niche oud fragrances",
    "search_angle_2": "amber fragrances 2026",
}


class _FakeProvider:
    def __init__(self, *, response: dict) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate_structured(
        self, *, prompt: str, tool_name: str, description: str, schema: dict, max_tokens: int
    ) -> dict:
        self.calls.append({"prompt": prompt, "tool_name": tool_name})
        return self.response


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class DeadlineHelperTests(SimpleTestCase):
    def setUp(self) -> None:
        self.clock = _Clock()
        patcher = patch("fragrance.deadline.time.monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(clear_deadline)

    def test_no_deadline_set_never_raises(self) -> None:
        clear_deadline()
        self.clock.now += 10**6
        check_deadline()

    def test_raises_only_once_the_limit_has_passed(self) -> None:
        start_deadline()
        self.clock.now += RUN_SOFT_TIME_LIMIT - 1
        check_deadline()
        self.clock.now += 1
        with self.assertRaises(SoftTimeLimitExceeded):
            check_deadline()

    def test_the_wrapped_provider_is_not_called_after_the_deadline(self) -> None:
        inner = _FakeProvider(response={"ok": True})
        provider = DeadlineProvider(provider=inner)
        start_deadline()
        kwargs = {"prompt": "p", "tool_name": "t", "description": "d", "schema": {}, "max_tokens": 1}
        self.assertEqual(provider.generate_structured(**kwargs), {"ok": True})
        self.clock.now += RUN_SOFT_TIME_LIMIT
        with self.assertRaises(SoftTimeLimitExceeded):
            provider.generate_structured(**kwargs)
        self.assertEqual(len(inner.calls), 1)

    def test_searches_and_verification_refuse_to_start_after_the_deadline(self) -> None:
        start_deadline()
        self.clock.now += RUN_SOFT_TIME_LIMIT
        with patch("fragrance.search.requests.get") as get:
            with self.assertRaises(SoftTimeLimitExceeded):
                searxng_search(query="oud")
            with self.assertRaises(SoftTimeLimitExceeded):
                verify_candidates(
                    user_id=1,
                    run_id=1,
                    candidates=[{"name": "A", "house": "H"}],
                    profile=PreferenceProfile(),
                    provider=_FakeProvider(response={}),
                )
        get.assert_not_called()


class DeadlineThreadContextTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", password="x")
        self.run_row = RecommendationRun.objects.create(user=self.user, status="running")
        self.addCleanup(clear_deadline)

    def test_worker_threads_of_verification_see_the_run_deadline(self) -> None:
        start_deadline()
        seen: list[bool] = []

        def search(query: str, num_results: int = 5) -> list[dict]:
            seen.append(_deadline.get() is not None)
            return [{"title": "A review", "url": "https://example.com/a", "content": ""}]

        with (
            patch("fragrance.search.searxng_search", side_effect=search),
            patch("fragrance.search.build_known_fragrances", return_value=[]),
        ):
            verify_candidates(
                user_id=self.user.id,
                run_id=self.run_row.id,
                candidates=[{"name": "A", "house": "H"}],
                profile=PreferenceProfile(),
                provider=_FakeProvider(response={}),
                backups=[],
            )
        self.assertEqual(seen, [True])


class DeadlineThroughTheSdkTests(TestCase):
    """The real Anthropic SDK absorbs the soft-limit signal; the deadline still stops the run."""

    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()
        AIModelConfig.objects.create(
            family="anthropic", model_id="claude-haiku-4-5-20251001",
            is_active=True, supports_enum_enforcement=True,
        )
        self.user = User.objects.create_user(username="dave", password="x")
        FragranceConfig.objects.create(user=self.user, recipient_email="dave@example.com")
        self.clock = _Clock()
        self.sends = 0

    def _handler(self, request: httpx.Request) -> httpx.Response:
        self.sends += 1
        if self.sends == 1:
            # The run's 20 minutes elapse during this call, and Celery's signal
            # lands inside the SDK's send, exactly where it is swallowed.
            self.clock.now += RUN_SOFT_TIME_LIMIT + 5
            raise SoftTimeLimitExceeded()
        body = {
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": "claude-haiku-4-5-20251001", "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [
                {"type": "tool_use", "id": "tu_1", "name": "create_profile",
                 "input": _PROFILE_RESPONSE}
            ],
        }
        return httpx.Response(200, content=json.dumps(body), headers={"content-type": "application/json"})

    def _run_as_final_attempt(self, *, run: RecommendationRun) -> None:
        monthly_fragrance_run.push_request(retries=monthly_fragrance_run.max_retries)
        try:
            with self.assertRaises(SoftTimeLimitExceeded):
                monthly_fragrance_run(user_id=self.user.id, run_id=run.id)
        finally:
            monthly_fragrance_run.pop_request()

    def test_a_signal_swallowed_by_the_sdk_still_ends_the_run_at_the_next_step(self) -> None:
        provider = AnthropicProvider(model_id="claude-haiku-4-5-20251001", api_key="k")
        provider._client = Anthropic(
            api_key="k",
            http_client=httpx.Client(transport=httpx.MockTransport(self._handler)),
            max_retries=2,
        )
        run = RecommendationRun.objects.create(user=self.user, status="pending")

        with (
            patch("fragrance.deadline.time.monotonic", self.clock),
            patch("time.sleep"),
            patch("fragrance.tasks.registry.build_provider", return_value=provider),
            patch("fragrance.tasks.run_discovery_searches") as discovery,
        ):
            self._run_as_final_attempt(run=run)

        self.assertEqual(self.sends, 2)  # the SDK retried past the signal and succeeded
        discovery.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.error_message, RUN_TIMEOUT_MESSAGE)

    def test_an_sdk_error_after_the_deadline_is_recorded_as_the_timeout(self) -> None:
        run = RecommendationRun.objects.create(user=self.user, status="pending")

        def late_failure(**kwargs: object) -> list[dict]:
            self.clock.now += RUN_SOFT_TIME_LIMIT + 1
            raise RuntimeError("connection error after retries")

        with (
            patch("fragrance.deadline.time.monotonic", self.clock),
            patch("fragrance.tasks.registry.build_provider", return_value=_FakeProvider(response=_PROFILE_RESPONSE)),
            patch("fragrance.tasks.run_discovery_searches", side_effect=late_failure),
        ):
            monthly_fragrance_run.push_request(retries=monthly_fragrance_run.max_retries)
            try:
                with self.assertRaises(RuntimeError):
                    monthly_fragrance_run(user_id=self.user.id, run_id=run.id)
            finally:
                monthly_fragrance_run.pop_request()

        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.error_message, RUN_TIMEOUT_MESSAGE)

    def test_a_non_final_overrun_still_retries_with_a_fresh_deadline(self) -> None:
        run = RecommendationRun.objects.create(user=self.user, status="pending")

        def late_failure(**kwargs: object) -> list[dict]:
            self.clock.now += RUN_SOFT_TIME_LIMIT + 1
            raise RuntimeError("slow")

        with (
            patch("fragrance.deadline.time.monotonic", self.clock),
            patch("fragrance.tasks.registry.build_provider", return_value=_FakeProvider(response=_PROFILE_RESPONSE)),
            patch("fragrance.tasks.run_discovery_searches", side_effect=late_failure),
            patch.object(monthly_fragrance_run, "retry", side_effect=RuntimeError("retried")) as retry,
        ):
            with self.assertRaises(RuntimeError):
                monthly_fragrance_run(user_id=self.user.id, run_id=run.id)

        retry.assert_called_once()
        run.refresh_from_db()
        self.assertEqual(run.status, "running")

    def test_the_deadline_does_not_leak_into_the_next_task(self) -> None:
        run = RecommendationRun.objects.create(user=self.user, status="pending")
        with patch("fragrance.tasks.registry.get_active_config", side_effect=RuntimeError("boom")):
            monthly_fragrance_run.push_request(retries=monthly_fragrance_run.max_retries)
            try:
                with self.assertRaises(RuntimeError):
                    monthly_fragrance_run(user_id=self.user.id, run_id=run.id)
            finally:
                monthly_fragrance_run.pop_request()
        with patch("fragrance.deadline.time.monotonic", return_value=10**9):
            check_deadline()
