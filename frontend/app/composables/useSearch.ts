import { useApi, isAuthError } from '~/composables/useApi'

export interface RecommendationHit {
  id: number
  run: number
  run_triggered_at?: string
  name: string
  house: string
  status: 'confirmed' | 'replaced'
}

export interface CollectionHit {
  id: number
  name: string
  house: string
  status: 'own' | 'like' | 'dislike'
}

interface SearchResponse {
  recommendations: RecommendationHit[]
  collection: CollectionHit[]
}

export type SearchState = 'idle' | 'loading' | 'ready' | 'error' | 'throttled'

export const SEARCH_MIN_LENGTH = 2
export const SEARCH_MAX_LENGTH = 100
export const SEARCH_RESULT_CAP = 25
const DEBOUNCE_MS = 250

function isTooManyRequests(err: unknown): boolean {
  if (typeof err !== 'object' || err === null) return false
  const e = err as { status?: unknown; statusCode?: unknown; response?: { status?: unknown } }
  return e.status === 429 || e.statusCode === 429 || e.response?.status === 429
}

export function useSearch() {
  const { api } = useApi()
  const recommendations = ref<RecommendationHit[]>([])
  const collection = ref<CollectionHit[]>([])
  const state = ref<SearchState>('idle')
  const lastQuery = ref('')

  let timer: ReturnType<typeof setTimeout> | null = null
  let controller: AbortController | null = null
  let seq = 0

  function cancel(): void {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    controller?.abort()
    controller = null
    seq++
  }

  function reset(): void {
    cancel()
    recommendations.value = []
    collection.value = []
    lastQuery.value = ''
    state.value = 'idle'
  }

  async function run(query: string): Promise<void> {
    controller?.abort()
    controller = new AbortController()
    const mySeq = ++seq
    lastQuery.value = query
    state.value = 'loading'
    try {
      const data = await api<SearchResponse>('/search/', {
        query: { q: query },
        signal: controller.signal,
      })
      if (mySeq !== seq) return
      recommendations.value = data.recommendations
      collection.value = data.collection
      state.value = 'ready'
    } catch (err: unknown) {
      if (mySeq !== seq) return
      if (isAuthError(err)) return
      state.value = isTooManyRequests(err) ? 'throttled' : 'error'
    }
  }

  // Debounced entry point. Under the minimum length nothing is requested and results clear.
  function setQuery(raw: string): void {
    const query = raw.trim().slice(0, SEARCH_MAX_LENGTH)
    if (query.length < SEARCH_MIN_LENGTH) {
      reset()
      return
    }
    if (timer !== null) clearTimeout(timer)
    // Invalidate any in-flight request for the previous query so it cannot repaint results.
    controller?.abort()
    controller = null
    seq++
    timer = setTimeout(() => {
      timer = null
      void run(query)
    }, DEBOUNCE_MS)
  }

  function retry(): void {
    if (lastQuery.value.length >= SEARCH_MIN_LENGTH) void run(lastQuery.value)
  }

  onUnmounted(cancel)

  return { recommendations, collection, state, setQuery, retry, reset }
}
