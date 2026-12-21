import { useApi, isAuthError } from '~/composables/useApi'
import type { Recommendation } from '~/composables/useRuns'
import { useRating } from '~/composables/useRating'
import type { RatingAction } from '~/utils/rating'

export function useRecommendations() {
  const { api } = useApi()
  const picks = ref<Recommendation[]>([])
  const loading = ref(false)
  const hasLoaded = ref(false)
  const error = ref<string | null>(null)

  // Server order is authoritative; the list is never re-sorted client-side.
  async function fetchRecommendations(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      picks.value = await api<Recommendation[]>('/recommendations/', { query: { ordering: 'name' } })
    } catch (err: unknown) {
      if (isAuthError(err)) return
      error.value = (err as { data?: { detail?: string } })?.data?.detail ?? 'We couldn\'t load your recommendations.'
    } finally {
      loading.value = false
      hasLoaded.value = true
    }
  }

  function patchRating(pickId: number, action: RatingAction): void {
    const pick = picks.value.find(p => p.id === pickId)
    if (pick) pick.rating = action
  }

  const { ratingInFlight, ratePick } = useRating(patchRating)

  return { picks, loading, hasLoaded, error, ratingInFlight, fetchRecommendations, ratePick }
}
