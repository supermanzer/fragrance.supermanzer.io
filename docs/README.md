# docs/

Design and implementation plans. Code is the source of truth for current behavior; these
documents record intent and the reasoning behind it.

| Plan | Branch | Status |
|---|---|---|
| [Recommendations browse + global search](plans/2026-12-20-recommendations-browse-and-search.md) | `feature/recommendations-browse` | Planned |
| [Fragrance evaluator](plans/2026-12-20-fragrance-evaluator.md) | `feature/fragrance-evaluator` | Planned (start with the spike) |

Both branch from `main`, independent of the unfinished subscription work on
`feature/beta-waitlist-subscriptions`. Any billing gating is deferred to one hook per feature
(see each plan) so the two lines of work merge without touching each other's code.

## Combined timeline
Run in parallel on separate worktrees: ~6 working days elapsed (feature 1 ~3 d, feature 2 ~5-6 d). The
evaluator spike is the only schedule risk.
