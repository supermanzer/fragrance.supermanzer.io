<template>
  <div class="pt-8">
    <v-row justify="center">
      <v-col cols="12" md="8" lg="7">
        <div class="mb-8">
          <h1 class="text-h3 font-weight-regular">Evaluate</h1>
          <p class="text-body-2 text-medium-emphasis mt-1">
            Check a fragrance against your collection and taste profile
          </p>
        </div>

        <AppAlert v-model="actionError" class="mb-4" />

        <v-alert
          v-if="needsSubscription"
          type="info"
          variant="tonal"
          rounded="lg"
          class="mb-4"
          title="Evaluating needs an active subscription"
        >
          Your account is read-only right now, so new evaluations are paused. Your past evaluations are still below.
          <template #append>
            <v-btn variant="flat" color="primary" rounded="lg" to="/billing">{{ billingLabel }}</v-btn>
          </template>
        </v-alert>

        <v-alert
          v-if="inFlightConflict && !needsSubscription"
          type="info"
          variant="tonal"
          rounded="lg"
          class="mb-4"
        >
          You already have an evaluation in progress. Finish it first, or start over.
          <template #append>
            <v-btn v-if="inFlightRow" variant="text" rounded="lg" @click="open(inFlightRow.id)">Open it</v-btn>
          </template>
        </v-alert>

        <v-alert v-if="quota" type="info" variant="tonal" rounded="lg" class="mb-4">
          <div class="font-weight-medium">You have reached your evaluation limit</div>
          <template v-if="quota.limit === 0">Evaluations are not available on your account right now.</template>
          <template v-else>
            You have used {{ quota.used }} of {{ quota.limit }} evaluations in the last 24 hours. You can evaluate again
            <time :datetime="quota.resets_at">{{ resetsAt }}</time>.
          </template>
        </v-alert>

        <v-alert v-if="pollTimedOut || pollFailed" type="warning" variant="tonal" rounded="lg" class="mb-4">
          {{ pollFailed ? 'We could not check on this evaluation. It may still finish.' : 'This is taking longer than expected. It may still finish.' }}
          <template #append>
            <v-btn variant="text" rounded="lg" @click="checkAgain">Check again</v-btn>
            <v-btn variant="text" rounded="lg" @click="startOver">Start over</v-btn>
          </template>
        </v-alert>

        <div class="mb-10">
          <v-fade-transition mode="out-in">
            <EvaluationSearchForm
              v-if="step === 'search'"
              key="search"
              ref="searchRef"
              :busy="busy"
              :disabled="needsSubscription || !!quota"
              :initial-query="refineQuery"
              @submit="start"
            />

            <EvaluationProgress
              v-else-if="step === 'looking-up' && current"
              key="looking-up"
              ref="stepRef"
              phase="looking_up"
              :query="current.query"
              @cancel="startOver"
            />

            <EvaluationCandidates
              v-else-if="step === 'candidates' && current"
              :key="`candidates-${current.id}`"
              ref="stepRef"
              :candidates="current.candidates"
              :query="current.query"
              :busy="busy"
              @choose="confirm"
              @manual="payload => confirmManual(payload.name, payload.house)"
              @refine="refine"
            />

            <EvaluationProgress
              v-else-if="step === 'evaluating' && current"
              key="evaluating"
              ref="stepRef"
              phase="evaluating"
              :name="current.name"
              :house="current.house"
            />

            <EvaluationResult
              v-else-if="step === 'result' && current"
              :key="`result-${current.id}`"
              ref="stepRef"
              :evaluation="current"
              :added="addedIds.has(current.id)"
              @add="addOpen = true"
              @reset="startOver"
            />

            <div v-else-if="step === 'failed' && current" key="failed">
              <v-alert type="error" variant="tonal" rounded="lg">
                <h2 ref="failedHeading" tabindex="-1" class="text-body-1 font-weight-medium">
                  We could not finish this evaluation.
                </h2>
                <p class="mb-0">{{ current.error_message || 'Something went wrong. Please try again.' }}</p>
                <template #append>
                  <v-btn
                    variant="text"
                    rounded="lg"
                    :loading="busy"
                    :disabled="needsSubscription"
                    @click="retry"
                  >
                    Try again
                  </v-btn>
                  <v-btn variant="text" rounded="lg" @click="startOver">New evaluation</v-btn>
                </template>
              </v-alert>
            </div>
          </v-fade-transition>
        </div>

        <EvaluationHistory
          :items="history"
          :loading="loadingHistory && !historyLoaded"
          :error="historyError"
          @open="open"
          @remove="onRemove"
          @retry="fetchHistory()"
        />
      </v-col>
    </v-row>

    <EvaluationAddDialog
      v-if="current"
      v-model="addOpen"
      :name="current.name"
      :house="current.house"
      @added="onAdded"
    />

    <AppSnackbar
      v-model="snackbar"
      :message="snackbarText"
      :color="snackbarColor"
    />
  </div>
</template>

<script setup lang="ts">
import type { Fragrance } from '~/composables/useFragrance'

const {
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
} = useEvaluations()
const { isLapsed, lapsedKind } = useSubscription()

type Step = 'search' | 'looking-up' | 'candidates' | 'evaluating' | 'result' | 'failed'

const searchRef = ref<{ focusField: () => void } | null>(null)
const stepRef = ref<{ focusHeading: () => void } | null>(null)
const failedHeading = ref<HTMLElement | null>(null)
const addOpen = ref(false)
const addedIds = ref<Set<number>>(new Set())
const snackbar = ref(false)
const snackbarText = ref('')
const snackbarColor = ref<'success' | 'error'>('success')
// Set by "refine" so the search field comes back holding the earlier query.
const refineQuery = ref('')

// Lapsed accounts keep read access; a 402 from the server also flips this immediately.
const needsSubscription = computed(() => isLapsed.value || subscriptionRequired.value)
const billingLabel = computed(() =>
  lapsedKind.value === 'lapsed' ? 'Renew' : lapsedKind.value === 'revoked' ? 'See details' : 'View plans'
)

const resetsAt = computed(() =>
  quota.value?.resets_at
    ? new Date(quota.value.resets_at).toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' })
    : ''
)

const step = computed<Step>(() => {
  const row = current.value
  if (!row) return 'search'
  switch (row.status) {
    case 'looking_up': return 'looking-up'
    case 'awaiting_confirmation': return 'candidates'
    case 'evaluating': return 'evaluating'
    case 'failed': return 'failed'
    default: return 'result'
  }
})

function startOver(): void {
  refineQuery.value = ''
  reset()
}

function refine(): void {
  refineQuery.value = current.value?.query ?? ''
  reset()
}

async function retry(): Promise<void> {
  const query = current.value?.query
  if (query) await start(query)
}

async function onRemove(id: number): Promise<void> {
  const removed = await remove(id)
  if (!removed && actionError.value) {
    snackbarText.value = actionError.value
    snackbarColor.value = 'error'
    snackbar.value = true
  }
}

function onAdded(fragrance: Fragrance): void {
  if (current.value) addedIds.value = new Set(addedIds.value).add(current.value.id)
  snackbarText.value = `Added ${fragrance.name} to your collection`
  snackbarColor.value = 'success'
  snackbar.value = true
}

// Move focus to the new step's heading (or the search field) after each transition.
watch(step, async (next) => {
  await nextTick()
  if (next === 'search') searchRef.value?.focusField()
  else if (next === 'failed') failedHeading.value?.focus()
  else stepRef.value?.focusHeading()
})

onMounted(async () => {
  await fetchHistory()
  await resumeInFlight()
})
</script>
