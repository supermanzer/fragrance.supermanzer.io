<template>
  <div @keydown.enter="onEnter">
    <VAutocomplete
      v-model="selected"
      v-model:menu="menuOpen"
      v-model:search="query"
      :items="items"
      item-title="name"
      item-value="key"
      return-object
      no-filter
      hide-selected
      hide-details
      clearable
      clear-icon="mdi-close"
      autocomplete="off"
      variant="outlined"
      rounded="lg"
      density="comfortable"
      prepend-inner-icon="mdi-magnify"
      :label="label"
      placeholder="Name or house"
      :disabled="disabled"
      :loading="state === 'loading'"
      :hide-no-data="state === 'idle' && !needsMoreChars"
      :maxlength="SEARCH_MAX_LENGTH"
      :menu-props="{ maxHeight: 360, offset: 4 }"
      :style="{ maxWidth: maxWidthCss }"
      @compositionstart="composing = true"
      @compositionend="onCompositionEnd"
      @click:clear="emit('filter', '')"
    >
      <template #item="{ props: itemProps, item }">
        <VListItem
          v-bind="itemProps"
          :title="item.name"
          :subtitle="item.house"
        >
          <template #append>
            <span
              v-if="item.kind === 'rec' && item.run_triggered_at"
              class="text-caption text-medium-emphasis"
            >
              {{ formatMonthYear(item.run_triggered_at) }}
            </span>
            <VChip
              v-else-if="item.kind === 'col'"
              size="x-small"
              variant="tonal"
              :color="statusColor(item.status)"
            >
              {{ item.status }}
            </VChip>
          </template>
        </VListItem>
      </template>

      <template #no-data>
        <div
          v-if="state === 'loading'"
          aria-hidden="true"
        >
          <VSkeletonLoader
            v-for="n in 3"
            :key="n"
            type="list-item-two-line"
          />
        </div>
        <VListItem
          v-else-if="state === 'throttled'"
          role="alert"
          prepend-icon="mdi-timer-sand"
          title="Slow down a moment."
          subtitle="Too many searches in a minute. Keep typing in a few seconds."
        />
        <VListItem
          v-else-if="state === 'idle'"
          prepend-icon="mdi-keyboard-outline"
          :title="`Type at least ${SEARCH_MIN_LENGTH} characters.`"
        />
        <VListItem
          v-else-if="state === 'error'"
          role="alert"
          prepend-icon="mdi-alert-circle-outline"
          title="Search didn't go through."
        >
          <template #append>
            <VBtn
              variant="text"
              size="small"
              color="primary"
              @click="retry"
            >
              Try again
            </VBtn>
          </template>
        </VListItem>
        <VListItem
          v-else
          prepend-icon="mdi-text-search-variant"
          :title="`No matches for “${trimmedQuery}”.`"
          subtitle="Try part of a name or a house. Accents and punctuation don't matter."
        />
      </template>

      <template #append-item>
        <VListItem
          v-if="truncated"
          role="presentation"
          class="text-caption text-medium-emphasis"
          :title="`Showing the first ${limit} matches. Add more of the name to narrow it.`"
        />
      </template>
    </VAutocomplete>

    <div
      class="d-sr-only"
      role="status"
      aria-live="polite"
    >
      {{ liveMessage }}
    </div>

    <div
      v-if="listFilter?.query"
      class="mt-3"
    >
      <div class="d-flex flex-wrap align-center ga-2">
        <VChip
          color="primary"
          variant="tonal"
          prepend-icon="mdi-filter-outline"
          style="max-width: 100%"
        >
          <span class="text-truncate">{{ filterLabel }}</span>
        </VChip>
        <VBtn
          variant="text"
          size="small"
          color="primary"
          @click="emit('filter', '')"
        >
          Clear
        </VBtn>
      </div>
      <p
        v-if="listFilter.truncated"
        class="text-caption text-medium-emphasis mt-1 mb-0"
      >
        Showing the first {{ listFilter.hits.length }} matches. Add more of the name to narrow it.
      </p>
      <p
        v-if="listFilter.error"
        class="text-body-2 text-error mt-1 mb-0"
      >
        {{ listFilter.error === 'throttled' ? 'Too many searches in a minute.' : "The filter didn't go through." }}
        Showing everything.
        <VBtn
          variant="text"
          size="small"
          color="primary"
          @click="listFilter.refresh()"
        >
          Try again
        </VBtn>
      </p>
    </div>
    <div
      class="d-sr-only"
      role="status"
      aria-live="polite"
    >
      {{ filterAnnouncement }}
    </div>
  </div>
</template>

<script setup lang="ts">
import {
  useSearch,
  SEARCH_MAX_LENGTH,
  SEARCH_MIN_LENGTH,
  type CollectionHit,
  type RecommendationHit,
  type SearchScope,
} from '~/composables/useSearch'
import type { ListFilter } from '~/composables/useListFilter'
import { formatMonthYear } from '~/utils/browse'
import { statusColor } from '~/utils/rating'

type RecItem = RecommendationHit & { kind: 'rec'; key: string }
type ColItem = CollectionHit & { kind: 'col'; key: string }
type ListItem = RecItem | ColItem
type HitItem = ListItem

const props = withDefaults(defineProps<{
  /** Which list this page's search covers; the page's data decides, not the user. */
  readonly scope: SearchScope
  readonly maxWidth?: string | number
  readonly disabled?: boolean
  /** The page's list filter. Without it, Enter does nothing extra. */
  readonly listFilter?: ListFilter
}>(), {
  maxWidth: 480,
  disabled: false,
  listFilter: undefined,
})

const emit = defineEmits<{
  select: [item: HitItem]
  /** Filter the page's list by this text; an empty string removes the filter. */
  filter: [query: string]
}>()

const { recommendations, collection, limit, truncated, state, setQuery, retry, reset } = useSearch(() => props.scope)

// Vuetify can emit null when the clear button is used; reads below tolerate it.
const query = ref('')
const selected = ref<HitItem | null>(null)
const composing = ref(false)
const menuOpen = ref(false)
const route = useRoute()

const trimmedQuery = computed(() => (query.value ?? '').trim())
const maxWidthCss = computed(() =>
  typeof props.maxWidth === 'number' ? `${props.maxWidth}px` : props.maxWidth,
)

// The page scopes the search, so only one list is ever shown and no group header is needed.
const items = computed<ListItem[]>(() =>
  props.scope === 'collection'
    ? collection.value.map((hit): ColItem => ({ ...hit, kind: 'col', key: `col-${hit.id}` }))
    : recommendations.value.map((hit): RecItem => ({ ...hit, kind: 'rec', key: `rec-${hit.id}` })),
)

const label = computed(() =>
  props.scope === 'collection' ? 'Search your collection' : 'Search recommendations',
)

// One typed character is below the minimum, so say so instead of showing nothing.
const needsMoreChars = computed(() => trimmedQuery.value.length > 0 && trimmedQuery.value.length < SEARCH_MIN_LENGTH)

const liveMessage = computed(() => {
  if (state.value === 'loading') return 'Searching'
  if (state.value === 'throttled') return 'Too many searches, slow down a moment'
  if (state.value === 'error') return "Search didn't go through"
  if (state.value !== 'ready') return ''
  const n = items.value.length
  if (n === 0) return 'No matches'
  return n === 1 ? '1 result' : `${n} results`
})

const filterLabel = computed(() => {
  const filter = props.listFilter
  if (!filter?.query) return ''
  const text = `Filtered by “${filter.query}”`
  if (filter.pending) return `${text} · searching…`
  if (filter.error) return text
  const n = filter.hits.length
  return `${text} · ${n} ${n === 1 ? 'match' : 'matches'}`
})

const filterAnnouncement = ref('')
watch(filterLabel, (label, previous) => {
  if (label) filterAnnouncement.value = props.listFilter?.error ? `${label}. The filter didn't go through.` : label
  else if (previous) filterAnnouncement.value = 'Filter cleared'
})

// Only Enter in the text input counts. A highlighted dropdown item holds focus in the
// teleported menu, so its Enter never reaches this element and selects as usual.
function onEnter(event: KeyboardEvent): void {
  if (!props.listFilter || !(event.target instanceof HTMLInputElement)) return
  if (event.isComposing || composing.value) return
  const text = trimmedQuery.value
  if (text && text.length < SEARCH_MIN_LENGTH) return
  if (!text && !props.listFilter.query) return
  // Drop the pending typeahead so a late response cannot reopen the menu over the list.
  reset()
  menuOpen.value = false
  emit('filter', text)
}

// Typing while an IME composition is in flight would search half-formed text.
watch(query, (value) => {
  if (composing.value) return
  setQuery(value ?? '')
})

function onCompositionEnd(): void {
  composing.value = false
  setQuery(query.value ?? '')
}

watch(selected, async (hit) => {
  if (!hit) return
  emit('select', hit)
  const target = hit.kind === 'rec'
    ? { path: '/runs', query: { run: String(hit.run), pick: String(hit.id) } }
    : { path: '/fragrance', query: { focus: String(hit.id) } }
  // A jump within this page keeps its filter; the page drops it if it would hide the target.
  const q = props.listFilter?.query
  if (q && route.path === target.path) Object.assign(target.query, { q })
  await navigateTo(target)
  reset()
  selected.value = null
  query.value = ''
})
</script>
