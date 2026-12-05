"""
fragrance/grounding.py

Rules for accepting a fragrance identity that came out of a model reading web
text: both fields are strings, cleaned and length-bounded, carry no links, the
name really appears in a search result, and a house is kept only if a result
naming the fragrance also names it. Shared by the candidate pool and the
replacement fallback. Pure: no network or model calls.
"""

import re
import unicodedata
from urllib.parse import urlsplit

from .dedup import REASON_INVALID_NAME, name_variants, normalize_label, strip_possessives
from .models import Recommendation
from .slugs import core_name, is_invalid_name, is_unknown_house, name_in_text

REASON_NOT_IN_RESULTS = "not_in_results"
REASON_CONTAINS_LINK = "contains_link"

MAX_NAME_CHARS = 100

# Mail clients auto-link bare domains, so a scheme is not required to match.
_ALWAYS_LINK = re.compile(
    r"://|www\.|\S@\S|\bxn--"
    # a dotted host followed by a path; "4.5/5" has no letters after its dot
    r"|[^\W_][\w-]*\.[^\W\d_]{2,}\.?(?::\d+)?[/\\]"
    # dotted IPv4
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)",
    re.IGNORECASE,
)
# label.suffix with no space. The label is the whole run of word characters and
# hyphens before the dot (a leading "-" or "_" must not hide it), matched only
# from the start of the run so the scan stays linear. The ASCII suffix run ends
# at the first non-ASCII letter, so "evil.com" followed by CJK text is still seen.
_DOTTED = re.compile(r"(?<![\w-])([\w-]+)(?=\.([A-Za-z]{2,}|[^\W\d_A-Za-z]{2,}))")

_GENERIC_SUFFIXES = frozenset(
    """com net org info biz xyz shop store top online site app link click zip test example dev
    page ink pro live icu club vip work world life today email support help security account
    pay money cash finance bank win bid loan men date review stream download party trade
    science website space tech fun host press digital agency center services solutions cloud
    network systems mobi name asia tel cat jobs travel edu gov mil int sale deals gift beauty
    fashion style boutique luxury buzz monster cyou sbs cfd quest rest lol""".split()
)
# Capitalized after a missing space, these still read as ordinary writing.
_UNAMBIGUOUS_SUFFIXES = frozenset({"com", "net", "org", "info", "biz", "xyz"})
_SENTENCE_WORDS = frozenset(
    "it me in is at as to so no my us be am an by de la le do he we on or if up of oh eu du el un".split()
)
_NAME_ABBREVIATIONS = frozenset({"dr", "mr", "mrs", "ms", "st", "mt", "jr", "no", "vol"})


def _is_latin(text: str) -> bool:
    return all(unicodedata.name(ch, "").startswith("LATIN") for ch in text)


def _prose_suffix_is_link(suffix: str) -> bool:
    """For email copy, where "scent.It lasts" is a missing space, not a domain."""
    lowered = suffix.lower()
    if not _is_latin(suffix):
        return True
    if suffix.istitle():
        if len(suffix) == 2:
            return lowered not in _SENTENCE_WORDS
        return lowered in _UNAMBIGUOUS_SUFFIXES
    return len(suffix) == 2 or lowered in _GENERIC_SUFFIXES


def _is_initial_before_word(label: str, suffix: str) -> bool:
    """"M.Micallef", "S.T.Dupont", "J.Crew": one letter, then a capitalized word."""
    return (
        len(label) == 1
        and label.isalpha()
        and len(suffix) >= 3
        and suffix.istitle()
        and _is_latin(suffix)
        and suffix.lower() not in _GENERIC_SUFFIXES
    )


def _identity_suffix_is_link(label: str, suffix: str) -> bool:
    """For names and houses, where dropping an entry is cheap: any suffix counts."""
    if _is_initial_before_word(label=label, suffix=suffix):
        return False
    if label.lower() not in _NAME_ABBREVIATIONS:
        return True
    lowered = suffix.lower()
    return len(suffix) == 2 or lowered in _GENERIC_SUFFIXES


def contains_link(text: str, strict: bool = False) -> bool:
    """
    True for URL, domain, IP or email-address shaped text, including look-alike
    dots. `strict` (names and houses) treats any "word.word" as a domain, apart
    from initials ("J.Crew") and a few abbreviations ("Dr.Vranjes"); otherwise
    only suffixes that read as a domain in running text count.
    """
    visible = normalize_label(text, max_chars=len(text))
    folded = unicodedata.normalize("NFKC", visible).replace("\u3002", ".")
    if _ALWAYS_LINK.search(folded):
        return True
    for match in _DOTTED.finditer(folded):
        label, suffix = match.group(1).strip("-_"), match.group(2)
        if not label:
            continue
        if strict:
            if _identity_suffix_is_link(label=label, suffix=suffix):
                return True
        elif _prose_suffix_is_link(suffix=suffix):
            return True
    return False


def clean_identity(name: object, house: object) -> tuple[str, str, str | None]:
    """
    (name, house, problem). `problem` is a reason code when the pair is unusable,
    and both strings are then empty so rejected text is never echoed anywhere.
    """
    if not isinstance(name, str) or not isinstance(house, str):
        return "", "", REASON_INVALID_NAME
    if contains_link(text=name, strict=True) or contains_link(text=house, strict=True):
        return "", "", REASON_CONTAINS_LINK
    clean_name = normalize_label(name, max_chars=MAX_NAME_CHARS + 1)
    if len(clean_name) > MAX_NAME_CHARS or is_invalid_name(clean_name) or not core_name(clean_name):
        return "", "", REASON_INVALID_NAME
    clean_house = normalize_label(house, max_chars=MAX_NAME_CHARS)
    return clean_name, "" if is_unknown_house(clean_house) else clean_house, None


def _result_text(result: dict) -> str:
    return f"{result['title']} {result['content']}"


def _named(phrase: str, text: str) -> bool:
    """name_in_text, also against the text without possessives ("Dior's Sauvage")."""
    # The raw text is tried first so that "Penhaligon's" still matches itself.
    return name_in_text(name=phrase, text=text) or name_in_text(
        name=phrase, text=strip_possessives(text)
    )


def results_naming(name: str, house: str, search_results: list[dict]) -> set[int]:
    """
    Indices of the results naming the fragrance. A form of the name with the
    house stripped off counts only in a result that also names the house, so a
    made-up house cannot reduce a name to one common word.
    """
    stripped = [
        variant.replace("-", " ")
        for variant in name_variants(name=name, houses=(house,)) - {core_name(name)}
    ]
    found: set[int] = set()
    for index, result in enumerate(search_results):
        text = _result_text(result=result)
        if _named(phrase=name, text=text) or (
            _named(phrase=house, text=text)
            and any(_named(phrase=variant, text=text) for variant in stripped)
        ):
            found.add(index)
    return found


def grounded_house(house: str, search_results: list[dict], indices: set[int]) -> str:
    """`house` if one of the results at `indices` names it, otherwise ''."""
    named = any(_named(phrase=house, text=_result_text(result=search_results[i])) for i in indices)
    return house if named else ""


def source_url_or_empty(url: object) -> str:
    """
    `url` if it is a plain http(s) URL with a host, no user info and short
    enough for Recommendation.search_source_url; otherwise ''.
    """
    max_length = Recommendation._meta.get_field("search_source_url").max_length
    if not isinstance(url, str) or len(url) > max_length or not url.isprintable() or " " in url:
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return ""
    return url
