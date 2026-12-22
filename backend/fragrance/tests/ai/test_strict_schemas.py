"""
Every schema that reaches generate_structured with an enum is sent to Anthropic with
strict: true, which rejects some JSON Schema keywords and open objects with a 400.
"""

from collections.abc import Iterator

from django.test import SimpleTestCase
from fragrance import llm
from fragrance.ai_providers.anthropic_provider import _contains_enum

_STRICT_UNSUPPORTED = frozenset(
    "minItems maxItems minimum maximum exclusiveMinimum exclusiveMaximum "
    "multipleOf minLength maxLength".split()
)


def _schemas() -> dict[str, dict]:
    """The *_SCHEMA constants of llm.py, found by name so a new one is covered, and the built one."""
    found = {name: value for name, value in vars(llm).items() if name.endswith("_SCHEMA")}
    found["email_content"] = llm.build_email_content_tool_schema(confirmed_names=["Aventus"])
    return found


def _nodes(*, node: object) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _nodes(node=value)
    elif isinstance(node, list):
        for item in node:
            yield from _nodes(node=item)


class StrictSchemaTests(SimpleTestCase):
    def test_the_schemas_with_enums_are_covered(self) -> None:
        strict = {name for name, schema in _schemas().items() if _contains_enum(node=schema)}
        self.assertEqual(strict, {"EVALUATION_SCHEMA", "email_content"})

    def test_schemas_with_an_enum_are_strict_compatible(self) -> None:
        for name, schema in _schemas().items():
            if not _contains_enum(node=schema):
                continue
            for node in _nodes(node=schema):
                with self.subTest(schema=name, node=sorted(node)):
                    self.assertEqual(_STRICT_UNSUPPORTED & node.keys(), set())
                    if node.get("type") == "object":
                        self.assertIs(node.get("additionalProperties"), False)
