import { useApi, isAuthError, isSubscriptionRequired } from '~/composables/useApi'
import type { RatingAction } from '~/utils/rating'
import type { Verdict, Overlap } from '~/utils/evaluations'

export type EvaluationStatus = 'looking_up' | 'awaiting_confirmation' | 'evaluating' | 'done' | 'failed'

export interface EvaluationCandidate {
  name: string
  house: string
  source_url: string
  snippet: string
}

export interface EvaluationDuplicate {
  fragrance_id: number
  name: string
  house: string
  overlap: Overlap
  reason: string
}

export interface CollectionMatch {
  fragrance_id: number
  name: string
  house: string
}

export interface Evaluation {
  id: number
  query: string
  status: EvaluationStatus
  candidates: EvaluationCandidate[]
  name: string
  house: string
  source_url: string
  description_grounded: boolean
  would_enjoy: Verdict | null
  enjoy_reasoning: string
  summary: string
  is_duplicative: boolean
  duplicates: EvaluationDuplicate[]
  already_in_collection: RatingAction | null
  collection_match: CollectionMatch | null
  previously_recommended: boolean
  profile_missing: boolean
  error_message: string
  created_at: string
}

export interface EvaluationQuota {
  detail: string
  limit: number
  used: number
  resets_at: string
}

const POLL_INTERVAL_MS = 3000
const SLOW_POLL_INTERVAL_MS = 6000
const FAST_POLLS = 20  // polls at the fast interval before backing off
// 20 x 3 s + 80 x 6 s = 9 minutes, longer than the 270 s backend deadline plus queue wait
const MAX_POLLS = 100
const MAX_POLL_FAILURES = 3
const HISTORY_LIMIT = 20

interface ApiErrorShape {
  status?: number
  data?: {
    code?: string
    detail?: string
    limit?: number
    used?: number
    resets_at?: string
    retry_after?: number
  }
}

function errorShape(err: unknown): ApiErrorShape {
  return (err ?? {}) as ApiErrorShape
}

export function useEvaluations() {
  const { api } = useApi()
  const { refreshSubscription } = useSubscription()

  const evaluations = ref<Evaluation[]>([])
  const loadingHistory = ref(false)
  const historyLoaded = ref(false)
  const historyError = ref<string | null>(null)
  const current = ref<Evaluation | null>(null)
  const actionError = ref<string | null>(null)
  const quota = ref<EvaluationQuota | null>(null)
  const inFlightConflict = ref(false)
  const subscriptionRequired = ref(false)
  const busy = ref(false)
  const pollTimedOut = ref(false)
  const pollFailed = ref(false)

  let timer: ReturnType<typeof setTimeout> | null = null
  let pollCount = 0
  let pollFailures = 0
  let pollPending = false
  // Bumped by reset()/open() so a response for an abandoned evaluation is discarded.
  let generation = 0

  const history = computed(() => evaluations.value.slice(0, HISTORY_LIMIT))
  const inFlightRow = computed(() =>
    evaluations.value.find(e => e.status === 'looking_up' || e.status === 'awaiting_confirmation' || e.status === 'evaluating') ?? null
  )

  function stopPolling(): void {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    pollCount = 0
    pollFailures = 0
    pollPending = false
  }

  function upsertHistory(row: Evaluation): void {
    const index = evaluations.value.findIndex(e => e.id === row.id)
    if (index === -1) evaluations.value.unshift(row)
    else evaluations.value[index] = row
  }

  function isWorking(row: Evaluation | null): boolean {
    return row?.status === 'looking_up' || row?.status === 'evaluating'
  }

  async function pollOnce(id: number, gen: number): Promise<void> {
    if (pollPending) return
    pollPending = true
    pollCount++
    try {
      const row = await api<Evaluation>(`/evaluations/${id}/`)
      if (gen !== generation) return
      pollFailures = 0
      current.value = row
      upsertHistory(row)
      if (!isWorking(row)) {
        stopPolling()
        return
      }
    } catch (err: unknown) {
      if (gen !== generation || isAuthError(err)) return
      pollFailures++
      if (pollFailures >= MAX_POLL_FAILURES) {
        stopPolling()
        pollFailed.value = true
        return
      }
    } finally {
      pollPending = false
    }
    if (gen === generation && pollCount >= MAX_POLLS && timer !== null) {
      stopPolling()
      pollTimedOut.value = true
    }
  }

  function startPolling(): void {
    stopPolling()
    pollTimedOut.value = false
    pollFailed.value = false
    const row = current.value
    if (!row || !isWorking(row)) return
    const id = row.id
    const gen = generation
    scheduleNextPoll(id, gen)
  }

  // A timeout chain rather than an interval, so the delay can back off after the first FAST_POLLS.
  function scheduleNextPoll(id: number, gen: number): void {
    const delay = pollCount < FAST_POLLS ? POLL_INTERVAL_MS : SLOW_POLL_INTERVAL_MS
    timer = setTimeout(async () => {
      await pollOnce(id, gen)
      // stopPolling() nulls the timer, and a newer generation owns its own chain.
      if (gen === generation && timer !== null) scheduleNextPoll(id, gen)
    }, delay)
  }

  function clearNotices(): void {
    actionError.value = null
    quota.value = null
    inFlightConflict.value = false
    pollTimedOut.value = false
    pollFailed.value = false
  }

  // Maps a failed POST onto the right notice. Returns nothing; the caller stays on its step.
  function handleActionError(err: unknown, fallback: string): void {
    const e = errorShape(err)
    if (isSubscriptionRequired(err)) {
      subscriptionRequired.value = true
      void refreshSubscription(true)
      return
    }
    if (e.status === 429 && e.data?.code === 'evaluation_quota_exceeded' && typeof e.data.limit === 'number') {
      quota.value = {
        detail: e.data.detail ?? '',
        limit: e.data.limit,
        used: e.data.used ?? 0,
        resets_at: e.data.resets_at ?? '',
      }
      return
    }
    if (e.status === 429) {
      const wait = e.data?.retry_after
      actionError.value = wait
        ? `Too many requests. Try again in ${wait} seconds.`
        : 'Too many requests. Please wait a moment and try again.'
      return
    }
    if (e.status === 409 && e.data?.code === 'evaluation_in_progress') {
      inFlightConflict.value = true
      void fetchHistory(true)
      return
    }
    if (e.status === 409 && e.data?.code === 'invalid_state') {
      actionError.value = 'This evaluation has already moved on. Refreshing it now.'
      if (current.value) void open(current.value.id)
      return
    }
    if (e.status === 503) {
      actionError.value = 'Evaluations are temporarily unavailable. Please try again shortly.'
      return
    }
    actionError.value = e.status === 400 ? (e.data?.detail ?? fallback) : fallback
  }

  async function fetchHistory(silent = false): Promise<void> {
    if (!silent) loadingHistory.value = true
    if (!silent) historyError.value = null
    try {
      evaluations.value = await api<Evaluation[]>('/evaluations/')
    } catch (err: unknown) {
      if (isAuthError(err)) return
      if (!silent) historyError.value = 'Could not load your history.'
    } finally {
      if (!silent) loadingHistory.value = false
      historyLoaded.value = true
    }
  }

  async function adopt(row: Evaluation): Promise<void> {
    current.value = row
    upsertHistory(row)
    startPolling()
  }

  async function start(query: string): Promise<void> {
    if (busy.value) return
    busy.value = true
    clearNotices()
    generation++
    try {
      const row = await api<Evaluation>('/evaluations/', { method: 'POST', body: { query } })
      await adopt(row)
    } catch (err: unknown) {
      if (isAuthError(err)) return
      handleActionError(err, 'We could not start that evaluation. Please try again.')
    } finally {
      busy.value = false
    }
  }

  async function postConfirm(body: Record<string, unknown>): Promise<void> {
    const row = current.value
    if (!row || busy.value) return
    busy.value = true
    actionError.value = null
    try {
      const updated = await api<Evaluation>(`/evaluations/${row.id}/confirm/`, { method: 'POST', body })
      await adopt(updated)
    } catch (err: unknown) {
      if (isAuthError(err)) return
      handleActionError(err, 'We could not confirm that choice. Please try again.')
    } finally {
      busy.value = false
    }
  }

  function confirm(index: number): Promise<void> {
    return postConfirm({ candidate_index: index })
  }

  function confirmManual(name: string, house: string): Promise<void> {
    return postConfirm({ manual: { name, house } })
  }

  async function open(id: number): Promise<void> {
    clearNotices()
    const gen = ++generation
    stopPolling()
    try {
      const row = await api<Evaluation>(`/evaluations/${id}/`)
      if (gen !== generation) return
      await adopt(row)
    } catch (err: unknown) {
      if (isAuthError(err) || gen !== generation) return
      actionError.value = 'Could not open that evaluation.'
    }
  }

  async function remove(id: number): Promise<boolean> {
    try {
      await api(`/evaluations/${id}/`, { method: 'DELETE' })
      evaluations.value = evaluations.value.filter(e => e.id !== id)
      if (current.value?.id === id) reset()
      return true
    } catch (err: unknown) {
      if (isAuthError(err)) return false
      const e = errorShape(err)
      if (e.status === 409 && e.data?.code === 'evaluation_in_progress') {
        actionError.value = 'That evaluation is still running, so it can’t be removed yet.'
        await fetchHistory(true)
      } else {
        actionError.value = 'Could not remove that evaluation. Please try again.'
      }
      return false
    }
  }

  function reset(): void {
    generation++
    stopPolling()
    current.value = null
    clearNotices()
  }

  // Resume the single in-flight row so a reload lands on the right step.
  async function resumeInFlight(): Promise<void> {
    const row = inFlightRow.value
    if (row) await open(row.id)
  }

  // Resumes polling after a timeout ("Check again").
  async function checkAgain(): Promise<void> {
    if (current.value) await open(current.value.id)
  }

  onUnmounted(() => {
    generation++
    stopPolling()
  })

  return {
    evaluations,
    history,
    inFlightRow,
    loadingHistory,
    historyLoaded,
    historyError,
    current,
    actionError,
    quota,
    inFlightConflict,
    subscriptionRequired,
    busy,
    pollTimedOut,
    pollFailed,
    fetchHistory,
    start,
    confirm,
    confirmManual,
    open,
    remove,
    reset,
    resumeInFlight,
    checkAgain,
  }
}
