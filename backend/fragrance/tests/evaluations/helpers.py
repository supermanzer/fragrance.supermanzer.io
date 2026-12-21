"""Shared builders and fakes for the evaluation tests."""

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from fragrance.models import Fragrance, FragranceEvaluation, PreferenceProfile
from fragrance.tests.support.factories import active_subscription_for
from rest_framework.test import APIClient

CONFIG = SimpleNamespace(family="anthropic", model_id="test-model", supports_enum_enforcement=True)


def subscribed_user(*, username: str) -> User:
    user = User.objects.create_user(username=username, password="pw12345!")
    active_subscription_for(user)
    return user


def client_for(*, user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def own(*, user: User, name: str, house: str, status: str = "own", notes: str = "") -> Fragrance:
    return Fragrance.objects.create(user=user, name=name, house=house, status=status, notes=notes)


def profile_for(*, user: User) -> PreferenceProfile:
    return PreferenceProfile.objects.create(
        user=user,
        loved_notes="oud, amber",
        liked_notes="citrus",
        disliked_notes="aquatic",
        owns_list=[],
        search_angle_1="a",
        search_angle_2="b",
    )


def evaluation_for(*, user: User, **fields: object) -> FragranceEvaluation:
    return FragranceEvaluation.objects.create(user=user, query=fields.pop("query", "sauvage"), **fields)


class SequenceProvider:
    """Answers each call with the next response (an Exception instance is raised)."""

    def __init__(self, *responses: object) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def generate_structured(
        self, *, prompt: str, tool_name: str, description: str, schema: dict, max_tokens: int
    ) -> dict:
        self.calls.append({"prompt": prompt, "tool_name": tool_name, "schema": schema})
        response = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(response, Exception):
            raise response
        return response


def good_answer(**overrides: object) -> dict:
    answer: dict = {
        "would_enjoy": "likely",
        "enjoy_reasoning": "Warm and woody, which matches the loved notes.",
        "duplicates": [],
        "summary": "A good fit.",
    }
    answer.update(overrides)
    return answer


def patched_provider(provider: object):
    """Resolves the active model to `provider` for the evaluation tasks."""
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(patch("fragrance.tasks.registry.get_active_config", return_value=CONFIG))
    stack.enter_context(patch("fragrance.tasks.registry.build_provider", return_value=provider))
    return stack


SAUVAGE_RESULTS = [
    {
        "title": "Sauvage Dior cologne - a fragrance for men 2015",
        "url": "https://www.fragrantica.com/perfume/Dior/Sauvage-31861.html",
        "content": "Dior launches its new fragrance Sauvage with bergamot and ambroxan.",
    },
    {
        "title": "Sauvage Eau de Parfum Dior - Basenotes",
        "url": "https://basenotes.net/fragrances/sauvage-edp",
        "content": "Sauvage Eau de Parfum by Dior, a softer take.",
    },
    {
        "title": "Sauvage by Rampage Records",
        "url": "https://parfumo.com/Perfumes/Rampage/sauvage",
        "content": "Sauvage by Rampage, an unrelated indie scent.",
    },
]
