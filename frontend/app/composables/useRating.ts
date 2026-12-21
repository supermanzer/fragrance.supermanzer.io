import { useApi } from '~/composables/useApi'
import { ratingLabel, type RatingAction } from '~/utils/rating'

export interface RateOutcome {
  outcome: 'created' | 'already_rated'
  action: RatingAction
}

export interface RatingFeedback {
  message: string
  color: 'success' | 'error' | 'info'
}

interface RatablePick {
  id: number
  name: string
}

// Shared by the Runs and A-Z pages so the rating call and its snackbar copy live in one place.
// `onRated` patches the caller's local list; a full refetch would collapse open expansion panels.
export function useRating(onRated: (pickId: number, action: RatingAction) => void) {
  const { api } = useApi()
  const ratingInFlight = ref<Map<number, RatingAction>>(new Map())

  // Re-throws on genuine failure (network, 400, 404). A 409 is not a failure from the user's
  // perspective: the pick already has a rating, so local state takes the server's existing_action.
  async function rateRecommendation(pickId: number, action: RatingAction): Promise<RateOutcome> {
    ratingInFlight.value.set(pickId, action)
    try {
      const data = await api<{
        id: number
        action: RatingAction
        name: string
        house: string
        already_rated?: boolean
      }>(`/recommendations/${pickId}/rate/`, { method: 'POST', body: { action } })
      onRated(pickId, data.action)
      return { outcome: data.already_rated ? 'already_rated' : 'created', action: data.action }
    } catch (err: unknown) {
      const existingAction = (err as { data?: { existing_action?: RatingAction } })?.data?.existing_action
      if (existingAction) {
        onRated(pickId, existingAction)
        return { outcome: 'already_rated', action: existingAction }
      }
      throw err
    } finally {
      ratingInFlight.value.delete(pickId)
    }
  }

  // Rates and returns the snackbar the page should show.
  async function ratePick(pick: RatablePick, action: RatingAction): Promise<RatingFeedback> {
    try {
      const result = await rateRecommendation(pick.id, action)
      if (result.outcome === 'already_rated') {
        return { message: 'That pick was already rated.', color: 'info' }
      }
      return {
        message: `${pick.name} added to your collection as ${ratingLabel(result.action)}.`,
        color: 'success',
      }
    } catch {
      return { message: "Couldn't save your rating. Please try again.", color: 'error' }
    }
  }

  return { ratingInFlight, rateRecommendation, ratePick }
}
