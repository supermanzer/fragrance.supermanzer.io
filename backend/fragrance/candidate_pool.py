"""
fragrance/candidate_pool.py

Deterministic step between LLM entity extraction and LLM selection: turns the
extracted {name, house, result_index} entries into the pool the selector may
choose from. Entries are untrusted (model output over web text), so each must
pass grounding.py, source URLs come only from search results, anything the user
already knows is dropped (dedup.py), and repeats within the pool are collapsed.
No network or model calls.
"""

import logging
from collections import Counter
from dataclasses import dataclass

from .dedup import (
    REASON_COLLECTION,
    REASON_OWNED,
    REASON_PREVIOUSLY_RECOMMENDED,
    KnownFragrance,
    Rejection,
    build_known_fragrances,
    first_rejection,
    log_rejections,
    normalize_label,
    shares_name,
)
from .grounding import (
    REASON_NOT_IN_RESULTS,
    clean_identity,
    grounded_house,
    results_naming,
    source_url_or_empty,
)
from .llm import EXPECTED_CANDIDATE_COUNT, CandidateCountError
from .slugs import core_name, houses_compatible, slugify_house

logger = logging.getLogger(__name__)

KNOWN_REASONS = frozenset({REASON_OWNED, REASON_COLLECTION, REASON_PREVIOUSLY_RECOMMENDED})
REASON_DUPLICATE_IN_POOL = "duplicate_in_pool"
REASON_SAME_NAME_OTHER_HOUSE = "same_name_other_house"

MAX_EXCERPT_CHARS = 200


class InsufficientCandidatesError(ValueError):
    """
    Fewer than EXPECTED_CANDIDATE_COUNT entries survived the filter, and
    dropping fragrances the user already knows is what caused the shortfall.
    Non-retryable (see tasks.py). The message reaches run.error_message, so it
    carries counts and constant reason codes only.
    """


@dataclass
class _Grounded:
    name: str
    house: str
    cited_index: int | None
    result_indices: set[int]


def _drop(candidate: dict, reason: str, ref: str = "-") -> Rejection:
    return Rejection(candidate=candidate, reason=reason, ref=ref, wildcard=False)


def _ground(entry: object, search_results: list[dict]) -> _Grounded | Rejection:
    """The entry checked against the results, or why it is unusable."""
    fields = entry if isinstance(entry, dict) else {}
    name, house, problem = clean_identity(name=fields.get("name"), house=fields.get("house"))
    if problem is not None:
        return _drop(candidate={"name": "", "house": ""}, reason=problem)
    indices = results_naming(name=name, house=house, search_results=search_results)
    if not indices:
        return _drop(candidate={"name": name, "house": house}, reason=REASON_NOT_IN_RESULTS)
    cited = fields.get("result_index")
    return _Grounded(
        name=name,
        # Blanking an unnamed house only widens dedup matching (unknown = wildcard).
        house=grounded_house(house=house, search_results=search_results, indices=indices),
        cited_index=cited if type(cited) is int else None,
        result_indices=indices,
    )


def _collapse(grounded: list[_Grounded]) -> tuple[list[_Grounded], list[Rejection]]:
    """
    One entry per name. Same-named entries from incompatible houses are also
    reduced to one: a run may never contain two picks with the same name (the
    email rationales are keyed by name), so every pool index stays selectable.
    """
    kept: list[_Grounded] = []
    drops: list[Rejection] = []
    ordered = sorted(grounded, key=lambda g: (not g.house, min(g.result_indices)))
    for item in ordered:
        twin = next(
            (
                k
                for k in kept
                if shares_name(name_a=item.name, house_a=item.house, name_b=k.name, house_b=k.house)
            ),
            None,
        )
        if twin is None:
            kept.append(item)
            continue
        candidate = {"name": item.name, "house": item.house}
        if houses_compatible(item.house, twin.house):
            twin.result_indices |= item.result_indices
            drops.append(_drop(candidate=candidate, reason=REASON_DUPLICATE_IN_POOL))
        else:
            drops.append(_drop(candidate=candidate, reason=REASON_SAME_NAME_OTHER_HOUSE))
    return kept, drops


def _near_miss(item: _Grounded, known: list[KnownFragrance]) -> tuple[str, KnownFragrance] | None:
    """A kept entry that resembles a known fragrance without matching it."""
    tokens = set(core_name(item.name).split("-"))
    for entry in known:
        if shares_name(name_a=item.name, house_a=item.house, name_b=entry.name, house_b=entry.house):
            return "same_name_other_house", entry
        other = set(core_name(entry.name).split("-"))
        overlapping = bool(other - {""}) and (tokens < other or other < tokens)
        if overlapping and houses_compatible(item.house, entry.house):
            return "name_overlap", entry
    return None


def _log_near_misses(user_id: int, kept: list[_Grounded], known: list[KnownFragrance]) -> None:
    for item in kept:
        found = _near_miss(item=item, known=known)
        if found is None:
            continue
        kind, entry = found
        logger.info(
            "dedup near miss: user_id=%s name_slug=%s house_slug=%s kind=%s match=%s "
            "known_name_slug=%s known_house_slug=%s",
            user_id,
            core_name(item.name),
            slugify_house(item.house) or "-",
            kind,
            entry.ref,
            core_name(entry.name) or "-",
            slugify_house(entry.house) or "-",
        )


def _pool_entry(item: _Grounded, search_results: list[dict]) -> dict:
    source_index = (
        item.cited_index
        if item.cited_index in item.result_indices
        else min(item.result_indices)
    )
    source = search_results[source_index]
    return {
        "name": item.name,
        "house": item.house,
        "source_url": source_url_or_empty(url=source["url"]),
        "source_count": len(item.result_indices),
        "excerpt": normalize_label(source["content"], max_chars=MAX_EXCERPT_CHARS),
    }


def build_candidate_pool(user_id: int, entries: list, search_results: list[dict]) -> list[dict]:
    """
    Returns pool entries {name, house, source_url, source_count, excerpt},
    most widely named first. Logs a reason for every dropped entry. If fewer
    than EXPECTED_CANDIDATE_COUNT remain, raises InsufficientCandidatesError
    when known fragrances account for the shortfall, else the retryable
    CandidateCountError (a thin or broken search, or a poor extraction).
    """
    known = build_known_fragrances(user_id=user_id)
    grounded: list[_Grounded] = []
    drops: list[Rejection] = []
    for entry in entries:
        item = _ground(entry=entry, search_results=search_results)
        if isinstance(item, Rejection):
            drops.append(item)
            continue
        repeat = first_rejection(candidate={"name": item.name, "house": item.house}, known=known)
        if repeat is not None:
            drops.append(repeat)
            continue
        grounded.append(item)

    kept, duplicates = _collapse(grounded=grounded)
    drops += duplicates
    log_rejections(user_id=user_id, stage="prefilter", attempt=1, rejections=drops)
    _log_near_misses(user_id=user_id, kept=kept, known=known)
    summary = ", ".join(
        f"{count} {reason}" for reason, count in sorted(Counter(d.reason for d in drops).items())
    )
    logger.info(
        "candidate pool: user_id=%s results=%s extracted=%s kept=%s dropped=%s",
        user_id,
        len(search_results),
        len(entries),
        len(kept),
        summary or "none",
    )

    if len(kept) < EXPECTED_CANDIDATE_COUNT:
        detail = (
            f"{len(kept)} remained after filtering and {EXPECTED_CANDIDATE_COUNT} are needed "
            f"({len(entries)} extracted from {len(search_results)} search results; "
            f"dropped: {summary or 'none'})"
        )
        # Distinct names, so one known fragrance listed repeatedly counts once.
        known_names = {core_name(d.candidate["name"]) for d in drops if d.reason in KNOWN_REASONS}
        if len(kept) + len(known_names) >= EXPECTED_CANDIDATE_COUNT:
            raise InsufficientCandidatesError(
                f"Not enough new fragrances in this month's search: {detail}. "
                "The run was not retried automatically."
            )
        raise CandidateCountError(f"The search found too few usable fragrances: {detail}.")
    pool = [_pool_entry(item=item, search_results=search_results) for item in kept]
    return sorted(pool, key=lambda p: -p["source_count"])
