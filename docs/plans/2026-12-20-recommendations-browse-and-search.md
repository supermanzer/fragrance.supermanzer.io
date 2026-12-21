# Recommendations: A–Z view and global search

Branch: `feature/recommendations-browse` (from `main`)

## Goals
1. Keep the Runs page: picks nested under their run, newest run first.
2. Add an alphabetical list of all recommendations.
3. Add one search box that finds fragrances by name and house.

## What exists today
- `GET /api/recommendations/` (`RecommendationListView`): confirmed picks, ordered `-run__triggered_at`,
  unpaginated, serializer `fields = '__all__'` (includes `user` and slug columns, and omits the run date).
- `GET /api/runs/`: runs with `picks` prefetched (confirmed only). The Runs page is built on it.
- `Recommendation` and `Fragrance` both carry `name_slug` / `house_slug` from `IdentitySlugMixin`:
  accent-folded, casefolded, punctuation-stripped. `slugify_name` / `slugify_house` in `slugs.py`.
- Volume is tiny (~5 picks per run, one run a month), so no pagination or index work is needed.

## Decisions

**Search and sort on the slug columns, not raw text.**
`Lower(name)` sorts "Épicée" after "Zest" and `icontains` misses "Ombre" for "Ombré". Normalizing the
query with the same `slugify_*` functions and matching against `name_slug` / `house_slug` gives
accent- and punctuation-insensitive behavior with no Postgres extension. Alpha order is
`order_by('name_slug', 'house_slug', 'id')`. Cost: a seq scan per user, which is fine at this size.
Note the `Recommendation` slug columns are `db_index=False`; do not add an index for this.

**Search scope is exactly recommendations + collection (decided).** It is not an app-wide search: the
search box appears on the recommendations pages (Runs and A–Z) and on the Collection page only, and each
search returns grouped results from both sources. One endpoint.

**Server-side, not client-side.** Client-side filtering of `/runs/` would work for picks alone, but
it can't cover the collection and would duplicate the slug logic in TypeScript.

**Extract the pick row into a shared component.** The rating UI currently lives inline in
`pages/runs/index.vue`. Pull it into `components/PickCard.vue` so the Runs page and the A–Z page can't
drift. Ratings keep going through `useRuns.rateRecommendation`; the A–Z page needs the same local
patch behavior (see `patchRating`), so either reuse the composable or lift the patch into a small
shared helper.

## API

All endpoints are user-scoped (`filter(user=request.user)`; a missing filter is a data-isolation bug).

| Method / path | Change | Notes |
|---|---|---|
| `GET /api/recommendations/` | extend | Add `?ordering=name\|-date` (default `-date`, today's behavior) and `?q=`. Replace `__all__` with an explicit serializer that adds `run_triggered_at` and drops `user`/slugs. `include_replaced` stays. |
| `GET /api/search/?q=` | new | `{ "recommendations": [...], "collection": [...] }`, each capped at 25. `q` stripped, max 100 chars, min 2 chars (else 400). |

Implementation notes:
- A small `matches_identity(qs, q)` helper in `slugs.py`/a queryset method builds
  `Q(name_slug__contains=s) | Q(house_slug__contains=s)` from `slugify_name(q)` / `slugify_house(q)`. Both
  functions are needed because a house slug may differ from a name slug for the same text. Verify what
  `slugify_name` does to a bare query like "dior" or "bleu" (it keeps concentration words and may reject
  "unknown"-like slugs) before relying on it. Add a test for each.
- A multi-word query ("dior sauvage") should require every token to match name OR house, so split on
  whitespace and AND the per-token `Q`s.
- Search throttle: new scope `search` (e.g. `60/min`) via a `UserRateThrottle` subclass. Add the rate to
  `DEFAULT_THROTTLE_RATES`; this endpoint is authenticated and cheap, so the limit only guards a runaway
  typeahead.
- Collection hits return `id, name, house, status` only; do not return `notes` in a typeahead payload.

## Frontend

Per the project workflow this is UI work: **dispatch `ui-designer` first** and produce a spec in
`.claude/design-specs/` before `nuxt-vuetify` starts.

- `pages/recommendations/index.vue` (new): A–Z list. Letter group headers, `PickCard` rows, run date as
  secondary text linking to the run. Nav label "Recommendations" next to "Runs" in `layouts/default.vue`.
  (`pages/recommendations/confirm.vue` already exists as the email-link target; it is unaffected.)
- Global search: a shared `components/FragranceSearch.vue` placed in the page header of `runs/index.vue`,
  `recommendations/index.vue` and `fragrance/index.vue` (not the app bar, since it is not app-wide). Debounced
  ~250 ms, min 2 chars, results in a menu grouped "Recommendations" / "Collection". Cancel the in-flight request on each keystroke.
  Selecting a recommendation navigates to `/runs?run=<id>` and the Runs page opens that panel
  (`openPanels` already exists); selecting a collection item navigates to `/fragrance?q=<name>`.
- `composables/useSearch.ts` (new). Search is a read, so an auth error handling mirrors `useRuns`
  (`isAuthError` swallow).
- The Runs page needs one small change: honor `?run=<id>` on load.

## Tests (`backend/fragrance/tests/recommendations/`)
- Ordering: `name` is accent- and case-insensitive; ties break on house then id.
- Search: accent-insensitive ("ombre" finds "Ombré"), house match, multi-token, 1-char query rejected.
- **Isolation**: user B's picks and collection never appear in user A's results, for both endpoints.
- Replaced picks excluded by default; included with `include_replaced=true`.
- Serializer no longer exposes `user` or slug fields.
- Frontend: component test for `PickCard` rating patch, if the project has a frontend test setup (verify; the
  repo layout shows none under `frontend/`).

## Steps
1. `ui-designer` spec. 2. `django-backend`: serializer, ordering, `q`, `/search/`, throttle, tests;
   state the API contract in its summary. 3. `nuxt-vuetify`: `PickCard` extraction, A–Z page, search box,
   `?run=` support. 4. `/review-loop` scoped to the changed files.

## Open questions
- ~~Search scope~~ Decided: recommendations + collection, available on those pages.
- Should search also cover the user's `PreferenceProfile.owns_list`? Recommended: no, the collection table
  is authoritative.
- Should the A–Z page include `replaced` picks behind a toggle? Default off.

## Estimate
Working days with agent-assisted implementation, including the human review/UAT you'd do between steps.

| Step | Estimate |
|---|---|
| `ui-designer` spec | 0.5 d |
| Backend (ordering, `q`, `/search/`, serializer, throttle, tests) | 0.5-1 d |
| Frontend (`PickCard`, A–Z page, `FragranceSearch` on 3 pages, `?run=`) | 1-1.5 d |
| `/review-loop` + fixes + one re-review | 0.5 d |
| **Total** | **~2.5-3.5 d** (backend and spec run in parallel) |
