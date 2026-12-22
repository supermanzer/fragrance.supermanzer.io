"""
fragrance/evaluation.py

The two steps of a FragranceEvaluation (see models.FragranceEvaluation): the lookup
that turns the user's text into a short list of real fragrances to choose from, and the
evaluation of the one they confirmed. Deterministic parts (candidate grounding, the
already-in-collection pre-check, description gathering) live here; the prompt, schema and
answer validation live in llm.py. Every state change is a conditional UPDATE on the
expected current status, so a duplicate delivery or a deleted row is a no-op.
"""

import logging
from typing import Any

import requests
from django.utils import timezone

from .ai_providers import registry
from .ai_providers.base import StructuredLLMProvider
from .dedup import delivered_recommendations, normalize_label, strip_possessives
from .deadline import DeadlineProvider, check_deadline
from .grounding import (
    clean_identity,
    grounded_house,
    results_naming,
    source_url_or_empty,
)
from .llm import evaluate_fragrance, extract_fragrances
from .models import Fragrance, FragranceEvaluation, PreferenceProfile
from .plaintext import plain_text
from .search import FRAGRANCE_SOURCE_SITES, bounded_result, searxng_search
from .slugs import houses_compatible, name_in_text, slugify_house, slugify_name

logger = logging.getLogger(__name__)

# Model calls one evaluation may make: the lookup's extraction, or the evaluation with one re-ask.
EVALUATION_LLM_CALLS = 4
# Below the Celery soft limit of both tasks, so the deadline stops the work before the signal does.
EVALUATION_DEADLINE_SECONDS = 270

LOOKUP_RESULTS = 10
MAX_CANDIDATES = 6
MAX_SNIPPET_CHARS = 300
# Share of the query's words that must appear in a candidate's name and house. Extraction
# lists every fragrance a result mentions, and a search for "Sauvage" also finds comparisons.
MIN_QUERY_MATCH = 0.5
DESCRIPTION_RESULTS = 5
MAX_DESCRIPTION_SOURCES = 3
MAX_DESCRIPTION_CHARS = 1800

STATUS_LABELS = {"own": "owned", "like": "liked", "dislike": "disliked"}

_SITE_FILTER = " OR ".join(f"site:{site}" for site in FRAGRANCE_SOURCE_SITES)


def _without_site_operators(text: str) -> str:
    return " ".join(w for w in text.split() if not w.lower().startswith("site:"))


def _name_key(*, name: str, house: str) -> str:
    """Name slug, concentration kept, with a leading house or trailing "by <house>" removed."""
    slug = slugify_name(name)
    house_slug = slugify_house(house)
    if house_slug and slug.startswith(f"{house_slug}-"):
        slug = slug.removeprefix(f"{house_slug}-")
    if house_slug and slug.endswith(f"-by-{house_slug}"):
        slug = slug.removesuffix(f"-by-{house_slug}")
    return slug


def _query_match(*, query_words: set[str], name: str, house: str) -> float:
    if not query_words:
        return 1.0
    words = set(slugify_name(f"{name} {house}").split("-"))
    return len(query_words & words) / len(query_words)


def build_candidates(*, query: str, entries: list, results: list[dict]) -> list[dict]:
    """
    {name, house, source_url, snippet} options, best match first, at most MAX_CANDIDATES.
    Entries are untrusted model output over web text, so each must pass the same grounding
    rules as the pipeline's pool, and the source and snippet come only from the results.
    Concentrations and flankers stay separate options, and so do same-named fragrances of
    incompatible houses; the same fragrance named with and without its house is one.
    """
    query_words = set(slugify_name(_without_site_operators(query)).split("-")) - {""}
    found: list[tuple[float, int, dict, set[int]]] = []
    for entry in entries:
        fields = entry if isinstance(entry, dict) else {}
        name, house, problem = clean_identity(name=fields.get("name"), house=fields.get("house"))
        if problem is not None:
            continue
        indices = results_naming(name=name, house=house, search_results=results)
        if not indices:
            continue
        house = grounded_house(house=house, search_results=results, indices=indices)
        score = _query_match(query_words=query_words, name=name, house=house)
        if score < MIN_QUERY_MATCH:
            continue
        cited = fields.get("result_index")
        source = cited if type(cited) is int and cited in indices else min(indices)
        found.append(
            (
                score,
                len(name),
                {
                    "name": name,
                    "house": house,
                    "source_url": source_url_or_empty(url=results[source]["url"]),
                    "snippet": normalize_label(results[source]["content"], max_chars=MAX_SNIPPET_CHARS),
                },
                indices,
            )
        )
    found.sort(key=lambda item: (-item[0], item[1], min(item[3])))

    kept: list[dict] = []
    for _, _, candidate, _ in found:
        key = _name_key(name=candidate["name"], house=candidate["house"])
        if any(
            key == _name_key(name=k["name"], house=k["house"])
            and houses_compatible(candidate["house"], k["house"])
            for k in kept
        ):
            continue
        kept.append(candidate)
    return kept[:MAX_CANDIDATES]


def _identity_names(*, name: str, house: str) -> set[str]:
    """
    Name slugs under the collection constraint's identity (concentration words kept), plus the
    forms with a leading house or trailing "by <house>" removed, since names read off web text
    often carry the house. Empty when the name slugs to nothing.
    """
    bases = {slugify_name(name), slugify_name(strip_possessives(name))} - {""}
    house_slug = slugify_house(house)
    names = set(bases)
    if house_slug:
        for base in bases:
            if base.startswith(f"{house_slug}-"):
                names.add(base.removeprefix(f"{house_slug}-"))
            if base.endswith(f"-by-{house_slug}"):
                names.add(base.removesuffix(f"-by-{house_slug}"))
    return names


def same_identity(*, name_a: str, house_a: str, name_b: str, house_b: str) -> bool:
    """
    The Fragrance (name_slug, house_slug) identity, so the EDT, EDP and Parfum of one scent are
    different fragrances. Accents, case and a house written into the name are folded, and the
    houses may differ the way the pipeline's houses do (dior / christian dior, or unknown).
    """
    return houses_compatible(house_a, house_b) and bool(
        _identity_names(name=name_a, house=house_a) & _identity_names(name=name_b, house=house_b)
    )


def find_collection_match(*, user_id: int, name: str, house: str) -> Fragrance | None:
    """The user's Fragrance row with this exact identity, concentration included."""
    for fragrance in Fragrance.objects.filter(user_id=user_id).order_by("id"):
        if same_identity(name_a=name, house_a=house, name_b=fragrance.name, house_b=fragrance.house):
            return fragrance
    return None


def was_previously_recommended(*, user_id: int, name: str, house: str) -> bool:
    """Same identity as the collection check, so the two flags never disagree about a concentration."""
    return any(
        same_identity(name_a=name, house_a=house, name_b=rec_name, house_b=rec_house)
        for rec_name, rec_house in delivered_recommendations(user_id=user_id).values_list(
            "name", "house"
        )
    )


def gather_description(*, name: str, house: str, snippet: str) -> str:
    """
    The lookup snippet plus the content of up to MAX_DESCRIPTION_SOURCES results whose title
    names the fragrance (the check verify_candidates uses). A failed search is not an error:
    the snippet alone is still a description.
    """
    # Candidates stored before results were cleaned at the search can still carry markup.
    snippet = plain_text(value=snippet)
    parts = [snippet] if snippet else []
    query = f"{_without_site_operators(f'{name} {house}')} fragrance notes accords perfumer {_SITE_FILTER}"
    try:
        results = searxng_search(query=query, num_results=DESCRIPTION_RESULTS)
    except requests.RequestException as exc:
        logger.warning("evaluation description search failed: %s", type(exc).__name__)
        results = []
    matched = [bounded_result(result=r) for r in results if name_in_text(name=name, text=r["title"])]
    parts += [r["content"] for r in matched[:MAX_DESCRIPTION_SOURCES] if r["content"]]
    return normalize_label(" / ".join(parts), max_chars=MAX_DESCRIPTION_CHARS)


def _transition(*, evaluation_id: int, user_id: int, expected: str, **fields: Any) -> bool:
    """Compare-and-set on status, scoped to the user; False if the row moved or is gone."""
    return bool(
        FragranceEvaluation.objects.filter(
            id=evaluation_id, user_id=user_id, status=expected
        ).update(state_changed_at=timezone.now(), **fields)
    )


def fail_evaluation(*, evaluation_id: int, user_id: int, error_message: str) -> None:
    for expected in ("looking_up", "evaluating"):
        if _transition(
            evaluation_id=evaluation_id,
            user_id=user_id,
            expected=expected,
            status="failed",
            error_message=error_message,
        ):
            return


def _resolve_provider(*, enum_required: bool) -> tuple[Any, DeadlineProvider]:
    config = registry.get_active_config(enum_required=enum_required)
    provider: StructuredLLMProvider = registry.build_provider(config=config)
    return config, DeadlineProvider(provider=provider, max_calls=EVALUATION_LLM_CALLS)


def run_lookup(*, evaluation_id: int, user_id: int) -> None:
    """looking_up -> awaiting_confirmation, with zero or more candidates."""
    evaluation = FragranceEvaluation.objects.filter(id=evaluation_id, user_id=user_id).first()
    if evaluation is None or evaluation.status != "looking_up":
        logger.info("evaluation %s is not awaiting lookup; ignoring task", evaluation_id)
        return
    _, provider = _resolve_provider(enum_required=False)
    check_deadline()
    topic = _without_site_operators(evaluation.query)
    results = [
        bounded_result(result=r)
        for r in searxng_search(query=f"{topic} {_SITE_FILTER}", num_results=LOOKUP_RESULTS)
    ]
    candidates: list[dict] = []
    if results:
        check_deadline()
        entries = extract_fragrances(search_results=results, provider=provider)
        candidates = build_candidates(query=topic, entries=entries, results=results)
    _transition(
        evaluation_id=evaluation_id,
        user_id=user_id,
        expected="looking_up",
        status="awaiting_confirmation",
        candidates=candidates,
    )


def run_evaluation(*, evaluation_id: int, user_id: int) -> None:
    """evaluating -> done. The already-in-collection pre-check finishes it with no model call."""
    evaluation = FragranceEvaluation.objects.filter(id=evaluation_id, user_id=user_id).first()
    if evaluation is None or evaluation.status != "evaluating":
        logger.info("evaluation %s is not awaiting evaluation; ignoring task", evaluation_id)
        return
    name, house = evaluation.name, evaluation.house

    previously_recommended = was_previously_recommended(user_id=user_id, name=name, house=house)
    match = find_collection_match(user_id=user_id, name=name, house=house)
    if match is not None:
        _transition(
            evaluation_id=evaluation_id,
            user_id=user_id,
            expected="evaluating",
            status="done",
            already_in_collection=match.status,
            collection_match=match,
            previously_recommended=previously_recommended,
            summary=(
                f"Already in your collection as {normalize_label(match.name)}, "
                f"marked {STATUS_LABELS.get(match.status, match.status)}."
            ),
        )
        return

    config, provider = _resolve_provider(enum_required=True)
    check_deadline()
    description = gather_description(name=name, house=house, snippet=evaluation.description)
    profile = (
        PreferenceProfile.objects.filter(user_id=user_id).order_by("-generated_at", "-id").first()
    )
    check_deadline()
    outcome = evaluate_fragrance(
        user_id=user_id,
        name=name,
        house=house,
        description=description,
        profile=profile,
        provider=provider,
    )
    _transition(
        evaluation_id=evaluation_id,
        user_id=user_id,
        expected="evaluating",
        status="done",
        description=description,
        description_grounded=bool(description),
        profile=profile,
        profile_missing=profile is None,
        previously_recommended=previously_recommended,
        provider_family=config.family,
        provider_model_id=config.model_id,
        **outcome,
    )

