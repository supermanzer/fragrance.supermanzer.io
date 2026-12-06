"""
fragrance/deadline.py

A monotonic wall-clock deadline for one pipeline run. Celery's soft time limit
arrives as a SoftTimeLimitExceeded exception raised wherever the worker happens
to be, and the Anthropic and OpenAI SDKs retry on any Exception, so a signal
that lands inside an SDK call is absorbed and the run carries on. The pipeline
therefore checks this deadline itself, between steps and before every LLM and
search call, and raises SoftTimeLimitExceeded from code that is not inside an
SDK retry loop.
"""

import time
from contextvars import ContextVar

from celery.exceptions import SoftTimeLimitExceeded

from .ai_providers.base import StructuredLLMProvider

RUN_SOFT_TIME_LIMIT = 1200

# Model calls one attempt may make. The worst legitimate attempt is 15 (profile, extraction,
# selection, up to 10 replacement asks, 2 email asks); this bounds a runaway loop, not normal use.
LLM_CALLS_PER_ATTEMPT = 16


class LLMCallBudgetExceeded(Exception):
    """
    One attempt asked for more model calls than LLM_CALLS_PER_ATTEMPT. Not a CandidateCountError
    or StructuredOutputError, so no per-step fallback absorbs it; it ends the retry chain (a retry
    would repeat the same spend). The message is constant: it reaches run.error_message.
    """

    def __init__(self) -> None:
        super().__init__("The run made more AI model calls than one attempt allows.")

_deadline: ContextVar[float | None] = ContextVar("run_deadline", default=None)


def start_deadline(*, seconds: float = RUN_SOFT_TIME_LIMIT) -> None:
    _deadline.set(time.monotonic() + seconds)


def clear_deadline() -> None:
    _deadline.set(None)


def deadline_passed() -> bool:
    limit = _deadline.get()
    return limit is not None and time.monotonic() >= limit


def check_deadline() -> None:
    """Raises SoftTimeLimitExceeded once the run's deadline has passed; no-op when none is set."""
    if deadline_passed():
        raise SoftTimeLimitExceeded()


class DeadlineProvider:
    """
    Wraps a provider for one attempt: the deadline is checked before every model call, and the
    calls are counted against max_calls. A failed call still counts: it was still paid for.
    """

    def __init__(
        self, *, provider: StructuredLLMProvider, max_calls: int = LLM_CALLS_PER_ATTEMPT
    ) -> None:
        self._provider = provider
        self._max_calls = max_calls
        self._calls = 0

    def generate_structured(
        self,
        *,
        prompt: str,
        tool_name: str,
        description: str,
        schema: dict,
        max_tokens: int,
    ) -> dict:
        check_deadline()
        if self._calls >= self._max_calls:
            raise LLMCallBudgetExceeded()
        self._calls += 1
        return self._provider.generate_structured(
            prompt=prompt,
            tool_name=tool_name,
            description=description,
            schema=schema,
            max_tokens=max_tokens,
        )
