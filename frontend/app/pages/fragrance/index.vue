<template>
  <div>
    <!-- Page header -->
    <div class="d-flex align-center mb-8">
      <div>
        <h1 class="text-h3 font-weight-regular">My Collection</h1>
        <p class="text-caption text-medium-emphasis mt-1" style="letter-spacing: 0.08em; text-transform: uppercase;">
          Personal fragrance library
        </p>
      </div>
      <v-spacer />
      <LapsedGate
        :locked="isLapsed"
        label="Add fragrance"
        reason="Adding fragrances needs an active subscription."
      >
        <v-btn
          color="primary"
          variant="flat"
          prepend-icon="mdi-plus"
          rounded="lg"
          :disabled="isLapsed"
          @click="openCreate()"
        >
          Add fragrance
        </v-btn>
      </LapsedGate>
    </div>

    <FragranceSearch
      scope="collection"
      class="mb-8"
      :list-filter="listFilter"
      @filter="listFilter.apply"
    />

    <!-- Filtering tabs -->
    <v-tabs
      v-model="activeTab"
      color="primary"
      density="compact"
    >
      <v-tab
        v-for="tab in tabs"
        :key="tab.value"
        :value="tab.value"
      >
        {{ tab.title }}<template v-if="tabCounts"> ({{ tabCounts[tab.value] }})</template>
      </v-tab>
    </v-tabs>

    <!-- Refetch progress bar: space always reserved, bar itself gated -->
    <div style="height: 2px; margin-bottom: 24px;">
      <v-progress-linear
        v-if="hasLoaded && loading"
        indeterminate
        color="primary"
        height="2"
        rounded
      />
    </div>

    <AppAlert v-model="error" class="mb-6" />

    <v-fade-transition mode="out-in">
      <!-- First load: SSR paint through first fetch resolving, unknown shape -->
      <div
        v-if="!hasLoaded || listFilter.pending"
        key="loading-first"
        class="d-flex flex-column align-center justify-center text-center py-16"
      >
        <v-progress-circular
          indeterminate
          color="primary"
          size="48"
          width="3"
          class="mb-4"
        />
        <p class="text-body-1 text-medium-emphasis">
          Loading your collection…
        </p>
      </div>

      <!-- Populated state: card grid, dimmed during a tab-switch refetch -->
      <v-row
        v-else-if="visibleFragrances.length"
        key="populated"
        class="ga-4"
        :style="{ opacity: loading ? 0.45 : 1, pointerEvents: loading ? 'none' : 'auto', transition: 'opacity 150ms' }"
      >
        <v-col
          v-for="item in visibleFragrances"
          :key="item.id"
          cols="12"
          sm="6"
          lg="4"
        >
          <v-card
            :id="`fragrance-${item.id}`"
            elevation="1"
            rounded="lg"
            height="100%"
            :class="['d-flex flex-column', { 'fragrance-pulse': focusedId === item.id, 'fragrance-pulse--reduced': focusedId === item.id && pulseReduced }]"
          >
            <v-card-text class="pa-6 flex-grow-1">
              <div class="d-flex align-start justify-space-between mb-1">
                <p class="text-h6 font-weight-medium" style="line-height: 1.3;">
                  {{ item.name }}
                </p>
                <v-chip
                  :color="statusColor(item.status)"
                  variant="tonal"
                  size="small"
                  class="ml-3 mt-1 flex-shrink-0"
                >
                  {{ item.status }}
                </v-chip>
              </div>
              <p class="text-body-2 text-medium-emphasis mb-3">{{ item.house }}</p>
              <p v-if="item.notes" class="text-body-2 mt-2" style="line-height: 1.6;">
                {{ item.notes }}
              </p>
            </v-card-text>

            <v-card-actions class="px-4 pb-4 pt-0">
              <v-spacer />
              <v-tooltip
                text="Editing needs an active subscription."
                location="top"
                open-on-hover
                :disabled="!isLapsed"
              >
                <template #activator="{ props: tipProps }">
                  <span v-bind="tipProps" class="d-inline-block">
                    <v-btn
                      icon="mdi-pencil-outline"
                      size="small"
                      variant="text"
                      color="secondary"
                      :aria-label="`Edit ${item.name}`"
                      :disabled="isLapsed"
                      @click="openEdit(item)"
                    />
                  </span>
                </template>
              </v-tooltip>
              <v-tooltip
                text="Deleting needs an active subscription."
                location="top"
                open-on-hover
                :disabled="!isLapsed"
              >
                <template #activator="{ props: tipProps }">
                  <span v-bind="tipProps" class="d-inline-block">
                    <v-btn
                      icon="mdi-delete-outline"
                      size="small"
                      variant="text"
                      color="error"
                      :aria-label="`Delete ${item.name}`"
                      :disabled="isLapsed"
                      @click="confirmDelete(item)"
                    />
                  </span>
                </template>
              </v-tooltip>
            </v-card-actions>
          </v-card>
        </v-col>
      </v-row>

      <!-- Search filter matched nothing under this tab -->
      <div
        v-else-if="!loading && !error && listFilter.ids"
        key="no-matches"
        class="d-flex flex-column align-center justify-center text-center py-16"
      >
        <v-icon
          icon="mdi-text-search-variant"
          size="64"
          class="text-medium-emphasis mb-4"
        />
        <p class="text-body-1 text-medium-emphasis mb-6">
          No matches for “{{ listFilter.query }}”{{ activeTab ? ' under this tab' : '' }}.
        </p>
        <v-btn
          variant="text"
          rounded="lg"
          @click="listFilter.apply('')"
        >
          Clear filter
        </v-btn>
      </div>

      <!-- Empty state: unfiltered vs. filtered copy/CTAs -->
      <div
        v-else-if="!loading && !error"
        key="empty"
        class="d-flex flex-column align-center justify-center text-center py-16"
      >
        <template v-if="!activeTab && isLapsed">
          <v-icon
            icon="mdi-spray"
            size="64"
            class="text-medium-emphasis mb-4"
          />
          <p class="text-body-1 text-medium-emphasis mb-1">
            Your collection is empty.
          </p>
          <p class="text-body-2 text-medium-emphasis mb-6">
            Adding fragrances needs an active subscription.
          </p>
          <v-btn
            color="primary"
            variant="flat"
            rounded="lg"
            to="/billing"
          >
            View plans
          </v-btn>
        </template>
        <template v-else-if="!activeTab">
          <v-icon
            icon="mdi-spray"
            size="64"
            class="text-medium-emphasis mb-4"
          />
          <p class="text-body-1 text-medium-emphasis mb-6">
            Your collection is empty.
          </p>
          <div class="d-flex ga-3">
            <v-btn
              color="primary"
              variant="flat"
              prepend-icon="mdi-plus"
              rounded="lg"
              @click="openCreate()"
            >
              Add fragrance
            </v-btn>
            <v-btn
              variant="outlined"
              prepend-icon="mdi-upload"
              rounded="lg"
              @click="importDialog = true"
            >
              Import from CSV
            </v-btn>
          </div>
        </template>
        <template v-else>
          <v-icon
            icon="mdi-filter-off-outline"
            size="64"
            class="text-medium-emphasis mb-4"
          />
          <p class="text-body-1 text-medium-emphasis mb-6">
            {{ filteredEmptyMessage }}
          </p>
          <div class="d-flex ga-3">
            <v-btn
              v-if="!isLapsed"
              color="primary"
              variant="flat"
              prepend-icon="mdi-plus"
              rounded="lg"
              @click="openCreate(activeTabStatus)"
            >
              Add fragrance
            </v-btn>
            <v-btn
              variant="text"
              rounded="lg"
              @click="activeTab = ''"
            >
              View all fragrances
            </v-btn>
          </div>
        </template>
      </div>
    </v-fade-transition>

    <!-- Import dialog -->
    <v-dialog v-model="importDialog" max-width="440">
      <v-card rounded="xl">
        <v-card-title class="pt-6 px-6 pb-1 text-h5 font-weight-regular">
          Import from CSV
        </v-card-title>
        <v-card-subtitle class="px-6 pb-4">
          Required columns: <code>fragrance, status, house, notes</code><br>
          Status values: <code>own</code>, <code>like</code>, <code>dislike</code>
        </v-card-subtitle>
        <v-card-text class="px-6 pb-2">
          <v-file-input
            v-model="importFile"
            label="CSV file"
            accept=".csv"
            variant="outlined"
            rounded="lg"
            show-size
            prepend-icon=""
            prepend-inner-icon="mdi-file-delimited-outline"
            hide-details="auto"
            @update:model-value="importReset()"
          />
          <AppAlert v-model="importError" class="mt-4" />
          <AppAlert v-model="importReadOnly" type="info" class="mt-4" />
        </v-card-text>
        <v-card-actions class="px-6 pb-6 pt-4">
          <v-spacer />
          <v-btn variant="text" @click="closeImportDialog">Cancel</v-btn>
          <v-btn
            color="primary"
            variant="flat"
            rounded="lg"
            :loading="importLoading"
            :disabled="!importFile"
            @click="runImport"
          >
            Upload
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Shared feedback snackbar: import results and saved-but-filtered-out notices -->
    <v-snackbar v-model="snackbar" :timeout="4000" location="bottom">
      {{ snackbarText }}
    </v-snackbar>

    <v-snackbar
      :model-value="!!notFoundNotice"
      color="info"
      :timeout="4000"
      location="bottom"
      @update:model-value="(v: boolean) => { if (!v) notFoundNotice = null }"
    >
      {{ notFoundNotice }}
    </v-snackbar>

    <!-- Add / Edit dialog -->
    <v-dialog v-model="dialog" max-width="480">
      <v-card rounded="xl">
        <v-card-title class="pt-6 px-6 pb-2 text-h5 font-weight-regular">
          {{ editTarget ? 'Edit fragrance' : 'Add fragrance' }}
        </v-card-title>
        <v-card-text class="px-6 pb-2">
          <v-form ref="form" @submit.prevent="save">
            <v-text-field
              v-model="draft.name"
              label="Name"
              variant="outlined"
              rounded="lg"
              :rules="[required]"
              hide-details="auto"
              class="mb-4"
            />
            <v-text-field
              v-model="draft.house"
              label="House"
              variant="outlined"
              rounded="lg"
              :rules="[required]"
              hide-details="auto"
              class="mb-4"
            />
            <v-select
              v-model="draft.status"
              label="Status"
              variant="outlined"
              rounded="lg"
              :items="statusOptions"
              :rules="[required]"
              hide-details="auto"
              class="mb-4"
            />
            <v-textarea
              v-model="draft.notes"
              label="Notes"
              variant="outlined"
              rounded="lg"
              rows="3"
              hide-details="auto"
            />
          </v-form>
          <AppAlert v-model="readOnlyNotice" type="info" class="mt-4" />
        </v-card-text>
        <v-card-actions class="px-6 pb-6 pt-4">
          <v-spacer />
          <v-btn variant="text" @click="dialog = false">Cancel</v-btn>
          <v-btn
            color="primary"
            variant="flat"
            rounded="lg"
            :loading="saving"
            @click="save"
          >
            Save
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- Delete confirmation dialog -->
    <v-dialog v-model="deleteDialog" max-width="380">
      <v-card rounded="xl">
        <v-card-text class="pa-6">
          <p class="text-h6 font-weight-regular mb-2">Remove from collection?</p>
          <p class="text-body-1 mb-1">
            <strong>{{ deleteTarget?.name }}</strong>
          </p>
          <p class="text-body-2 text-medium-emphasis">
            {{ deleteTarget?.house }}
          </p>
          <p class="text-body-2 text-medium-emphasis mt-3">
            This will permanently remove the fragrance from your collection.
          </p>
          <AppAlert v-model="deleteReadOnlyNotice" type="info" class="mt-4" />
        </v-card-text>
        <v-card-actions class="px-6 pb-6 pt-0">
          <v-spacer />
          <v-btn variant="text" @click="deleteDialog = false">Cancel</v-btn>
          <v-btn
            color="error"
            variant="flat"
            rounded="lg"
            :loading="deleting"
            @click="doDelete"
          >
            Remove
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { useFragrance, type Fragrance, type FragranceInput } from '~/composables/useFragrance'
import { useImport } from '~/composables/useImport'
import { isSubscriptionRequired } from '~/composables/useApi'
import { useGoTo } from 'vuetify'
import { statusColor } from '~/utils/rating'
import { prefersReducedMotion } from '~/utils/browse'
import { useListFilter } from '~/composables/useListFilter'
import type { CollectionHit } from '~/composables/useSearch'

const { fragrances, loading, hasLoaded, error, fetchFragrances, createFragrance, updateFragrance, deleteFragrance, invalidatePending } = useFragrance()
const { isLapsed } = useSubscription()
const { loading: importLoading, error: importError, readOnly: importReadOnly, result: importResult, importCollection, reset: importReset } = useImport()

// --- Import ---
const importDialog = ref(false)
const importFile = ref<File | null>(null)
const snackbar = ref(false)
const snackbarText = ref('')

function closeImportDialog(): void {
  importDialog.value = false
  importFile.value = null
  importReset()
}

async function runImport(): Promise<void> {
  const file = importFile.value
  if (!file || isLapsed.value) return
  await importCollection(file)
  if (importResult.value) {
    const { created, updated, skipped } = importResult.value
    snackbarText.value = [
      created && `${created} added`,
      updated && `${updated} updated`,
      skipped && `${skipped} skipped`,
    ].filter(Boolean).join(', ')
    snackbar.value = true
    closeImportDialog()
    await fetchFragrances(activeTabStatus.value)
    await listFilter.refresh()
  }
}

const statusOptions = [
  { title: 'Own', value: 'own' },
  { title: 'Like', value: 'like' },
  { title: 'Dislike', value: 'dislike' },
]

const activeTab = ref('')
const tabs = [
  { title: 'All', value: '' },
  { title: 'Own', value: 'own' },
  { title: 'Like', value: 'like' },
  { title: 'Dislike', value: 'dislike' },
]

// --- Search filter: /fragrance?q=<text> ---
const listFilter = useListFilter('collection')
const visibleFragrances = computed(() => fragrances.value.filter((f) => listFilter.matches(f.id)))
// Counted from the search hits, which cover every status; only shown while filtering.
const tabCounts = computed<Record<string, number> | null>(() => {
  if (!listFilter.ids) return null
  const hits = listFilter.hits as CollectionHit[]
  return Object.fromEntries(tabs.map(({ value }) => [
    value,
    value ? hits.filter((hit) => hit.status === value).length : hits.length,
  ]))
})

const activeTabStatus = computed<FragranceInput['status'] | undefined>(() => {
  return activeTab.value === 'own' || activeTab.value === 'like' || activeTab.value === 'dislike'
    ? activeTab.value
    : undefined
})

const filteredEmptyMessage = computed(() => {
  switch (activeTabStatus.value) {
    case 'own':
      return 'Nothing marked as owned yet.'
    case 'like':
      return 'Nothing marked as liked yet.'
    case 'dislike':
      return 'Nothing marked as disliked yet.'
    default:
      return ''
  }
})

watch(activeTab, () => fetchFragrances(activeTabStatus.value))
onMounted(() => fetchFragrances())

// --- Deep link: /fragrance?focus=<id> (from search) ---
const route = useRoute()
const router = useRouter()
const goTo = useGoTo()
const focusedId = ref<number | null>(null)
const pulseReduced = ref(false)
const PULSE_MS = 3000
let pulseTimer: ReturnType<typeof setTimeout> | null = null
// Token so an overlapping applyFocus call cannot have its pulse ended by an older call's timer.
let focusSeq = 0
const notFoundNotice = ref<string | null>(null)

watch(
  () => [hasLoaded.value, route.query.focus] as const,
  ([loaded, focusParam]) => {
    if (!loaded || focusParam === undefined) return
    void applyFocus(String(focusParam))
  },
  { immediate: true },
)

async function applyFocus(focusParam: string): Promise<void> {
  const id = /^\d+$/.test(focusParam) ? Number(focusParam) : NaN
  // Keep the search filter unless it would hide the target.
  await listFilter.settle()
  const q = listFilter.matches(id) ? listFilter.query : ''
  // Clear the jump first so a refresh or back-navigation does not repeat it.
  await router.replace({ query: q ? { q } : {} })
  // The target may be hidden by a status tab, so show everything before looking for it.
  if (activeTab.value !== '') {
    activeTab.value = ''
    // Let the activeTab watcher fire its own fetch first, so the awaited fetch below is the latest.
    await nextTick()
  }
  await fetchFragrances()
  await nextTick()
  if (!fragrances.value.some((f) => f.id === id)) {
    notFoundNotice.value = 'That fragrance is no longer in your collection.'
    return
  }
  const reduced = prefersReducedMotion()
  const mySeq = ++focusSeq
  // Drop the class and force a style flush so picking another hit (or the same one) restarts the animation.
  if (pulseTimer !== null) clearTimeout(pulseTimer)
  focusedId.value = null
  await nextTick()
  document.getElementById(`fragrance-${id}`)?.getBoundingClientRect()
  pulseReduced.value = reduced
  focusedId.value = id
  // Leaving an empty state, the grid arrives only after the fade.
  if (!document.getElementById(`fragrance-${id}`)) await new Promise((resolve) => setTimeout(resolve, 350))
  // Arm the timer before scrolling so it runs from class-add time and a later call can cancel it.
  pulseTimer = setTimeout(() => {
    if (focusSeq === mySeq) focusedId.value = null
    pulseTimer = null
  }, PULSE_MS)
  await goTo(`#fragrance-${id}`, { offset: -80, duration: reduced ? 0 : 250, easing: 'easeOutCubic' })
}
onBeforeUnmount(() => {
  if (pulseTimer !== null) clearTimeout(pulseTimer)
})

// --- Add / Edit ---
const dialog = ref(false)
const saving = ref(false)
const editTarget = ref<Fragrance | null>(null)
const form = ref()
const draft = reactive<FragranceInput>({ name: '', house: '', status: 'own', notes: '' })

const required = (v: string) => !!v || 'Required'

const readOnlyNotice = ref<string | null>(null)
const deleteReadOnlyNotice = ref<string | null>(null)

function openCreate(status?: 'own' | 'like' | 'dislike'): void {
  if (isLapsed.value) return
  readOnlyNotice.value = null
  editTarget.value = null
  Object.assign(draft, { name: '', house: '', status: status ?? 'own', notes: '' })
  dialog.value = true
}

function openEdit(item: Fragrance): void {
  if (isLapsed.value) return
  readOnlyNotice.value = null
  editTarget.value = item
  Object.assign(draft, { name: item.name, house: item.house, status: item.status, notes: item.notes })
  dialog.value = true
}

function matchesActiveFilter(item: Fragrance): boolean {
  return !activeTabStatus.value || item.status === activeTabStatus.value
}

async function save(): Promise<void> {
  const { valid } = await form.value.validate()
  if (!valid) return
  saving.value = true
  try {
    let strandedFetch = false
    let savedId: number
    if (editTarget.value) {
      const updated = await updateFragrance(editTarget.value.id, { ...draft })
      savedId = updated.id
      strandedFetch = loading.value
      invalidatePending()
      const idx = fragrances.value.findIndex((f) => f.id === updated.id)
      if (matchesActiveFilter(updated)) {
        if (idx !== -1) fragrances.value[idx] = updated
        else fragrances.value.unshift(updated)
      } else {
        if (idx !== -1) fragrances.value.splice(idx, 1)
        snackbarText.value = 'Saved — not shown under this filter'
        snackbar.value = true
      }
    } else {
      const created = await createFragrance({ ...draft })
      savedId = created.id
      strandedFetch = loading.value
      invalidatePending()
      if (matchesActiveFilter(created)) {
        fragrances.value.unshift(created)
      } else {
        snackbarText.value = 'Saved — not shown under this filter'
        snackbar.value = true
      }
    }
    dialog.value = false
    // invalidatePending() strands any fetch that was in flight at the moment of
    // the optimistic mutation above — its finally-block cleanup (loading/hasLoaded)
    // never runs once superseded. If one was stranded, re-fetch the active tab so
    // the grid settles on genuinely correct data instead of freezing mid-dim.
    if (strandedFetch) await fetchFragrances(activeTabStatus.value)
    // A new or renamed row may enter or leave the search filter.
    await listFilter.refresh()
    if (!listFilter.matches(savedId)) {
      snackbarText.value = 'Saved — not shown under this filter'
      snackbar.value = true
    }
  } catch (err: unknown) {
    if (!isSubscriptionRequired(err)) throw err
    readOnlyNotice.value = READ_ONLY_WRITE_NOTICE
  } finally {
    saving.value = false
  }
}

// --- Delete ---
const deleteDialog = ref(false)
const deleting = ref(false)
const deleteTarget = ref<Fragrance | null>(null)

function confirmDelete(item: Fragrance): void {
  if (isLapsed.value) return
  deleteReadOnlyNotice.value = null
  deleteTarget.value = item
  deleteDialog.value = true
}

async function doDelete(): Promise<void> {
  if (!deleteTarget.value) return
  deleting.value = true
  try {
    await deleteFragrance(deleteTarget.value.id)
    const strandedFetch = loading.value
    invalidatePending()
    fragrances.value = fragrances.value.filter((f) => f.id !== deleteTarget.value!.id)
    deleteDialog.value = false
    // See save()'s comment: a fetch stranded by invalidatePending() never clears
    // loading/hasLoaded on its own, so re-fetch the active tab to resettle the grid.
    if (strandedFetch) await fetchFragrances(activeTabStatus.value)
    await listFilter.refresh()
  } catch (err: unknown) {
    if (!isSubscriptionRequired(err)) throw err
    deleteReadOnlyNotice.value = READ_ONLY_WRITE_NOTICE
  } finally {
    deleting.value = false
  }
}
</script>

<style scoped>
/* Search-hit highlight: three 1s pulses = 3s, matching PULSE_MS in the script. */
.fragrance-pulse {
  animation: fragrance-pulse 1s ease-in-out 3;
}

@keyframes fragrance-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(var(--v-theme-primary), 0);
    outline: 2px solid rgba(var(--v-theme-primary), 0.35);
  }
  50% {
    box-shadow: 0 0 0 8px rgba(var(--v-theme-primary), 0.35);
    outline: 2px solid rgb(var(--v-theme-primary));
  }
}

/* Reduced motion: a static outline instead; the script removes the class after the same 3s. */
.fragrance-pulse--reduced {
  animation: none;
  outline: 3px solid rgb(var(--v-theme-primary));
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .fragrance-pulse {
    animation: none;
    outline: 3px solid rgb(var(--v-theme-primary));
    outline-offset: 2px;
  }
}
</style>
