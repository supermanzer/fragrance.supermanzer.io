# Anthropic request modes for structured output

Every model call goes through `StructuredLLMProvider.generate_structured()`. The
Anthropic adapter (`backend/fragrance/ai_providers/anthropic_provider.py`) has two
ways to get schema-validated output, chosen per `AIModelConfig` row.

## The two modes

| | Forced tool (default) | Structured output format |
|---|---|---|
| Request | `tools=[...]`, `tool_choice={"type": "tool", ...}` | `output_config={"format": {"type": "json_schema", ...}, "effort": ...}` |
| Result read from | the `tool_use` block's `input` | the first `text` block, `json.loads` |
| `description` argument | tool description | top-level `description` in the schema |
| `tool_name` argument | tool name | unused |
| `max_tokens` | as passed | as passed plus 4096 (thinking counts against it) |
| Effort | not sent | sent explicitly, `STRUCTURED_OUTPUT_EFFORT` ("medium") |
| Failure on | no `tool_use` block | `stop_reason` other than `end_turn` (including `refusal`, `max_tokens`), no text block, invalid JSON, non-object JSON |

Forced `tool_choice` (type `tool` or `any`) returns 400 `invalid_request_error` on
Opus 5.5, Sonnet 5.5, Fable 5.2, Mythos 5.2, Fable 5.1 and Mythos 5.1. Those models
must use the structured output format. Haiku 5.5, Sonnet 5, Opus 5 and Opus 4.x
accept forced tool use and stay in that mode.

The format mode normalizes a copy of the schema: `additionalProperties: false` and
every property in `required` on each object, and `minItems`/`maxItems` removed (the
API accepts only `minItems` 0 or 1 and no `maxItems`). Candidate counts and enum
membership stay enforced client-side in `llm.py`; the API can return an enum value
with different capitalization; the email-copy check matches rationale names
case-insensitively and maps them back to the confirmed name. No
temperature, top_p, top_k or `thinking` field is ever sent.

## Which mode a row uses

`AIModelConfig.uses_structured_output_format` is true for an Anthropic row when
`requires_structured_output_format` is set **or** the model id equals one of
`FORCED_TOOL_CHOICE_REJECTING_MODEL_PREFIXES` (in `models.py`) or continues it after a
`-` (a dated snapshot). `registry.build_provider`
passes it to the adapter, so the pipeline, the admin button and `verify_ai_model` all
use the same mode.

## Activation guard

A row in format mode cannot become `is_active` until `verified_at` is stamped by the
conformance harness in format mode (`verified_structured_output_format` records the mode
that earned the stamp). The stamp stops counting if `family`, `model_id` or the flag
changed since it was saved. Re-saving a row that is already active with an unchanged
request shape is allowed, so verification can still repair it (a failed run resets the
capability flags). Enforced in `AIModelConfig.save()` and `clean()` (so the admin form
shows it as a field error). Forced-tool rows are not gated. Queryset `.update()`
bypasses model code, so do not activate rows that way.

In format mode the harness treats a 400 as a definitive failure only when its message
names `output_config`, `effort`, `schema` or `format` (`_FORMAT_MODE_CAPABILITY_MARKERS`
in `verification.py`; tune it from real error text). Any other 400 (workspace id, spend
limit, bad header) is inconclusive and changes nothing. In forced-tool mode only the
enum check's 400 is definitive.

A refusal (`stop_reason: refusal`) raises `StructuredOutputRefusal`, which ends the run
chain (`FINAL_RUN_EXCEPTIONS`) instead of retrying a billed, deterministic result. Each
format-mode call logs `stop_reason` and `output_tokens` at INFO so the thinking headroom
and the 90 s client timeout can be tuned from real runs.

## Adding a new Anthropic model

1. Check the model's page in the Anthropic docs for whether forced `tool_choice` is
   accepted and whether it supports `output_config.effort`.
2. If forced tool use is rejected, add its id prefix to
   `FORCED_TOOL_CHOICE_REJECTING_MODEL_PREFIXES`, or set
   `requires_structured_output_format` on its row.
3. Create the row inactive in `/admin/`, then run "Run conformance check now" or
   `manage.py verify_ai_model anthropic <model_id>` (both use the row's mode).
4. Activate it only after the check stamps `verified_at`.

A model without `effort` support (for example Haiku 4.5) should stay in forced-tool
mode; format mode sends `effort` and would 400, which the harness reports as a failure.
