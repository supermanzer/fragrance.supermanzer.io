"""The run's monotonic deadline, which stops a run the SDKs' retry loops would not."""

import json
from unittest.mock import patch

import httpx
from anthropic import Anthropic
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from fragrance.ai_providers.anthropic_provider import AnthropicProvider
from fragrance.deadline import (
    RUN_SOFT_TIME_LIMIT,
    LLM_CALLS_PER_ATTEMPT,
    DeadlineProvider,
    LLMCallBudgetExceeded,
    check_deadline,
    clear_deadline,
    start_deadline,
)
from fragrance.models import (
    AIModelConfig,
    FragranceConfig,
    PreferenceProfile,
    RecommendationRun,
)
from fragrance.search import run_discovery_searches, searxng_search, verify_candidates
from fragrance.tasks import STALE_RUN_TIMEOUT_MESSAGE, monthly_fragrance_run
from fragrance.tests.support.factories import active_subscription_for
from fragrance.tests.support.llm_fakes import _VALID_PROFILE_RESPONSE, _FakeProvider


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

    def test_the_call_budget_is_sixteen_and_the_next_call_is_refused_unsent(self) -> None:
        self.assertEqual(LLM_CALLS_PER_ATTEMPT, 16)
        inner = _FakeProvider(response={"ok": True})
        provider = DeadlineProvider(provider=inner)
        kwargs = {"prompt": "p", "tool_name": "t", "description": "d", "schema": {}, "max_tokens": 1}
        for _ in range(16):
            provider.generate_structured(**kwargs)
        with self.assertRaises(LLMCallBudgetExceeded):
            provider.generate_structured(**kwargs)
        self.assertEqual(len(inner.calls), 16)

    def test_a_failed_call_still_spends_budget(self) -> None:
        inner = _FakeProvider(response={"ok": True})
        provider = DeadlineProvider(provider=inner, max_calls=2)
        kwargs = {"prompt": "p", "tool_name": "t", "description": "d", "schema": {}, "max_tokens": 1}
        with patch.object(inner, "generate_structured", side_effect=RuntimeError("down")):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    provider.generate_structured(**kwargs)
            with self.assertRaises(LLMCallBudgetExceeded):
                provider.generate_structured(**kwargs)

    def test_each_attempt_gets_its_own_budget(self) -> None:
        inner = _FakeProvider(response={"ok": True})
        kwargs = {"prompt": "p", "tool_name": "t", "description": "d", "schema": {}, "max_tokens": 1}
        for _ in range(2):
            provider = DeadlineProvider(provider=inner, max_calls=3)
            for _ in range(3):
                provider.generate_structured(**kwargs)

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
        active_subscription_for(self.user)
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
                 "input": _VALID_PROFILE_RESPONSE}
            ],
        }
        return httpx.Response(200, content=json.dumps(body), headers={"content-type": "application/json"})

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
            patch("fragrance.tasks.send_run_failure_notice.delay"),
        ):
            monthly_fragrance_run(user_id=self.user.id, run_id=run.id)

        self.assertEqual(self.sends, 2)  # the SDK retried past the signal and succeeded
        discovery.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.error_message, STALE_RUN_TIMEOUT_MESSAGE)

    def test_an_sdk_error_after_the_deadline_is_recorded_as_the_timeout(self) -> None:
        run = RecommendationRun.objects.create(user=self.user, status="pending")

        def late_failure(**kwargs: object) -> list[dict]:
            self.clock.now += RUN_SOFT_TIME_LIMIT + 1
            raise RuntimeError("connection error after retries")

        with (
            patch("fragrance.deadline.time.monotonic", self.clock),
            patch("fragrance.tasks.registry.build_provider", return_value=_FakeProvider(response=_VALID_PROFILE_RESPONSE)),
            patch("fragrance.tasks.run_discovery_searches", side_effect=late_failure),
            patch("fragrance.tasks.send_run_failure_notice.delay"),
        ):
            monthly_fragrance_run(user_id=self.user.id, run_id=run.id)

        run.refresh_from_db()
        self.assertEqual(run.error_message, STALE_RUN_TIMEOUT_MESSAGE)

    def test_the_deadline_does_not_leak_into_the_next_task(self) -> None:
        run = RecommendationRun.objects.create(user=self.user, status="pending")
        with (
            patch("fragrance.tasks.registry.get_active_config", side_effect=RuntimeError("boom")),
            patch("fragrance.tasks.send_run_failure_notice.delay"),
        ):
            with self.assertRaises(RuntimeError):
                monthly_fragrance_run(user_id=self.user.id, run_id=run.id)
        with patch("fragrance.deadline.time.monotonic", return_value=10**9):
            check_deadline()


class RetryQueryVariationTests(TestCase):
    def setUp(self) -> None:
        user = User.objects.create_user(username="dave", password="x")
        self.user = user
        self.profile = PreferenceProfile.objects.create(
            user=user, loved_notes="a", liked_notes="b", disliked_notes="c",
            search_angle_1="angle one", search_angle_2="angle two",
        )

    def _pagenos(self, *, attempt: int) -> list[int]:
        with patch("fragrance.search.searxng_search", return_value=[]) as search:
            run_discovery_searches(user_id=self.user.id, profile_id=self.profile.id, attempt=attempt)
        return [call.kwargs["pageno"] for call in search.call_args_list]

    def test_the_first_attempt_asks_for_the_first_page(self) -> None:
        self.assertEqual(self._pagenos(attempt=1), [1, 1, 1])

    def test_a_retry_attempt_asks_for_a_later_page(self) -> None:
        self.assertEqual(self._pagenos(attempt=3), [3, 3, 3])

    def test_the_page_reaches_searxng_only_when_it_is_not_the_first(self) -> None:
        for pageno, expected in ((1, None), (3, "3")):
            with patch("fragrance.search.requests.get") as get:
                get.return_value.status_code = 200
                get.return_value.json.return_value = {"results": []}
                searxng_search(query="oud", pageno=pageno)
            self.assertEqual(get.call_args.kwargs["params"].get("pageno"), expected)
