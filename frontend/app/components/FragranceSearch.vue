<template>
  <div>
    <VAutocomplete
      v-model="selected"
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
      label="Search recommendations and collection"
      placeholder="Name or house"
      :disabled="disabled"
      :loading="state === 'loading'"
      :hide-no-data="state === 'idle' && !needsMoreChars"
      :maxlength="SEARCH_MAX_LENGTH"
      :menu-props="{ maxHeight: 360, offset: 4 }"
      :style="{ maxWidth: maxWidthCss }"
      @compositionstart="composing = true"
      @compositionend="onCompositionEnd"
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
          v-if="capped"
          role="presentation"
          class="text-caption text-medium-emphasis"
          title="Showing the first 25 in each list. Add more of the name to narrow it."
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
  </div>
</template>

<script setup lang="ts">
import {
  useSearch,
  SEARCH_MAX_LENGTH,
  SEARCH_MIN_LENGTH,
  SEARCH_RESULT_CAP,
  type CollectionHit,
  type RecommendationHit,
} from '~/composables/useSearch'
import { formatMonthYear } from '~/utils/browse'
import { statusColor } from '~/utils/rating'

type RecItem = RecommendationHit & { kind: 'rec'; key: string }
type ColItem = CollectionHit & { kind: 'col'; key: string }
type HeaderItem = { type: 'subheader'; kind: 'header'; key: string; name: string; house?: undefined }
type ListItem = RecItem | ColItem | HeaderItem
type HitItem = RecItem | ColItem

const props = withDefaults(defineProps<{
  readonly maxWidth?: string | number
  readonly disabled?: boolean
}>(), {
  maxWidth: 480,
  disabled: false,
})

const emit = defineEmits<{
  select: [item: HitItem]
}>()

const { recommendations, collection, state, setQuery, retry, reset } = useSearch()

// Vuetify can emit null when the clear button is used; reads below tolerate it.
const query = ref('')
const selected = ref<HitItem | null>(null)
const composing = ref(false)

const trimmedQuery = computed(() => (query.value ?? '').trim())
const maxWidthCss = computed(() =>
  typeof props.maxWidth === 'number' ? `${props.maxWidth}px` : props.maxWidth,
)

// A group with no hits contributes nothing, not even its header.
const items = computed<ListItem[]>(() => {
  const list: ListItem[] = []
  if (recommendations.value.length) {
    list.push({ type: 'subheader', kind: 'header', key: 'hdr-rec', name: 'Recommendations' })
    for (const hit of recommendations.value) list.push({ ...hit, kind: 'rec', key: `rec-${hit.id}` })
  }
  if (collection.value.length) {
    list.push({ type: 'subheader', kind: 'header', key: 'hdr-col', name: 'Collection' })
    for (const hit of collection.value) list.push({ ...hit, kind: 'col', key: `col-${hit.id}` })
  }
  return list
})

const capped = computed(
  () => recommendations.value.length >= SEARCH_RESULT_CAP || collection.value.length >= SEARCH_RESULT_CAP,
)

// One typed character is below the minimum, so say so instead of showing nothing.
const needsMoreChars = computed(() => trimmedQuery.value.length > 0 && trimmedQuery.value.length < SEARCH_MIN_LENGTH)

const liveMessage = computed(() => {
  if (state.value === 'loading') return 'Searching'
  if (state.value === 'throttled') return 'Too many searches, slow down a moment'
  if (state.value === 'error') return "Search didn't go through"
  if (state.value !== 'ready') return ''
  const n = recommendations.value.length + collection.value.length
  if (n === 0) return 'No matches'
  return n === 1 ? '1 result' : `${n} results`
})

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
  await navigateTo(target)
  reset()
  selected.value = null
  query.value = ''
})
</script>
