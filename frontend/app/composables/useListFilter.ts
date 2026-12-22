import { useApi, isAuthError } from '~/composables/useApi'
import {
  isTooManyRequests,
  SEARCH_MAX_LENGTH,
  SEARCH_MIN_LENGTH,
  type CollectionHit,
  type RecommendationHit,
  type SearchResponse,
  type SearchScope,
} from '~/composables/useSearch'

/**
 * A page-list filter driven by `?q=`. The server is the matcher, so the page and
 * the search dropdown always agree; the page only filters its rows by id.
 */
export function useListFilter(scope: SearchScope) {
  const { api } = useApi()
  const route = useRoute()
  const router = useRouter()

  const query = computed(() => {
    const raw = Array.isArray(route.query.q) ? route.query.q[0] : route.query.q
    const q = (raw ?? '').trim().slice(0, SEARCH_MAX_LENGTH)
    return q.length >= SEARCH_MIN_LENGTH ? q : ''
  })

  const result = shallowRef<{ q: string; hits: (CollectionHit | RecommendationHit)[]; truncated: boolean } | null>(null)
  const failure = ref<{ q: string; kind: 'error' | 'throttled' } | null>(null)
  let inflight: { q: string; promise: Promise<void> } | null = null
  let seq = 0

  // Results only count while they belong to the query now in the URL.
  const current = computed(() => (query.value && result.value?.q === query.value ? result.value : null))
  const ids = computed(() => (current.value ? new Set(current.value.hits.map(hit => hit.id)) : null))
  const error = computed(() => (query.value && failure.value?.q === query.value ? failure.value.kind : null))
  const pending = computed(() => !!query.value && !current.value && !error.value)

  async function request(q: string, mySeq: number): Promise<void> {
    try {
      const data = await api<SearchResponse>('/search/', { query: { q, scope } })
      if (mySeq !== seq) return
      result.value = { q, hits: data[scope], truncated: data.truncated?.[scope] ?? false }
    } catch (err: unknown) {
      if (mySeq !== seq || isAuthError(err)) return
      // A failed refresh keeps the results already on screen.
      failure.value = { q, kind: isTooManyRequests(err) ? 'throttled' : 'error' }
    }
  }

  /** Ask the server again, e.g. after the underlying list changed. */
  function refresh(): Promise<void> {
    const q = query.value
    if (!q) return Promise.resolve()
    failure.value = null
    inflight = { q, promise: request(q, ++seq) }
    return inflight.promise
  }

  /** Resolves once the current query has results or has failed. */
  async function settle(): Promise<void> {
    while (query.value && !current.value) {
      if (inflight?.q !== query.value) void refresh()
      const awaited = inflight
      await awaited?.promise
      if (inflight === awaited) return
    }
  }

  /** True when a row should be shown: unfiltered, unresolved and failed all show it. */
  function matches(id: number): boolean {
    return ids.value?.has(id) ?? true
  }

  async function apply(raw: string): Promise<void> {
    const q = raw.trim().slice(0, SEARCH_MAX_LENGTH)
    if (!q) {
      if (route.query.q !== undefined) await router.push({ query: { ...route.query, q: undefined } })
      return
    }
    if (q === query.value) return refresh()
    await router.push({ query: { q } })
  }

  watch(query, (q) => {
    if (q) {
      void settle()
      return
    }
    seq++
    inflight = null
    result.value = null
    failure.value = null
  })
  // Client only: the token lives in localStorage.
  onMounted(() => { void settle() })

  return reactive({
    query,
    ids,
    pending,
    error,
    hits: computed(() => current.value?.hits ?? []),
    truncated: computed(() => current.value?.truncated ?? false),
    matches,
    apply,
    refresh,
    settle,
  })
}

export type ListFilter = ReturnType<typeof useListFilter>
