<template>
  <div class="pt-8">
    <div class="d-flex flex-column flex-sm-row align-sm-start justify-space-between ga-4 mb-8">
      <div class="d-flex flex-column">
        <h1 class="text-h3 mb-1">Runs</h1>
        <p class="text-body-2 text-medium-emphasis mb-0">Monthly AI-curated fragrance picks</p>
      </div>

      <VFadeTransition mode="out-in">
        <VSkeletonLoader
          v-if="headerMode === 'unknown'"
          key="unknown"
          type="text"
          width="180"
        />

        <div
          v-else-if="headerMode === 'staff'"
          key="staff"
          class="d-flex flex-column align-start align-sm-end"
          style="max-width: 280px"
        >
          <LapsedGate
            :locked="!staffAvailable"
            label="Run now"
            :reason="triggerReason"
          >
            <VBtn
              color="primary"
              variant="flat"
              rounded="lg"
              prepend-icon="mdi-play-outline"
              :disabled="!staffAvailable"
              :loading="triggering"
              @click="trigger"
            >
              Run now
            </VBtn>
          </LapsedGate>
          <p class="text-caption text-medium-emphasis mb-0 mt-2 text-sm-right">
            Staff only. Starts a run outside the schedule.
          </p>
          <p
            v-if="retryBlocksStaff"
            class="text-caption text-medium-emphasis mb-0 mt-1 text-sm-right"
          >
            {{ retryBlockNote }}
          </p>
        </div>

        <div
          v-else-if="headerMode === 'first-picks'"
          key="first-picks"
          class="d-flex flex-column align-start align-sm-end"
          style="max-width: 280px"
        >
          <VBtn
            color="primary"
            variant="flat"
            rounded="lg"
            :loading="triggering"
            @click="trigger"
          >
            Get my first picks
          </VBtn>
        </div>

        <div
          v-else-if="headerLine"
          :key="headerMode"
          class="d-flex flex-column align-start align-sm-end"
          style="max-width: 280px"
        >
          <p class="text-body-2 text-medium-emphasis mb-0 text-sm-right">{{ headerLine }}</p>
          <VBtn
            variant="text"
            color="primary"
            rounded="lg"
            size="small"
            class="px-0 px-sm-3"
            to="/settings"
          >
            Change schedule
          </VBtn>
        </div>
      </VFadeTransition>
    </div>

    <FragranceSearch
      scope="recommendations"
      class="mb-8"
      :list-filter="listFilter"
      @filter="listFilter.apply"
    />

    <RunStatusNotice
      v-if="!loading && !error && runs.length"
      :kind="noticeKind === 'none' ? null : noticeKind"
      :title="noticeTitle"
      :body="noticeBody"
      :show-support="noticeKind === 'exhausted'"
    />

    <VFadeTransition mode="out-in">
      <VSkeletonLoader
        v-if="loading || listFilter.pending"
        key="loading"
        type="list-item-two-line@4"
      />

      <VAlert
        v-else-if="error"
        key="error"
        type="error"
        variant="tonal"
        rounded="lg"
        class="mb-6"
      >
        {{ error }}
        <template #append>
          <VBtn
            variant="text"
            color="error"
            @click="fetchRuns()"
          >
            Retry
          </VBtn>
        </template>
      </VAlert>

      <div
        v-else-if="!runs.length"
        key="empty"
        class="text-center pa-8"
      >
        <VIcon
          icon="mdi-flask-outline"
          size="64"
          class="text-medium-emphasis mb-4"
        />
        <p class="text-body-1 text-medium-emphasis">No runs yet.</p>
        <template v-if="isLapsed">
          <p class="text-body-2 text-medium-emphasis mt-1">
            Recommendations arrive by email once you have an active subscription.
          </p>
          <VBtn
            color="primary"
            variant="flat"
            rounded="lg"
            class="mt-6"
            to="/billing"
          >
            View plans
          </VBtn>
        </template>
        <template v-else-if="isStaff">
          <p class="text-body-2 text-medium-emphasis mt-1">
            Start a run to generate your first set of up to five fragrance picks, curated from your collection.
          </p>
          <LapsedGate
            :locked="!staffAvailable"
            label="Run now"
            :reason="triggerReason"
          >
            <VBtn
              color="primary"
              variant="flat"
              rounded="lg"
              class="mt-6"
              prepend-icon="mdi-play-outline"
              :disabled="!staffAvailable"
              :loading="triggering"
              @click="trigger"
            >
              Run now
            </VBtn>
          </LapsedGate>
          <p
            v-if="retryBlocksStaff"
            class="text-caption text-medium-emphasis mt-2 mb-0"
          >
            {{ retryBlockNote }}
          </p>
        </template>
        <template v-else-if="known">
          <p class="text-body-2 text-medium-emphasis mt-1">{{ emptyLine }}</p>
          <div class="d-flex flex-column align-center ga-2 mt-6">
            <VBtn
              v-if="firstRunAvailable"
              color="primary"
              variant="flat"
              rounded="lg"
              :loading="triggering"
              @click="trigger"
            >
              Get my first picks
            </VBtn>
            <VBtn
              variant="text"
              color="primary"
              rounded="lg"
              to="/settings"
            >
              Check your schedule
            </VBtn>
          </div>
        </template>
        <VSkeletonLoader
          v-else
          type="text"
          width="240"
          class="mx-auto mt-1"
        />
      </div>

      <div
        v-else-if="!visibleRuns.length"
        key="no-matches"
        class="text-center pa-8"
      >
        <VIcon
          icon="mdi-text-search-variant"
          size="64"
          class="text-medium-emphasis mb-4"
        />
        <p class="text-body-1 text-medium-emphasis mb-6">No matches for “{{ listFilter.query }}”.</p>
        <VBtn
          variant="text"
          rounded="lg"
          @click="listFilter.apply('')"
        >
          Clear filter
        </VBtn>
      </div>

      <VExpansionPanels
        v-else
        key="populated"
        variant="accordion"
        multiple
        v-model="openPanels"
      >
        <VExpansionPanel
          v-for="run in visibleRuns"
          :id="`run-${run.id}`"
          :key="run.id"
          class="run-panel"
        >
          <VExpansionPanelTitle>
            <!-- mr-12 keeps the chips clear of the link button positioned beside the title -->
            <div class="d-flex align-center w-100 mr-12">
              <span class="text-body-1">{{ formatDate(run.triggered_at) }}</span>

              <template v-if="run.status === 'failed'">
                <VChip
                  size="small"
                  variant="tonal"
                  :color="failedChip(run).color"
                  class="ml-4"
                >
                  {{ failedChip(run).label }}
                </VChip>
              </template>
              <template v-else-if="run.status === 'pending'">
                <VChip
                  size="small"
                  variant="tonal"
                  color="warning"
                  class="ml-4"
                >
                  Pending
                </VChip>
              </template>
              <template v-else-if="run.status === 'running'">
                <VChip
                  size="small"
                  variant="tonal"
                  color="info"
                  class="ml-4"
                >
                  Running
                </VChip>
              </template>
              <template v-else-if="run.email_status === 'pending'">
                <VChip
                  size="small"
                  variant="tonal"
                  color="warning"
                  class="ml-4"
                >
                  Sending&hellip;
                </VChip>
                <VIcon
                  icon="mdi-email-sync-outline"
                  size="18"
                  class="text-medium-emphasis ml-2"
                />
              </template>
              <template v-else-if="run.email_status === 'failed'">
                <VChip
                  size="small"
                  variant="tonal"
                  color="error"
                  class="ml-4"
                >
                  Email failed
                </VChip>
              </template>
              <template v-else-if="run.email_status === 'sent'">
                <VIcon
                  icon="mdi-email-check-outline"
                  size="18"
                  class="text-medium-emphasis ml-2"
                />
              </template>
              <template v-else>
                <!-- done, email_status === null -->
                <VIcon
                  icon="mdi-email-off-outline"
                  size="18"
                  class="text-medium-emphasis ml-2"
                />
              </template>
            </div>
          </VExpansionPanelTitle>

          <!-- Sibling of the title, not a child: the title renders a <button>, and a link
               inside it would be invalid HTML and would toggle the panel when clicked. -->
          <div class="run-link">
            <VBtn
              :href="`#run-${run.id}`"
              icon="mdi-link-variant"
              variant="text"
              size="small"
              density="comfortable"
              class="text-medium-emphasis"
              :aria-label="`Link to the ${formatDate(run.triggered_at)} run`"
              @click="copyRunLink($event, run.id)"
            />
          </div>

          <VExpansionPanelText>
            <!-- In progress -->
            <template v-if="run.status === 'pending' || run.status === 'running'">
              <VProgressLinear
                indeterminate
                color="primary"
                :height="2"
                rounded
                class="mb-4"
              />
              <p
                v-if="run.attempt > 1"
                class="text-caption text-medium-emphasis mb-1"
              >
                We're trying again automatically.
              </p>
              <p class="text-body-2 text-medium-emphasis">
                Curating your picks — this takes about 2 minutes.
              </p>
            </template>

            <!-- Pipeline failed -->
            <template v-else-if="run.status === 'failed'">
              <p class="text-body-2 mb-0">{{ failedSentence(run) }}</p>
              <VAlert
                v-if="isStaff && run.error_message"
                type="error"
                variant="tonal"
                density="compact"
                rounded="lg"
                class="mt-4"
              >
                <p class="text-subtitle-2 mb-1">Staff detail</p>
                {{ run.error_message }}
              </VAlert>
            </template>

            <!-- Done (all done sub-states share intro + picks; email alert is conditional) -->
            <template v-else>
              <VAlert
                v-if="run.email_status === 'failed' || run.email_status === null"
                type="warning"
                variant="tonal"
                rounded="lg"
                density="compact"
                class="mb-4"
              >
                {{ run.email_status === 'failed' ? 'Email delivery failed.' : 'Email not yet sent.' }}
                <template #append>
                  <LapsedGate
                    :locked="isLapsed"
                    label="Resend"
                    reason="Resending needs an active subscription."
                    location="top"
                  >
                    <VBtn
                      color="warning"
                      variant="flat"
                      size="small"
                      rounded="lg"
                      :loading="resending.has(run.id)"
                      :disabled="isLapsed"
                      @click="handleResend(run.id)"
                    >
                      Resend
                    </VBtn>
                  </LapsedGate>
                </template>
              </VAlert>

              <p
                v-if="run.attempt > 1"
                class="text-caption text-medium-emphasis mb-2"
              >
                Delivered after an automatic retry.
              </p>

              <p
                v-if="run.intro"
                class="text-body-2 font-italic mb-6"
                style="max-width: 640px"
              >
                {{ run.intro }}
              </p>

              <p
                v-if="run.picks.length"
                class="text-caption text-medium-emphasis mb-4"
              >
                {{ run.picks.length }} {{ listFilter.ids ? (run.picks.length === 1 ? 'matching pick' : 'matching picks') : 'picks this month' }}
              </p>

              <div class="d-flex flex-column">
                <template
                  v-for="(pick, index) in run.picks"
                  :key="pick.id"
                >
                  <VDivider v-if="index > 0" class="my-2" />
                  <PickCard
                    :pick="pick"
                    :rating-in-flight="ratingInFlight.get(pick.id) ?? null"
                    :highlighted="highlightedPick === pick.id"
                    @rate="handleRate"
                  />
                </template>
              </div>
            </template>
          </VExpansionPanelText>
        </VExpansionPanel>
      </VExpansionPanels>
    </VFadeTransition>

    <!-- Snackbar for transient feedback. One-way :model-value avoids Vuetify
         fighting the ref on timeout: the update:model-value handler nulls the
         ref so `:model-value` settles to false and the snackbar closes cleanly. -->
    <!-- Light surface with a status-coloured outline and icon, like the app's tonal alerts
         but opaque so it stays legible over page content. -->
    <VSnackbar
      :model-value="!!snackbar"
      :timeout="4000"
      color="surface"
      variant="elevated"
      :elevation="3"
      rounded="lg"
      location="top"
      :class="['runs-snackbar', `runs-snackbar--${snackbar?.color ?? 'info'}`]"
      @update:model-value="(v) => { if (!v) snackbar = null }"
    >
      <div class="d-flex align-center ga-3">
        <VIcon
          :icon="snackbarIcon"
          :color="snackbar?.color"
          size="22"
        />
        <span class="text-body-2">{{ snackbar?.message }}</span>
      </div>
    </VSnackbar>
  </div>
</template>

<script setup lang="ts">
import { useRuns, type Recommendation, type RecommendationRun } from '~/composables/useRuns'
import { isSubscriptionRequired } from '~/composables/useApi'
import { useGoTo } from 'vuetify'
import type { RatingAction } from '~/utils/rating'
import { prefersReducedMotion } from '~/utils/browse'
import { useListFilter } from '~/composables/useListFilter'

const {
  runs,
  loading,
  triggering,
  error,
  hasActiveRun,
  resending,
  ratingInFlight,
  fetchRuns,
  triggerRun,
  resendEmail,
  ratePick,
} = useRuns()
const {
  isLapsed,
  isStaff,
  known,
  quota,
  refreshSubscription,
} = useSubscription()

const newest = computed(() => newestRun(runs.value))
const noticeKind = computed(() => runNotice({ isLapsed: isLapsed.value, newest: newest.value }))

// Any run pending/running, or a failed run whose retry is queued, blocks a manual start.
const anyActive = computed(() => runs.value.some(isRunActive))
const staffAvailable = computed(() => isStaff.value && !anyActive.value)
const firstRunAvailable = computed(
  () => known.value && !isStaff.value && !isLapsed.value && !anyActive.value && quota.value?.first_run_available === true,
)
const nextRunAt = computed(() => quota.value?.next_run_at ?? null)

const retryBlocksStaff = computed(
  () => isStaff.value && runs.value.some(isRetryBlocking),
)
const retryBlockNote = 'A retry is scheduled; Run now is unavailable until it finishes.'

const triggerReason = computed(() => 'A run is already in progress')

type HeaderMode = 'unknown' | 'staff' | 'first-picks' | 'curating' | 'next-date' | 'monthly' | 'none'
const headerMode = computed<HeaderMode>(() => {
  if (!known.value) return 'unknown'
  if (isStaff.value) return 'staff'
  if (isRunInFlight(newest.value)) return 'curating'
  if (isLapsed.value) return 'none'
  if (firstRunAvailable.value) return 'first-picks'
  const n = newest.value
  if (n?.status === 'failed' && (n.retry?.state === 'scheduled' || n.retry?.state === 'exhausted')) return 'none'
  return nextRunAt.value ? 'next-date' : 'monthly'
})
const headerLine = computed(() => {
  switch (headerMode.value) {
    case 'curating': return 'Curating your picks now.'
    case 'next-date': return `Your next picks arrive on ${formatNextRunDate(nextRunAt.value!)}.`
    case 'monthly': return 'Your picks arrive by email on your monthly schedule.'
    default: return ''
  }
})

const emptyLine = computed(() =>
  nextRunAt.value
    ? `Your first set of up to five picks will arrive by email on ${formatNextRunDate(nextRunAt.value)}. They'll appear here too.`
    : "Your first set of up to five picks will arrive by email on your monthly schedule. They'll appear here too.",
)

const supportEmail = useSupportEmail()

const noticeTitle = computed(() => {
  switch (noticeKind.value) {
    case 'retrying': return "This month's run didn't finish. We're on it."
    case 'running-again': return 'Trying again now'
    case 'exhausted': return "We couldn't create this month's picks"
    case 'stopped': return "This month's run didn't finish"
    default: return ''
  }
})
const noticeBody = computed(() => {
  const run = newest.value
  if (!run) return ''
  switch (noticeKind.value) {
    case 'retrying':
      return "This run ran into a problem on our side. We'll try again automatically, so there's nothing you need to do. We've emailed you a short note too."
    case 'running-again':
      return "We're trying again now. Your picks will arrive by email as soon as they're ready."
    case 'exhausted':
      return `We couldn't complete this run. We've been alerted and are looking into it. If you'd like to hear from us directly, write to ${supportEmail}.`
    case 'stopped':
      return `We won't try again while your account is read-only. Once your subscription is active again, write to ${supportEmail} and we'll look at it.`
    default:
      return ''
  }
})

function failedChip(run: RecommendationRun): { label: string; color: string } {
  return run.retry?.state === 'scheduled' && !isLapsed.value
    ? { label: 'Retrying', color: 'info' }
    : { label: "Didn't finish", color: 'error' }
}

function failedSentence(run: RecommendationRun): string {
  if (isLapsed.value) return "This run didn't finish."
  switch (run.retry?.state) {
    case 'scheduled':
      return "This run ran into a problem on our side. We'll try again automatically."
    case 'exhausted':
      return `We couldn't complete this run. If you'd like to hear from us, write to ${supportEmail}.`
    default:
      return "This run didn't finish."
  }
}

const openPanels = ref<number[]>([0])
const highlightedPick = ref<number | null>(null)
const ready = ref(false)
const route = useRoute()
const router = useRouter()
const goTo = useGoTo()
const snackbar = ref<{ message: string; color: 'success' | 'error' | 'info' } | null>(null)
const snackbarIcon = computed(() => ({
  success: 'mdi-check-circle-outline',
  error: 'mdi-alert-circle-outline',
  info: 'mdi-information-outline',
})[snackbar.value?.color ?? 'info'])

// --- Search filter: /runs?q=<text> ---
const listFilter = useListFilter('recommendations')
// Only runs holding a match, each showing only its matching picks.
const visibleRuns = computed(() => {
  if (!listFilter.ids) return runs.value
  return runs.value
    .map(run => ({ ...run, picks: run.picks.filter(p => listFilter.matches(p.id)) }))
    .filter(run => run.picks.length)
})
// Panels are addressed by position: expand every match, and go back to the default on clear.
watch(
  () => listFilter.ids ? visibleRuns.value.map(r => r.id).join() : null,
  (matched) => {
    openPanels.value = matched === null ? [0] : visibleRuns.value.map((_, i) => i)
  },
)
// New picks (polling, Run now) may match too.
watch(
  () => runs.value.reduce((n, run) => n + run.picks.length, 0),
  () => { if (ready.value) void listFilter.refresh() },
)

onMounted(async () => {
  await fetchRuns()
  ready.value = true
})

// Deep link from search or the A-Z page: /runs?run=<id>[&pick=<id>]. Runs only after the
// first load, and again whenever the query changes while already on this page.
watch(
  () => [ready.value, route.query.run, route.query.pick] as const,
  ([isReady, runParam, pickParam]) => {
    if (!isReady || runParam === undefined) return
    void applyDeepLink(String(runParam), pickParam === undefined ? null : String(pickParam))
  },
  { immediate: true },
)

// Anchor link: /runs#run-<id>. Runs on first load, on in-page hash changes and on
// back/forward. The ?run= deep link wins when both are present (it clears the hash).
watch(
  () => [ready.value, route.hash, route.query.run] as const,
  ([isReady, hash, runParam]) => {
    if (!isReady || runParam !== undefined) return
    const match = /^#run-(.+)$/.exec(hash)
    if (match) void applyDeepLink(match[1]!, null, hash)
  },
  { immediate: true },
)

// The link button: keep the real href (visible, copyable, middle-clickable), but handle a
// plain click here so the hash updates, a repeat click still scrolls, and the URL is copied.
// Set by the link button so the hash change it causes scrolls without toggling the panel.
let keepPanelsForHash: string | null = null

async function copyRunLink(event: MouseEvent, runId: number): Promise<void> {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return
  event.preventDefault()
  const hash = `#run-${runId}`
  // Opening the panel is for arriving at a link, not for copying one: leave it as it was.
  keepPanelsForHash = hash
  try {
    const url = new URL(router.resolve({ query: route.query, hash }).href, window.location.origin)
    await navigator.clipboard.writeText(url.toString())
    snackbar.value = { message: 'Link copied', color: 'success' }
  } catch {
    // Clipboard unavailable (insecure context or denied): the URL still updates.
  }
  if (route.hash === hash) await applyDeepLink(String(runId), null, hash)
  else await router.push({ query: route.query, hash })
  // Normally consumed by applyDeepLink; this covers a navigation that never reached it.
  setTimeout(() => { keepPanelsForHash = null }, 1000)
}

async function applyDeepLink(runParam: string, pickParam: string | null, hash: string = ''): Promise<void> {
  const runId = /^\d+$/.test(runParam) ? Number(runParam) : NaN
  const pickId = pickParam !== null && /^\d+$/.test(pickParam) ? Number(pickParam) : null
  // Keep the search filter unless it would hide the target.
  await listFilter.settle()
  const exists = runs.value.some(r => r.id === runId)
  const shown = visibleRuns.value.some(r => r.id === runId) && (pickId === null || listFilter.matches(pickId))
  const q = !exists || shown ? listFilter.query : ''
  // Clear the jump first so a refresh or back-navigation does not repeat it.
  await router.replace({ query: q ? { q } : {}, hash })
  // Let a cleared filter reset the panels before choosing one.
  await nextTick()
  const index = visibleRuns.value.findIndex(r => r.id === runId)
  if (index === -1) {
    snackbar.value = { message: 'That run is no longer in your list.', color: 'info' }
    return
  }
  const reduced = prefersReducedMotion()
  const keepPanels = hash !== '' && hash === keepPanelsForHash
  keepPanelsForHash = null
  if (!keepPanels) {
    openPanels.value = [index]
    await nextTick()
    // The panel takes ~250ms to expand; scrolling earlier lands short of the target.
    if (!reduced) await new Promise(resolve => setTimeout(resolve, 260))
  }
  // Leaving the no-matches state, the panels arrive only after the fade.
  if (!document.getElementById(`run-${runId}`)) await new Promise(resolve => setTimeout(resolve, 350))
  await goTo(`#run-${runId}`, { offset: -80, duration: reduced ? 0 : 250, easing: 'easeOutCubic' })

  if (pickId !== null && visibleRuns.value[index]?.picks.some(p => p.id === pickId)) {
    highlightedPick.value = pickId
    setTimeout(() => {
      if (highlightedPick.value === pickId) highlightedPick.value = null
    }, 2500)
  }
}

// Announce only the two transitions a customer can act on, and only when they happen
// while the page is open (the watch is not immediate).
watch(noticeKind, (kind, previous) => {
  if (kind === 'exhausted' && previous !== 'exhausted') {
    snackbar.value = {
      message: "We couldn't create this month's picks. Details are above the list.",
      color: 'info',
    }
  }
})
watch(
  () => [newest.value?.id, newest.value?.status] as const,
  ([id, status], [prevId, prevStatus]) => {
    if (id !== undefined && id === prevId && status === 'done' && prevStatus !== 'done') {
      snackbar.value = { message: 'Your picks are ready.', color: 'success' }
    }
  },
)

function formatDate(dateString: string): string {
  return new Date(dateString).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  })
}

async function trigger(): Promise<void> {
  if (triggering.value) return
  if (isStaff.value ? !staffAvailable.value : !firstRunAvailable.value) return
  try {
    await triggerRun()
    snackbar.value = { message: 'Run triggered', color: 'success' }
    await Promise.all([fetchRuns(), refreshSubscription()])
  } catch (err: unknown) {
    const e = err as { status?: number; data?: { code?: string; next_eligible_at?: string | null } }
    if (e?.status === 403 && e.data?.code === 'manual_runs_staff_only') {
      snackbar.value = { message: 'Your picks are delivered automatically each month.', color: 'info' }
      await refreshSubscription()
    } else if (e?.status === 429 && e.data?.code === 'quota_exceeded') {
      const date = e.data.next_eligible_at ? formatNextRunDate(e.data.next_eligible_at) : null
      snackbar.value = {
        message: date ? `Your next run is available on ${date}.` : "You've already used this period's run.",
        color: 'info',
      }
      await refreshSubscription()
    } else if (e?.status === 429 && e.data?.code === 'run_in_progress') {
      snackbar.value = { message: 'A run is already in progress.', color: 'info' }
      await Promise.all([fetchRuns(true), refreshSubscription()])
    } else if (isSubscriptionRequired(err)) {
      snackbar.value = {
        message: "Your account is read-only right now, so a run can't be started.",
        color: 'info',
      }
    } else {
      snackbar.value = { message: 'Failed to start run.', color: 'error' }
    }
  }
}

async function handleResend(runId: number): Promise<void> {
  if (isLapsed.value) return
  try {
    await resendEmail(runId)
    snackbar.value = { message: 'Email resend queued', color: 'success' }
  } catch (err: unknown) {
    snackbar.value = isSubscriptionRequired(err)
      ? { message: "Your account is read-only right now, so the email can't be resent.", color: 'info' }
      : { message: 'Failed to resend email', color: 'error' }
  }
}

async function handleRate(pick: Recommendation, action: RatingAction): Promise<void> {
  snackbar.value = await ratePick(pick, action)
}
</script>

<style scoped>
/* Content-sized rather than Vuetify's 344-672px band; outline carries the status colour. */
.runs-snackbar :deep(.v-snackbar__wrapper) {
  min-width: 0;
  width: fit-content;
  max-width: min(420px, calc(100vw - 32px));
  border: 1px solid var(--snack-accent, rgb(var(--v-theme-info)));
}
.runs-snackbar :deep(.v-snackbar__content) {
  padding: 12px 16px;
}
.runs-snackbar--success { --snack-accent: rgb(var(--v-theme-success)); }
.runs-snackbar--error { --snack-accent: rgb(var(--v-theme-error)); }
.runs-snackbar--info { --snack-accent: rgb(var(--v-theme-info)); }
.run-panel {
  position: relative;
}
/* Sits over the title's right edge, left of the expand chevron. */
.run-link {
  position: absolute;
  top: 0;
  right: 56px;
  z-index: 1;
  display: flex;
  align-items: center;
  height: 48px;
}
.run-panel.v-expansion-panel--active > .run-link {
  height: 64px;
}
</style>
