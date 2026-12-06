"""
fragrance/search.py

Implements fragrance web search functionality. All SearXNG calls read from
settings.SEARXNG_URL — the URL is shared infrastructure, not per-user config.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import requests
from django.conf import settings

from .ai_providers.base import StructuredLLMProvider, StructuredOutputError
from .deadline import check_deadline
from .dedup import batch_known, build_known_fragrances, normalize_label, partition_candidates
from .grounding import source_url_or_empty
from .models import PreferenceProfile, Recommendation
from .slugs import name_in_text

logger = logging.getLogger(__name__)

# When a pick fails verification and nothing can replace it, the run still ships
# with at least this many. Applies only here: the pool and the selection need 5.
MIN_DELIVERED_PICKS = 3

# These two limits and the per-query count bound the extraction prompt: the
# text is untrusted and its size is otherwise whatever the web page says.
DISCOVERY_RESULTS_PER_QUERY = 10
MAX_RESULT_TITLE_CHARS = 200
MAX_RESULT_CONTENT_CHARS = 600
MAX_QUERY_CHARS = 400

# SearXNG reads these leading characters in a query word as commands: bangs
# ("!!g" redirects to another site), ":lang" and "<timeout".
_QUERY_COMMAND_PREFIXES = ("!", ":", "<")


def sanitize_query(query: str) -> str:
    """Queries contain web- and model-derived text; drops SearXNG command words."""
    words = normalize_label(query, max_chars=MAX_QUERY_CHARS).split()
    return " ".join(w for w in words if not w.startswith(_QUERY_COMMAND_PREFIXES))


def searxng_search(query: str, num_results: int = 5, pageno: int = 1) -> list[dict]:
    check_deadline()
    params = {"q": sanitize_query(query=query), "format": "json", "categories": "general"}
    if pageno > 1:
        params["pageno"] = str(pageno)
    resp = requests.get(
        url=f"{settings.SEARXNG_URL}/search",
        params=params,
        headers={"X-Real-IP": "127.0.0.1"},
        timeout=30,
        allow_redirects=False,
    )
    resp.raise_for_status()
    if 300 <= resp.status_code < 400:
        raise requests.HTTPError(f"SearXNG answered with a redirect ({resp.status_code}).")
    results = resp.json().get("results", [])[:num_results]
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "content": r.get("content", ""),
        }
        for r in results
    ]


def _bounded_result(result: dict) -> dict:
    """A search result with its untrusted title and content cleaned and capped."""
    return {
        "title": normalize_label(result["title"], max_chars=MAX_RESULT_TITLE_CHARS),
        "url": result["url"],
        "content": normalize_label(result["content"], max_chars=MAX_RESULT_CONTENT_CHARS),
    }


def run_discovery_searches(user_id: int, profile_id: int, attempt: int = 1) -> list[dict]:
    """
    Pipeline step 2. Fires both search angles and returns the combined results,
    one per URL, with title and content cleaned and length-bounded. A retry
    attempt asks SearXNG for the matching result page, because the profile (and
    so both angles) is reused while the collection is unchanged and an identical
    query would only repeat the pool that already failed.
    """
    pageno = max(1, attempt)
    profile = PreferenceProfile.objects.get(id=profile_id, user_id=user_id)
    combined: list[dict] = []
    seen_urls: set[str] = set()
    for query in (profile.search_angle_1, profile.search_angle_2):
        for result in searxng_search(query=query, num_results=DISCOVERY_RESULTS_PER_QUERY, pageno=pageno):
            url = result["url"]
            if url and url in seen_urls:
                continue
            seen_urls.add(url)
            combined.append(_bounded_result(result=result))
    return combined


def _next_backup(user_id: int, backups: list[dict], batch: list[dict]) -> dict | None:
    """Pops backups until one still passes dedup against history and this run's picks."""
    known = build_known_fragrances(user_id=user_id) + batch_known(candidates=batch)
    while backups:
        backup = backups.pop(0)
        kept, _ = partition_candidates(candidates=[backup], known=known)
        if kept:
            return backup
    return None


def verify_candidates(
    user_id: int,
    run_id: int,
    candidates: list[dict],
    profile: PreferenceProfile,
    provider: StructuredLLMProvider,
    backups: list[dict] | None = None,
) -> list[dict]:
    """
    Pipeline step 4. Fires one search per candidate, up to 2 in parallel
    (ThreadPoolExecutor(max_workers=2) below — deliberately reduced from 5
    per commit 0bb5bfd to lessen memory pressure on the droplet's 1 vCPU/2GB;
    do not raise this back to 5).

    For each candidate:
    - Confirmed (name appears in a result title): create a Recommendation with
      status='confirmed' and the matching URL as search_source_url.
    - Unconfirmed: create a Recommendation with status='replaced' for the original,
      then create a second Recommendation with status='confirmed' for the next of
      `backups` (the selector's unused entries from the pre-filtered pool, best
      first; no LLM call, linked to its discovery result). Only when none is left,
      call select_replacement to pick from the failed candidate's own search
      results; that answer is dedup-checked against the DB history/collection and
      every other pick in this run. If that call yields no usable pick, the
      candidate is left out; once fewer than MIN_DELIVERED_PICKS can remain, the
      first such error is raised (keeping its retry classification).

    The title check compares the candidate's normalized core name (accents,
    punctuation and concentration words folded) with the normalized title; it
    does not check the house.

    Returns the flat list of all picks (both confirmed and replaced) so
    generate_email_content knows which picks to write rationale for.
    """
    # Lazy import breaks the potential circular dependency:
    # search.py imports llm.py; llm.py imports models.py (not search.py).
    from .llm import CandidateCountError, select_replacement

    # Keyed by position, not name: two same-named candidates from different
    # houses are legitimate and must not share (or overwrite) one future.
    check_deadline()
    with ThreadPoolExecutor(max_workers=2) as executor:
        # A copy of the context per task so the worker threads see the run deadline.
        futures = [
            executor.submit(
                copy_context().run,
                searxng_search,
                query=f"{c['name']} fragrance review site:fragrantica.com OR site:basenotes.net",
            )
            for c in candidates
        ]

    all_picks = []
    replacements: list[dict] = []
    remaining_backups = list(backups or [])
    unreplaced: list[Exception] = []
    for index, candidate in enumerate(candidates):
        results = futures[index].result()
        matching = next(
            (
                r
                for r in results
                if name_in_text(name=candidate["name"], text=r["title"])
            ),
            None,
        )

        if matching:
            matching_url = source_url_or_empty(url=matching["url"])
            Recommendation.objects.create(
                user_id=user_id,
                run_id=run_id,
                name=candidate["name"],
                house=candidate["house"],
                status="confirmed",
                rationale="",
                search_source_url=matching_url,
            )
            all_picks.append(
                {
                    **candidate,
                    "status": "confirmed",
                    "search_source_url": matching_url,
                }
            )
        else:
            Recommendation.objects.create(
                user_id=user_id,
                run_id=run_id,
                name=candidate["name"],
                house=candidate["house"],
                status="replaced",
                rationale="",
                search_source_url="",
            )
            all_picks.append(
                {**candidate, "status": "replaced", "search_source_url": ""}
            )

            batch = [*candidates, *replacements]
            replacement = _next_backup(user_id=user_id, backups=remaining_backups, batch=batch)
            if replacement is None:
                check_deadline()
                try:
                    replacement = select_replacement(
                        user_id=user_id,
                        failed_candidate=candidate,
                        search_results=[_bounded_result(result=r) for r in results],
                        profile=profile,
                        provider=provider,
                        batch_candidates=batch,
                    )
                except (CandidateCountError, StructuredOutputError) as exc:
                    unreplaced.append(exc)
                    if len(candidates) - len(unreplaced) < MIN_DELIVERED_PICKS:
                        raise unreplaced[0]
                    logger.warning(
                        "verify_candidates: user_id=%s run_id=%s no usable replacement (%s); "
                        "shipping fewer picks",
                        user_id,
                        run_id,
                        type(exc).__name__,
                    )
                    continue
                source_url = ""
            else:
                source_url = replacement.get("source_url", "")
            replacements.append(replacement)
            Recommendation.objects.create(
                user_id=user_id,
                run_id=run_id,
                name=replacement["name"],
                house=replacement["house"],
                status="confirmed",
                rationale="",
                search_source_url=source_url,
            )
            all_picks.append(
                {**replacement, "status": "confirmed", "search_source_url": source_url}
            )

    return all_picks
