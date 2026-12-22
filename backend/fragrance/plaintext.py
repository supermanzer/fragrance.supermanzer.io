"""
fragrance/plaintext.py

Search engines return titles and snippets with markup (`<strong>`) and HTML entities.
They are turned into plain text where results enter the app, so what is stored, shown
and sent to a model never carries either.
"""

import html
import re

# Tags that separate words; any other tag is inline and is removed without a space.
_BREAKING_TAGS = frozenset("br p div li ul ol tr td th table h1 h2 h3 h4 h5 h6".split())
# A tag needs a letter right after "<" or "</", so "a < b" and "<3" are text.
_TAG = re.compile(r"<![^<>]*>|</?([A-Za-z][A-Za-z0-9:-]*)(?:[\s/][^<>]*)?>")


def _tag_replacement(match: re.Match) -> str:
    return " " if (match.group(1) or "").lower() in _BREAKING_TAGS else ""


def plain_text(value: object) -> str:
    """
    `value` with entities unescaped and tags removed; "" when it is not a string. Unescaping
    comes first so that an escaped tag is removed too. Whitespace is left to normalize_label.
    """
    if not isinstance(value, str):
        return ""
    return _TAG.sub(_tag_replacement, html.unescape(value))
