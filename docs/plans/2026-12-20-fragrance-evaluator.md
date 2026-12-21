# Fragrance evaluator

Branch: `feature/fragrance-evaluator` (from `main`)

## Goal
The user types a fragrance name, picks the exact fragrance from a list of options, and the system sends
their profile plus a description of that fragrance to an LLM, which returns two determinations:
1. Would the user enjoy it?
2. Does it duplicate something in their Owned collection?

## Design summary

One new model, `FragranceEvaluation`, is a small state machine. Both slow steps (web lookup + LLM) run in
Celery and the frontend polls, the same pattern as `RecommendationRun`:

```
looking_up -> awaiting_confirmation -> evaluating -> done
     \______________________\_____________\_______> failed
```

Why async for the lookup too: a lookup is one SearXNG request (30 s timeout) plus one LLM call (90 s
provider timeout). Worst case exceeds gunicorn's 120 s and Cloudflare's limit. This is the same
failure already recorded for the `verify_ai_model` admin button. A polled row avoids it.

Why store the candidates server-side: the confirm request sends only a candidate **index**. The client can
never supply the name, URL or description that reaches the prompt, which keeps the prompt input
server-derived.

## Steps in detail

### 1. Lookup (`looking_up` -> `awaiting_confirmation`)
- Search `"<query>"` limited to `FRAGRANCE_SOURCE_SITES` (fragrantica, basenotes, parfumo) with
  `searxng_search`, reusing the existing `site:` query construction in `search.py`.
- Run the existing `extract_fragrances` (LLM, grounded in the results) to list the specific fragrances named.
  Do **not** ask the model to recall options from memory: it will invent plausible fragrances, and
  the point of this step is the user confirming a real one.
- Dedupe by `(name_slug, house_slug)`, cap at 6, store as `candidates` JSON:
  `[{name, house, source_url, snippet}]`. Zero candidates -> status `awaiting_confirmation` with an empty list,
  and the UI offers "refine your search" (new evaluation) or manual entry (below).
- Cost: 1 LLM call.

### 2. Confirm
`POST /api/evaluations/<id>/confirm/ {candidate_index}` (or `{manual: {name, house}}`) validates the row is
`awaiting_confirmation`, stores `name`, `house`, `source_url`, `description_grounded`, and queues the
evaluate task. Manual entry sets `description_grounded=false`; the prompt then tells the model the
description is unavailable, and the result carries a visible "not verified against a source" note.

### 3. Evaluate (`evaluating` -> `done`)
1. **Deterministic pre-check, no LLM.** If the confirmed identity matches an existing `Fragrance` row for
   the user (reuse the matching in `dedup.py` / `slugs.core_name`), finish immediately:
   "Already in your collection as <status>." Also note if it was previously recommended. This saves a call
   and is more reliable than asking a model.
2. **Description.** One more `searxng_search` on the confirmed name + house (notes, accords, perfumer),
   keep results whose title passes the same core-name title check `verify_candidates` uses, truncate each to
   `MAX_RESULT_CONTENT_CHARS`. Falls back to the stored lookup snippet.
3. **Context.** Latest `PreferenceProfile` (loved / liked / disliked notes) if one exists; otherwise
   collection only, and the result says the profile was missing. Plus the **Owned** fragrances straight
   from the `Fragrance` table, each with a numeric index and the user's notes, bounded to `MAX_COLLECTION_SIZE`
   and passed through `normalize_label`. The duplicate check must use the table, not the profile's
   LLM-written `owns_list`, which can be stale or wrong. Also include liked/disliked names (not just owned)
   so the enjoy judgment sees them.
4. **One structured call** via `get_active_provider(enum_required=True)` (enums are in the schema, so the
   conformance-verified model requirement applies, as for the email call). Prompt lives in `llm.py` beside the
   others; schema:

```jsonc
{
  "would_enjoy": "likely | maybe | unlikely",
  "enjoy_reasoning": "string",
  "duplicates": [{ "owned_index": 3, "overlap": "high | medium | low", "reason": "string" }],
  "is_duplicative": true,
  "summary": "string"
}
```

5. **Validate before saving**, like `parse_selection` does for candidate indexes: every `owned_index` must be one
   that was sent; drop or reject others (one re-ask, mirroring `MAX_DEDUP_REASKS`). `is_duplicative` is
   derived server-side from the validated list (any `high`, or `medium` per a documented rule) rather than
   trusted from the model. Run free text through `grounding.py` and reject output containing links.
6. Persist `duplicates` as `[{fragrance_id, overlap, reason}]` (resolve the index to a real `Fragrance` id), and
   snapshot `provider_family` / `provider_model_id` like `RecommendationRun` does.
- Cost: 1 LLM call (2 with a re-ask). Whole feature <= 4 calls per evaluation, far under the 16-call run cap, and
  that cap is per pipeline attempt so it does not apply; set a smaller explicit limit here anyway.

## Prompt-injection stance
Search snippets are untrusted web text. Mitigations, all already idioms in this repo: `normalize_label` on
every interpolated value, snippets delimited and labeled as data in the prompt, enum-constrained output,
links rejected, and UI rendering as plain text (never `v-html`). The worst a poisoned snippet can do is skew one
verdict for the user who searched it; no write to other users' data and no tool use is involved.

## Data model

`FragranceEvaluation` (user-scoped; migrations only via `makemigrations`):

| Field | Notes |
|---|---|
| `user` FK | `CASCADE`, `related_name="evaluations"` |
| `query` | raw user text, max 200, stored for display only |
| `status` | `looking_up / awaiting_confirmation / evaluating / done / failed` |
| `candidates` | JSON, set by lookup |
| `name`, `house`, `source_url`, `description_grounded` | set on confirm; `IdentitySlugMixin` gives slugs |
| `profile` FK | `SET_NULL`, the profile used, nullable |
| `would_enjoy`, `enjoy_reasoning`, `summary` | result |
| `is_duplicative`, `duplicates` JSON | result |
| `already_in_collection` | text status or null, from the pre-check |
| `provider_family`, `provider_model_id` | snapshot |
| `celery_task_id`, `error_message`, `created_at` | error text through `sanitize_sdk_error_message` only |

Not a `Recommendation` and not part of the dedup guard: an evaluation never affects what the monthly pipeline may
recommend.

## API

All user-scoped, authenticated.

| Method / path | Purpose |
|---|---|
| `POST /api/evaluations/` `{query}` | create + queue lookup -> `202 {id}` |
| `GET /api/evaluations/` | history, newest first |
| `GET /api/evaluations/<id>/` | poll one |
| `POST /api/evaluations/<id>/confirm/` | `{candidate_index}` or `{manual:{name,house}}` -> `202` |
| `DELETE /api/evaluations/<id>/` | remove from history |

Guards:
- One in-flight evaluation per user (409/429, as `RecommendationRunViewSet.trigger` does).
- Throttle scope `evaluate` (e.g. `10/min`).
- **Daily cap infrastructure, off by default.** Setting `EVALUATION_DAILY_CAP` (env `EVALUATION_DAILY_CAP`,
  parsed to `int | None`, default `None`). `None` means no limit is enforced. An integer N limits each user to N
  evaluations per rolling 24 h, counted from `FragranceEvaluation.created_at` (every row counts, including `failed`
  ones; this blocks retry-spam and needs no counter table). `0` blocks all evaluations. Reject non-integer or
  negative env values at startup rather than silently treating them as `None`.
- A single function `evaluation_allowed(user) -> QuotaResult(allowed, limit, used, resets_at)` in `services.py` is
  the only place quota logic lives, so the subscription work can later swap in a plan-based limit without
  touching views. Over the cap returns `429` with `{detail, limit, used, resets_at}`; the confirm step is not
  charged again (the row was counted at creation). No billing code in this branch.
- `query` validation: strip, 2-200 chars, passed through `sanitize_query` before any search.
- Task mirrors `monthly_fragrance_run`'s soft time limit/deadline handling and marks `failed` on any exception.

## Frontend (needs a `ui-designer` spec first)
- `pages/evaluate/index.vue`: search field -> options list (name, house, snippet, source link) -> confirm -> result
  card. A stepper or inline progression; designer's call.
- Result card: enjoy verdict chip, reasoning, a "Possible duplicates" section linking to each owned fragrance with its
  overlap level, and "Add to collection" (opens the existing add flow prefilled; status `own` / `like` /
  `dislike`, so it is the user's choice, not the model's).
- `composables/useEvaluations.ts`: modeled on `useRuns` (polling, `isAuthError`, unmount cleanup), with a short interval
  (~3 s, cap ~40 polls).
- Nav item "Evaluate". History list below the form.

## Tests (`backend/fragrance/tests/evaluations/`)
Use the same fake-provider approach as `tests/pipeline` and `tests/ai` (confirm the fixture name when starting).
- State machine: invalid transitions rejected (confirm on `done`, double confirm).
- Pre-check short-circuits with zero LLM calls when already in the collection.
- Index validation: model returns an unsent `owned_index` -> rejected/re-asked; `is_duplicative` derived server-side.
- Link in model text rejected.
- **Isolation**: user B cannot read, confirm or delete user A's evaluation; candidates never leak across users.
- Quota: `None` never blocks; cap N blocks the (N+1)th within 24 h and frees after the window; `0` blocks;
  invalid env values fail at startup; cap is per user; in-flight guard returns its status code.
- Missing profile -> evaluation still completes and flags it.
- Provider/SearXNG failure -> `failed` with a sanitized `error_message`.

## Build order
0. **Spike (half a day, before any UI):** run the lookup pipeline against ~20 real fragrances, including ones with
   shared names, flankers and concentrations. SearXNG engine blocking is a known open problem
   (`project_searxng_search_quality`); if lookup quality is poor, fix or replace the search source first or
   this feature will feel broken regardless of UI.
1. Model + migration, services (pre-check, quota), prompt + schema + validation in `llm.py`.
2. Lookup and evaluate Celery tasks, views, throttles, tests.
3. `ui-designer` spec, then `nuxt-vuetify`.
4. `/review-loop`.

## Open questions
- Cap value and per-plan differences: deferred to the subscription work; the cap ships as `None`.
- Keep evaluation history indefinitely, or prune after N days?
- Should a "likely enjoy + not duplicative" result offer to add the fragrance to a wishlist? That would need a new
  `status` value (`FRAGRANCE_STATUSES` is own/like/dislike) and touches the profile prompt, so it is out of scope here.

## Estimate
Working days with agent-assisted implementation, including human review between steps.

| Step | Estimate |
|---|---|
| Step 0 spike (lookup quality on ~20 fragrances) | 0.5 d, **gates the rest**; +1-2 d if search needs fixing |
| Model, migration, services (pre-check, quota), prompt/schema/validation | 1 d |
| Lookup + evaluate tasks, views, throttles, tests | 1-1.5 d |
| `ui-designer` spec | 0.5 d (parallel with backend) |
| Frontend (page, polling composable, result card, history) | 1.5 d |
| `/review-loop` + fixes + one re-review | 1 d |
| **Total** | **~5-6 d**, or ~7-8 d if the spike finds poor search quality |
