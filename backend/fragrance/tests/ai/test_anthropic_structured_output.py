"""
Request/response behaviour of AnthropicProvider's two modes (forced tool vs
output_config.format), the registry's threading of the per-model mode, the
verification harness in format mode, and the activation guard on
AIModelConfig. All with fake clients: nothing here reaches the Anthropic API.
"""

import json
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import anthropic
import httpx
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth.models import User
from fragrance.ai_providers import registry
from fragrance.ai_providers.anthropic_provider import (
    STRUCTURED_OUTPUT_EFFORT,
    STRUCTURED_OUTPUT_THINKING_HEADROOM_TOKENS,
    AnthropicProvider,
    _to_output_format_schema,
)
from fragrance.ai_providers.base import StructuredOutputError, StructuredOutputRefusal
from fragrance.ai_providers.verification import (
    CheckResult,
    persist_verification_results,
    run_verification_checks,
)
from fragrance.llm import CANDIDATES_SCHEMA, build_email_content_tool_schema
from fragrance.models import AIModelConfig
from fragrance.tests.support.llm_fakes import (
    _VALID_PROFILE_RESPONSE,
    _VALID_REPLACEMENT_RESPONSE,
    _ScriptedProviderWithErrors,
    _valid_candidates_response,
    _valid_email_content_response,
    _valid_extraction_response,
)

OPUS_5_5 = "claude-opus-5-5"
SONNET_5_5 = "claude-sonnet-5-5"
HAIKU_4_5 = "claude-haiku-4-5-20251001"

SCHEMA = {
    "type": "object",
    "properties": {
        "names": {
            "type": "array",
            "minItems": 5,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "rank": {"type": "integer"}},
                "required": ["name"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["names"],
}


def _text_response(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="hmm"),
            SimpleNamespace(type="text", text=text),
        ],
        stop_reason=stop_reason,
    )


def _bad_request(message: str = "forced tool use not supported") -> anthropic.BadRequestError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(400, request=request, json={"error": {"message": "bad"}})
    return anthropic.BadRequestError(message, response=response, body=None)


def _provider(*, structured_output_format: bool, response: object) -> tuple[AnthropicProvider, MagicMock]:
    provider = AnthropicProvider(
        model_id=OPUS_5_5,
        api_key="k",
        structured_output_format=structured_output_format,
    )
    client = MagicMock()
    client.messages.create.return_value = response
    provider._client = client
    return provider, client


def _generate(provider: AnthropicProvider, schema: dict = SCHEMA) -> dict:
    return provider.generate_structured(
        prompt="do it",
        tool_name="do_thing",
        description="Does the thing.",
        schema=schema,
        max_tokens=512,
    )


class FormatModeRequestTests(TestCase):
    def test_request_uses_output_config_and_no_tool_or_sampling_parameters(self) -> None:
        provider, client = _provider(
            structured_output_format=True, response=_text_response('{"names": []}')
        )
        _generate(provider)

        kwargs = client.messages.create.call_args.kwargs
        for forbidden in ("tools", "tool_choice", "temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(forbidden, kwargs)
        self.assertEqual(kwargs["model"], OPUS_5_5)
        self.assertEqual(kwargs["messages"], [{"role": "user", "content": "do it"}])
        output_config = kwargs["output_config"]
        self.assertEqual(output_config["effort"], STRUCTURED_OUTPUT_EFFORT)
        self.assertEqual(output_config["format"]["type"], "json_schema")

    def test_max_tokens_gets_thinking_headroom(self) -> None:
        provider, client = _provider(
            structured_output_format=True, response=_text_response("{}")
        )
        _generate(provider)
        self.assertEqual(
            client.messages.create.call_args.kwargs["max_tokens"],
            512 + STRUCTURED_OUTPUT_THINKING_HEADROOM_TOKENS,
        )

    def test_schema_is_normalized_on_a_copy_with_description_attached(self) -> None:
        original = deepcopy(SCHEMA)
        provider, client = _provider(
            structured_output_format=True, response=_text_response("{}")
        )
        _generate(provider)

        sent = client.messages.create.call_args.kwargs["output_config"]["format"]["schema"]
        self.assertEqual(SCHEMA, original)
        self.assertEqual(sent["description"], "Does the thing.")
        self.assertIs(sent["additionalProperties"], False)
        self.assertEqual(sent["required"], ["names", "summary"])
        names = sent["properties"]["names"]
        self.assertNotIn("minItems", names)
        self.assertNotIn("maxItems", names)
        self.assertIs(names["items"]["additionalProperties"], False)
        self.assertEqual(names["items"]["required"], ["name", "rank"])

    def test_every_pipeline_schema_normalizes_without_unsupported_keywords(self) -> None:
        schemas = [
            CANDIDATES_SCHEMA,
            build_email_content_tool_schema(confirmed_names=["Aventus"]),
        ]
        for schema in schemas:
            normalized = json.dumps(_to_output_format_schema(schema=schema))
            self.assertNotIn("minItems", normalized)
            self.assertNotIn("maxItems", normalized)
        email = _to_output_format_schema(
            schema=build_email_content_tool_schema(confirmed_names=["Aventus"])
        )
        self.assertIn("Aventus", json.dumps(email))


class ForcedToolModeUnchangedTests(TestCase):
    def test_default_mode_still_forces_tool_choice_and_sends_no_output_config(self) -> None:
        response = SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", input={"foo": "bar"})],
            stop_reason="tool_use",
        )
        provider, client = _provider(structured_output_format=False, response=response)
        result = _generate(provider)

        self.assertEqual(result, {"foo": "bar"})
        kwargs = client.messages.create.call_args.kwargs
        self.assertEqual(kwargs["tool_choice"], {"type": "tool", "name": "do_thing"})
        self.assertNotIn("output_config", kwargs)
        self.assertEqual(kwargs["max_tokens"], 512)


class FormatModeResponseTests(TestCase):
    def test_parses_json_from_text_block_after_thinking_block(self) -> None:
        provider, _ = _provider(
            structured_output_format=True, response=_text_response('{"names": [], "summary": "x"}')
        )
        self.assertEqual(_generate(provider), {"names": [], "summary": "x"})

    def test_max_tokens_stop_reason_raises(self) -> None:
        provider, _ = _provider(
            structured_output_format=True,
            response=_text_response('{"names": [', stop_reason="max_tokens"),
        )
        with self.assertRaisesRegex(StructuredOutputError, "max_tokens"):
            _generate(provider)

    def test_refusal_stop_reason_raises(self) -> None:
        provider, _ = _provider(
            structured_output_format=True,
            response=_text_response("I can't help with that.", stop_reason="refusal"),
        )
        with self.assertRaisesRegex(StructuredOutputRefusal, "refusal"):
            _generate(provider)

    def test_refusal_is_a_final_run_exception_and_other_stops_are_not(self) -> None:
        from fragrance.tasks import FINAL_RUN_EXCEPTIONS

        self.assertTrue(issubclass(StructuredOutputRefusal, FINAL_RUN_EXCEPTIONS))
        self.assertFalse(issubclass(StructuredOutputError, FINAL_RUN_EXCEPTIONS))

    def test_call_logs_stop_reason_and_output_tokens_only(self) -> None:
        response = _text_response('{"names": []}')
        response.usage = SimpleNamespace(output_tokens=321)
        provider, _ = _provider(structured_output_format=True, response=response)
        with self.assertLogs("fragrance.ai_providers.anthropic_provider", "INFO") as logs:
            _generate(provider)
        line = logs.output[0]
        self.assertIn("output_tokens=321", line)
        self.assertIn("stop_reason=end_turn", line)
        self.assertNotIn("names", line)

    def test_missing_text_block_raises(self) -> None:
        response = SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking="hmm")], stop_reason="end_turn"
        )
        provider, _ = _provider(structured_output_format=True, response=response)
        with self.assertRaisesRegex(StructuredOutputError, "No text block"):
            _generate(provider)

    def test_invalid_json_raises(self) -> None:
        provider, _ = _provider(
            structured_output_format=True, response=_text_response("not json")
        )
        with self.assertRaisesRegex(StructuredOutputError, "not valid JSON"):
            _generate(provider)

    def test_non_object_json_raises(self) -> None:
        provider, _ = _provider(structured_output_format=True, response=_text_response("[1]"))
        with self.assertRaisesRegex(StructuredOutputError, "not a JSON object"):
            _generate(provider)


class RegistryModeThreadingTests(TestCase):
    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()

    def _mode(self, **fields: object) -> bool:
        config = AIModelConfig(family="anthropic", **fields)
        provider = registry.build_provider(config=config)
        return provider._structured_output_format

    @override_settings(ANTHROPIC_API_KEY="sk-test")
    def test_known_rejecting_models_use_format_mode_without_the_flag(self) -> None:
        for model_id in (
            OPUS_5_5,
            SONNET_5_5,
            "claude-fable-5-2",
            "claude-mythos-5-2",
            "claude-fable-5-1",
            "claude-mythos-5-1",
            "claude-sonnet-5-5-20261201",
        ):
            with self.subTest(model_id=model_id):
                self.assertTrue(self._mode(model_id=model_id))

    @override_settings(ANTHROPIC_API_KEY="sk-test")
    def test_accepting_models_stay_in_forced_tool_mode(self) -> None:
        for model_id in (
            HAIKU_4_5,
            "claude-haiku-5-5",
            "claude-sonnet-5",
            "claude-opus-5",
            "claude-opus-5-50",
            "claude-fable-5-10",
        ):
            with self.subTest(model_id=model_id):
                self.assertFalse(self._mode(model_id=model_id))

    @override_settings(ANTHROPIC_API_KEY="sk-test")
    def test_flag_forces_format_mode_for_an_unlisted_model(self) -> None:
        self.assertTrue(
            self._mode(model_id="claude-future-6", requires_structured_output_format=True)
        )

    @override_settings(OPENAI_API_KEY="sk-test")
    def test_flag_is_ignored_for_other_families(self) -> None:
        config = AIModelConfig(
            family="openai", model_id="gpt-4.1-mini", requires_structured_output_format=True
        )
        self.assertFalse(config.uses_structured_output_format)
        self.assertIsNotNone(registry.build_provider(config=config))


_RESPONSES_BY_TOOL = {
    "create_profile": _VALID_PROFILE_RESPONSE,
    "extract_fragrances": _valid_extraction_response(),
    "select_candidates": _valid_candidates_response(),
    "select_replacement": _VALID_REPLACEMENT_RESPONSE,
    "generate_email_content": _valid_email_content_response(),
}


class VerificationFormatModeTests(TestCase):
    def test_400_naming_a_format_mode_feature_is_definitive_in_format_mode(self) -> None:
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={
                tool: _bad_request("output_config.effort: not supported for this model")
                for tool in _RESPONSES_BY_TOOL
            }
        )
        results = run_verification_checks(provider=provider, structured_output_format=True)

        self.assertEqual(len(results), 5)
        for result in results:
            self.assertFalse(result.passed)
            self.assertFalse(result.inconclusive, result.label)
            self.assertIn("output_config.effort", result.detail)

    def test_unrelated_400_stays_inconclusive_in_format_mode(self) -> None:
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={
                tool: _bad_request("Your credit balance is too low to access the API.")
                for tool in _RESPONSES_BY_TOOL
            }
        )
        results = run_verification_checks(provider=provider, structured_output_format=True)
        for result in results:
            self.assertTrue(result.inconclusive, result.label)

    def test_unrelated_400_cannot_reset_the_active_rows_flags(self) -> None:
        AIModelConfig.objects.all().delete()
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=timezone.now(),
            verified_structured_output_format=True,
            supports_enum_enforcement=True,
            supports_strict_schema=True,
            is_active=True,
        )
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={
                tool: _bad_request("anthropic-workspace-id header is required")
                for tool in _RESPONSES_BY_TOOL
            }
        )
        results = run_verification_checks(provider=provider, structured_output_format=True)
        outcome = persist_verification_results(
            family="anthropic",
            model_id=OPUS_5_5,
            results=results,
            structured_output_format=True,
        )
        self.assertEqual(outcome.status, "inconclusive")
        config.refresh_from_db()
        self.assertTrue(config.supports_enum_enforcement)
        self.assertTrue(config.supports_strict_schema)

    def test_openai_400_detail_stays_generic(self) -> None:
        import openai

        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        response = httpx.Response(400, request=request, json={"error": {"message": "x"}})
        exc = openai.BadRequestError("key sk-abcdef1234567890 rejected", response=response, body=None)
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={tool: exc for tool in _RESPONSES_BY_TOOL}
        )
        results = run_verification_checks(provider=provider)
        for result in results:
            self.assertNotIn("sk-abcdef", result.detail)

    def test_failed_persist_on_active_unverified_format_row_resets_flags(self) -> None:
        AIModelConfig.objects.all().delete()
        config = AIModelConfig.objects.create(family="anthropic", model_id=SONNET_5_5)
        AIModelConfig.objects.filter(pk=config.pk).update(
            is_active=True, supports_enum_enforcement=True, supports_strict_schema=True
        )
        results = [
            CheckResult(label=label, passed=False, detail="schema violation")
            for label in _RESPONSES_BY_TOOL
        ]
        outcome = persist_verification_results(
            family="anthropic",
            model_id=SONNET_5_5,
            results=results,
            structured_output_format=True,
        )
        self.assertEqual(outcome.status, "partial_fail")
        config.refresh_from_db()
        self.assertTrue(config.is_active)
        self.assertFalse(config.supports_enum_enforcement)
        self.assertFalse(config.supports_strict_schema)

    def test_400_on_non_enum_check_stays_inconclusive_in_tool_mode(self) -> None:
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={**_RESPONSES_BY_TOOL, "create_profile": _bad_request()}
        )
        results = run_verification_checks(provider=provider)
        profile = next(result for result in results if result.label == "profile")
        self.assertTrue(profile.inconclusive)

    def test_non_400_failure_is_still_inconclusive_in_format_mode(self) -> None:
        provider = _ScriptedProviderWithErrors(
            responses_by_tool={**_RESPONSES_BY_TOOL, "create_profile": ConnectionError("down")}
        )
        results = run_verification_checks(provider=provider, structured_output_format=True)
        profile = next(result for result in results if result.label == "profile")
        self.assertTrue(profile.inconclusive)

    def test_full_pass_in_format_mode_is_persisted_and_unlocks_activation(self) -> None:
        AIModelConfig.objects.all().delete()
        config = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        provider = _ScriptedProviderWithErrors(responses_by_tool=_RESPONSES_BY_TOOL)
        results = run_verification_checks(provider=provider, structured_output_format=True)
        outcome = persist_verification_results(
            family="anthropic",
            model_id=OPUS_5_5,
            results=results,
            structured_output_format=True,
        )
        self.assertEqual(outcome.status, "full_pass")
        config.refresh_from_db()
        self.assertIsNotNone(config.verified_at)
        self.assertIs(config.verified_structured_output_format, True)
        self.assertTrue(config.supports_enum_enforcement)
        config.is_active = True
        config.save()
        self.assertTrue(AIModelConfig.objects.get(pk=config.pk).is_active)

    def test_rejected_in_format_mode_leaves_row_unverified(self) -> None:
        AIModelConfig.objects.all().delete()
        config = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        results = [
            CheckResult(label=label, passed=False, detail="provider rejected request")
            for label in _RESPONSES_BY_TOOL
        ]
        outcome = persist_verification_results(
            family="anthropic", model_id=OPUS_5_5, results=results
        )
        self.assertEqual(outcome.status, "partial_fail")
        config.refresh_from_db()
        self.assertIsNone(config.verified_at)


class ActivationGuardTests(TestCase):
    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()
        self.verified = timezone.now() - timedelta(hours=1)

    def test_unverified_rejecting_model_cannot_be_created_active(self) -> None:
        with self.assertRaises(ValidationError):
            AIModelConfig.objects.create(
                family="anthropic", model_id=SONNET_5_5, is_active=True
            )
        self.assertFalse(AIModelConfig.objects.exists())

    def test_unverified_flagged_model_cannot_be_activated(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic", model_id="claude-future-6", requires_structured_output_format=True
        )
        config.is_active = True
        with self.assertRaises(ValidationError):
            config.save()
        with self.assertRaises(ValidationError):
            config.full_clean()
        self.assertFalse(AIModelConfig.objects.get(pk=config.pk).is_active)

    def test_activation_failure_does_not_deactivate_the_current_active_row(self) -> None:
        current = AIModelConfig.objects.create(
            family="anthropic", model_id=HAIKU_4_5, is_active=True
        )
        candidate = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        candidate.is_active = True
        with self.assertRaises(ValidationError):
            candidate.save()
        current.refresh_from_db()
        self.assertTrue(current.is_active)

    def test_verified_model_activates_and_replaces_the_active_row(self) -> None:
        current = AIModelConfig.objects.create(
            family="anthropic", model_id=HAIKU_4_5, is_active=True
        )
        candidate = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=self.verified,
            verified_structured_output_format=True,
        )
        candidate.is_active = True
        candidate.save()
        current.refresh_from_db()
        self.assertFalse(current.is_active)
        self.assertTrue(AIModelConfig.objects.get(pk=candidate.pk).is_active)

    def test_forced_tool_models_activate_without_verification(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic", model_id=HAIKU_4_5, is_active=True
        )
        self.assertTrue(config.is_active)
        config.notes = "edited"
        config.save()

    def test_changing_the_mode_flag_invalidates_the_stamp(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id="claude-future-6",
            verified_at=self.verified,
            verified_structured_output_format=False,
        )
        config.requires_structured_output_format = True
        config.is_active = True
        with self.assertRaises(ValidationError):
            config.save()

    def test_changing_model_id_invalidates_the_stamp(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=self.verified,
            verified_structured_output_format=True,
        )
        config.model_id = SONNET_5_5
        config.is_active = True
        with self.assertRaises(ValidationError):
            config.save()

    def test_verification_stamp_on_an_active_verified_row_still_saves(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=self.verified,
            verified_structured_output_format=True,
            is_active=True,
        )
        config.verified_at = timezone.now()
        config.save(update_fields=["verified_at"])

    def test_stamp_from_the_other_mode_does_not_unlock_activation(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=self.verified,
            verified_structured_output_format=False,
        )
        config.is_active = True
        with self.assertRaises(ValidationError):
            config.save()

    def test_legacy_stamp_without_a_recorded_mode_does_not_unlock_activation(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic", model_id=OPUS_5_5, verified_at=self.verified
        )
        config.is_active = True
        with self.assertRaises(ValidationError):
            config.save()

    def test_already_active_unverified_row_can_be_resaved(self) -> None:
        config = AIModelConfig.objects.create(family="anthropic", model_id=SONNET_5_5)
        AIModelConfig.objects.filter(pk=config.pk).update(is_active=True)
        config.refresh_from_db()
        config.notes = "repair"
        config.save()
        config.save(update_fields=["supports_enum_enforcement"])

    def test_activating_a_different_unverified_row_is_still_refused(self) -> None:
        active = AIModelConfig.objects.create(family="anthropic", model_id=SONNET_5_5)
        AIModelConfig.objects.filter(pk=active.pk).update(is_active=True)
        other = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        other.is_active = True
        with self.assertRaises(ValidationError):
            other.save()
        self.assertTrue(AIModelConfig.objects.get(pk=active.pk).is_active)

    def test_editing_model_id_on_an_active_unverified_row_is_refused(self) -> None:
        active = AIModelConfig.objects.create(family="anthropic", model_id=SONNET_5_5)
        AIModelConfig.objects.filter(pk=active.pk).update(is_active=True)
        active.refresh_from_db()
        active.model_id = OPUS_5_5
        with self.assertRaises(ValidationError):
            active.save()


class ActivationGuardAdminTests(TestCase):
    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()
        self.client.force_login(
            User.objects.create_superuser(username="hal", email="h@example.com", password="pw")
        )

    def _post(self, *, config: AIModelConfig, **fields: object):
        payload = {
            "family": config.family,
            "model_id": config.model_id,
            "max_tokens_default": config.max_tokens_default,
            "notes": "",
            **fields,
        }
        url = reverse("admin:fragrance_aimodelconfig_change", args=[config.pk])
        return self.client.post(url, payload)

    def test_admin_refuses_to_activate_an_unverified_structured_output_row(self) -> None:
        config = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        response = self._post(config=config, is_active="on")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot be activated until the conformance check")
        self.assertFalse(AIModelConfig.objects.get(pk=config.pk).is_active)

    def test_admin_add_form_refuses_active_unverified_row(self) -> None:
        response = self.client.post(
            reverse("admin:fragrance_aimodelconfig_add"),
            {
                "family": "anthropic",
                "model_id": SONNET_5_5,
                "max_tokens_default": 1024,
                "notes": "",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AIModelConfig.objects.exists())

    def test_admin_allows_activating_a_verified_row(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id=OPUS_5_5,
            verified_at=timezone.now(),
            verified_structured_output_format=True,
        )
        response = self._post(config=config, is_active="on")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AIModelConfig.objects.get(pk=config.pk).is_active)

    def test_admin_flag_change_clears_verification_on_an_inactive_row(self) -> None:
        config = AIModelConfig.objects.create(
            family="anthropic",
            model_id="claude-future-6",
            verified_at=timezone.now(),
            verified_structured_output_format=False,
        )
        response = self._post(config=config, requires_structured_output_format="on")
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertTrue(config.requires_structured_output_format)
        self.assertIsNone(config.verified_at)
        self.assertIsNone(config.verified_structured_output_format)

    def test_verify_now_runs_on_an_active_unverified_format_mode_row(self) -> None:
        config = AIModelConfig.objects.create(family="anthropic", model_id=SONNET_5_5)
        AIModelConfig.objects.filter(pk=config.pk).update(
            is_active=True, supports_enum_enforcement=True, supports_strict_schema=True
        )
        failing = _ScriptedProviderWithErrors(
            responses_by_tool={
                tool: _bad_request("output_config.format is not supported")
                for tool in _RESPONSES_BY_TOOL
            }
        )
        with patch("fragrance.admin.registry.build_provider", return_value=failing):
            response = self._post(config=config, is_active="on", _verify_now="1")

        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertTrue(config.is_active)
        self.assertFalse(config.supports_enum_enforcement)
        self.assertFalse(config.supports_strict_schema)

    def test_admin_still_activates_a_forced_tool_row_unverified(self) -> None:
        config = AIModelConfig.objects.create(family="anthropic", model_id=HAIKU_4_5)
        response = self._post(config=config, is_active="on")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AIModelConfig.objects.get(pk=config.pk).is_active)


class VerifyCommandModeTests(TestCase):
    BUILD = "fragrance.management.commands.verify_ai_model.registry.build_provider"

    def setUp(self) -> None:
        AIModelConfig.objects.all().delete()

    def _run(self, *args: str) -> tuple[MagicMock, str]:
        scripted = _ScriptedProviderWithErrors(responses_by_tool=_RESPONSES_BY_TOOL)
        out = StringIO()
        with patch(self.BUILD, return_value=scripted) as build:
            call_command("verify_ai_model", "anthropic", *args, "--yes", stdout=out)
        return build, out.getvalue()

    def test_stored_rejecting_row_is_verified_in_format_mode_and_stamped(self) -> None:
        config = AIModelConfig.objects.create(family="anthropic", model_id=OPUS_5_5)
        build, output = self._run(OPUS_5_5)

        self.assertTrue(build.call_args.kwargs["config"].uses_structured_output_format)
        self.assertIn("structured-output format mode", output)
        config.refresh_from_db()
        self.assertIsNotNone(config.verified_at)
        self.assertIs(config.verified_structured_output_format, True)

    def test_unknown_model_without_row_defaults_to_forced_tool_mode(self) -> None:
        build, output = self._run(HAIKU_4_5)
        self.assertFalse(build.call_args.kwargs["config"].uses_structured_output_format)
        self.assertIn("forced tool mode", output)

    def test_option_selects_format_mode_when_no_row_exists(self) -> None:
        build, _ = self._run("claude-future-6", "--structured-output-format")
        self.assertTrue(build.call_args.kwargs["config"].uses_structured_output_format)

    def test_option_conflicting_with_a_forced_tool_row_is_an_error(self) -> None:
        AIModelConfig.objects.create(family="anthropic", model_id=HAIKU_4_5)
        with patch(self.BUILD), self.assertRaises(CommandError):
            call_command(
                "verify_ai_model", "anthropic", HAIKU_4_5, "--structured-output-format"
            )


class ScreenCopyCaseTests(TestCase):
    def test_rationale_names_match_case_insensitively_and_map_to_the_canonical_name(self) -> None:
        from fragrance.llm import _screen_copy

        response = {
            "intro": "Here are your picks.",
            "rationales": [
                {"name": "AVENTUS", "rationale": "Fruity and smoky."},
                {"name": "sauvage", "rationale": "Fresh."},
            ],
        }
        _, rationales, rejected = _screen_copy(response=response, names=["Aventus", "Sauvage"])
        self.assertEqual(rationales, {"Aventus": "Fruity and smoky.", "Sauvage": "Fresh."})
        self.assertEqual(rejected, 0)

    def test_names_that_collide_ignoring_case_get_no_rationale(self) -> None:
        from fragrance.llm import _screen_copy

        response = {
            "intro": "Here are your picks.",
            "rationales": [{"name": "Eros", "rationale": "Sweet."}],
        }
        _, rationales, rejected = _screen_copy(response=response, names=["Eros", "EROS"])
        self.assertEqual(rationales, {"Eros": "", "EROS": ""})
        self.assertEqual(rejected, 2)
