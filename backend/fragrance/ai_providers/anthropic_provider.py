"""
fragrance/ai_providers/anthropic_provider.py

Two request modes, selected per model by AIModelConfig.uses_structured_output_format
and passed in as `structured_output_format`:

- Forced tool (default): the calling pattern that lived in llm.py before the
  provider refactor — a single tool, forced via tool_choice, one tool_use block
  read back. Unchanged for models that accept it.
- Structured output format: `output_config={"format": {"type": "json_schema"}}`,
  JSON read from the first text block. Required for models whose API returns
  400 for a forced tool_choice (Opus 5.5, Sonnet 5.5, Fable/Mythos 5.2 and 5.1).
  `tool_name` is unused in this mode and `description` becomes the schema's
  top-level `description`, so the prompt text is identical in both modes.

See docs/anthropic-structured-output-modes.md.
"""

import json
import logging
from copy import deepcopy
from typing import Any

import anthropic

from .base import (
    PROVIDER_TIMEOUT_SECONDS,
    StructuredOutputError,
    StructuredOutputRefusal,
)

logger = logging.getLogger(__name__)

# These models think adaptively by default and bill thinking against
# max_tokens, so a caller's max_tokens (sized for the JSON alone) would
# truncate the answer. Added to every format-mode request.
STRUCTURED_OUTPUT_THINKING_HEADROOM_TOKENS = 4096

# Sent explicitly as output_config.effort because the default differs by model
# (Opus 5.5 and Haiku 5.5 default to medium, the rest to high). The four calls
# are extraction/selection over short inputs; medium is the documented
# balanced level. Haiku 4.5 does not support the parameter and must stay in
# forced-tool mode.
STRUCTURED_OUTPUT_EFFORT = "medium"


class AnthropicProvider:
    def __init__(
        self,
        *,
        model_id: str,
        api_key: str,
        workspace_id: str = "",
        structured_output_format: bool = False,
    ) -> None:
        self._model_id = model_id
        self._api_key = api_key
        self._workspace_id = workspace_id
        self._structured_output_format = structured_output_format
        self._client: anthropic.Anthropic | None = None

    def _get_client(self) -> anthropic.Anthropic:
        # Constructed lazily so importing this module — and anything that
        # imports it — never requires ANTHROPIC_API_KEY to be set.
        if self._client is None:
            # anthropic-workspace-id is only sent when configured — an
            # identity-linked API key 400s without it, but a workspace-scoped
            # key doesn't want it, so an empty workspace_id must mean "send
            # nothing", not "send an empty header".
            default_headers = (
                {"anthropic-workspace-id": self._workspace_id}
                if self._workspace_id
                else None
            )
            self._client = anthropic.Anthropic(
                api_key=self._api_key,
                default_headers=default_headers,
                timeout=PROVIDER_TIMEOUT_SECONDS,
            )
        return self._client

    def generate_structured(
        self,
        *,
        prompt: str,
        tool_name: str,
        description: str,
        schema: dict,
        max_tokens: int,
    ) -> dict:
        if self._structured_output_format:
            return self._generate_with_output_format(
                prompt=prompt,
                description=description,
                schema=schema,
                max_tokens=max_tokens,
            )
        tool_def: dict = {
            "name": tool_name,
            "description": description,
            "input_schema": schema,
        }
        if _contains_enum(node=schema):
            tool_def["strict"] = True

        response = self._get_client().messages.create(
            model=self._model_id,
            max_tokens=max_tokens,
            tools=[tool_def],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": prompt}],
        )
        return extract_tool_result(response=response)

    def _generate_with_output_format(
        self, *, prompt: str, description: str, schema: dict, max_tokens: int
    ) -> dict:
        # No temperature/top_p/top_k and no `thinking` field: these models
        # reject sampling parameters and cannot have thinking disabled.
        output_schema = _to_output_format_schema(schema=schema)
        if description and "description" not in output_schema:
            output_schema["description"] = description
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": output_schema},
            "effort": STRUCTURED_OUTPUT_EFFORT,
        }
        response = self._get_client().messages.create(
            model=self._model_id,
            max_tokens=max_tokens + STRUCTURED_OUTPUT_THINKING_HEADROOM_TOKENS,
            output_config=output_config,
            messages=[{"role": "user", "content": prompt}],
        )
        # Counts only, never content: lets the headroom and timeout be tuned
        # from real runs.
        usage = getattr(response, "usage", None)
        logger.info(
            "anthropic structured-output call: model=%s stop_reason=%s output_tokens=%s max_tokens=%s",
            self._model_id,
            getattr(response, "stop_reason", None),
            getattr(usage, "output_tokens", None),
            max_tokens + STRUCTURED_OUTPUT_THINKING_HEADROOM_TOKENS,
        )
        return extract_output_format_result(response=response)


def extract_tool_result(response: "anthropic.types.Message") -> dict:
    # tool_choice forces exactly one tool_use block; this is always the first content item.
    for block in response.content:
        if block.type == "tool_use":
            return block.input
    raise StructuredOutputError(
        f"No tool_use block in Anthropic response. Stop reason: {response.stop_reason}"
    )


def extract_output_format_result(response: "anthropic.types.Message") -> dict:
    # Parse only on end_turn: a refusal or max_tokens stop can carry text that
    # does not match the schema. Thinking blocks may precede the text block.
    if response.stop_reason == "refusal":
        raise StructuredOutputRefusal(
            "Anthropic declined the request. Stop reason: refusal"
        )
    if response.stop_reason != "end_turn":
        raise StructuredOutputError(
            "Anthropic structured-output response did not complete. "
            f"Stop reason: {response.stop_reason}"
        )
    for block in response.content:
        if block.type == "text":
            try:
                data = json.loads(block.text)
            except json.JSONDecodeError as exc:
                raise StructuredOutputError(
                    f"Anthropic structured-output response was not valid JSON: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise StructuredOutputError(
                    "Anthropic structured-output response was not a JSON object"
                )
            return data
    raise StructuredOutputError("No text block in Anthropic structured-output response")


def _output_format_walk(node: Any) -> Any:
    if isinstance(node, dict):
        node.pop("minItems", None)
        node.pop("maxItems", None)
        properties = node.get("properties")
        if isinstance(properties, dict):
            node["additionalProperties"] = False
            node["required"] = list(properties.keys())
        for value in node.values():
            _output_format_walk(node=value)
    elif isinstance(node, list):
        for item in node:
            _output_format_walk(node=item)
    return node


def _to_output_format_schema(schema: dict) -> dict:
    """
    Returns a deep copy of `schema` normalized for output_config.format: every
    object gets additionalProperties false and all properties required, and
    minItems/maxItems are stripped (the API accepts only minItems 0 or 1 and no
    maxItems). Count enforcement stays in llm.py's post-generation checks, as
    for OpenAI. Mirrors openai_provider._to_strict_schema, but walks every
    nested value (anyOf, $defs, ...) rather than only properties/items.
    """
    return _output_format_walk(node=deepcopy(schema))


def _contains_enum(node: object) -> bool:
    """
    True if `node` (a JSON Schema fragment) declares an `enum` anywhere. Used
    to decide whether to request Anthropic's `strict: true` tool mode, which
    grammar-enforces `enum` but requires `additionalProperties: false`
    throughout and does not support minItems/maxItems — so it's requested only
    for schemas that actually need enum enforcement (email content and the
    fragrance evaluation), preserving the pre-refactor request shape for the
    other calls. tests/ai/test_strict_schemas.py guards those constraints.
    """
    if isinstance(node, dict):
        if "enum" in node:
            return True
        return any(_contains_enum(node=value) for value in node.values())
    if isinstance(node, list):
        return any(_contains_enum(node=item) for item in node)
    return False
