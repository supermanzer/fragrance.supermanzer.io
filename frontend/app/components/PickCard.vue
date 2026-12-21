<template>
  <div
    :id="`pick-${pick.id}`"
    class="pl-4 py-3 rounded-e-lg"
    :style="rootStyle"
  >
    <p class="text-h6 font-weight-medium mb-0">{{ pick.name }}</p>
    <p class="text-body-2 text-medium-emphasis mt-1">{{ pick.house }}</p>
    <div class="d-flex flex-wrap ga-2 mt-2">
      <VBtn
        size="small"
        variant="text"
        prepend-icon="mdi-text"
        :aria-expanded="rationaleOpen"
        :aria-label="`${rationaleOpen ? 'Hide rationale' : 'Read rationale'}: ${pick.name}`"
        :aria-controls="rationaleOpen ? rationaleId : undefined"
        @click="rationaleOpen = !rationaleOpen"
      >
        {{ rationaleOpen ? 'Hide rationale' : 'Read rationale' }}
      </VBtn>
      <VBtn
        v-if="sourceUrl"
        size="small"
        variant="text"
        prepend-icon="mdi-open-in-new"
        :href="sourceUrl"
        target="_blank"
        rel="noopener"
      >
        Source
      </VBtn>
      <VBtn
        v-if="runTo && runDate"
        size="small"
        variant="text"
        prepend-icon="mdi-calendar-outline"
        :to="runTo"
              >
        Run of {{ formatRunDateShort(runDate) }}
        <span class="d-sr-only"> ({{ formatRunDateLong(runDate) }})</span>
      </VBtn>
    </div>
    <VExpandTransition>
      <p
        v-if="rationaleOpen"
        :id="rationaleId"
        class="text-body-2 mt-3"
        style="max-width: 640px"
      >
        {{ pick.rationale }}
      </p>
    </VExpandTransition>

    <VFadeTransition mode="out-in">
      <VChip
        v-if="pick.rating"
        key="rated"
        size="small"
        variant="tonal"
        :color="statusColor(pick.rating)"
        :prepend-icon="ratingIcon(pick.rating)"
        class="mt-3"
      >
        Marked as {{ ratingLabel(pick.rating) }}
      </VChip>
      <div
        v-else
        key="unrated"
        class="d-flex ga-2 flex-wrap mt-3"
      >
        <VBtn
          v-for="option in ratingOptions"
          :key="option.action"
          size="small"
          variant="text"
          :prepend-icon="option.icon"
          :aria-label="`${option.label}: ${pick.name}`"
          :loading="ratingInFlight === option.action"
          :disabled="ratingInFlight !== null && ratingInFlight !== option.action"
          @click="emit('rate', pick, option.action)"
        >
          {{ option.label }}
        </VBtn>
      </div>
    </VFadeTransition>
  </div>
</template>

<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router'
import type { Recommendation } from '~/composables/useRuns'
import { ratingIcon, ratingLabel, statusColor, type RatingAction } from '~/utils/rating'
import { formatRunDateLong, formatRunDateShort } from '~/utils/browse'
import { safeHttpUrl } from '~/utils/safeUrl'

const props = withDefaults(defineProps<{
  readonly pick: Recommendation
  readonly ratingInFlight?: RatingAction | null
  readonly runTo?: RouteLocationRaw
  readonly runDate?: string
  readonly highlighted?: boolean
}>(), {
  ratingInFlight: null,
  runTo: undefined,
  runDate: undefined,
  highlighted: false,
})

const emit = defineEmits<{
  rate: [pick: Recommendation, action: RatingAction]
}>()

const rationaleOpen = ref(false)
const rationaleId = computed(() => `rationale-${props.pick.id}`)
const sourceUrl = computed(() => safeHttpUrl(props.pick.search_source_url))

const ratingOptions: ReadonlyArray<{ action: RatingAction; icon: string; label: string }> = [
  { action: 'own', icon: 'mdi-cash', label: 'Bought it' },
  { action: 'like', icon: 'mdi-thumb-up', label: 'Liked it' },
  { action: 'dislike', icon: 'mdi-thumb-down', label: "Didn't like it" },
]

// Read after mount so server and client render the same markup.
const reducedMotion = ref(false)
onMounted(() => { reducedMotion.value = prefersReducedMotion() })

// The left rule and the highlight wash are the two permitted inline styles.
const rootStyle = computed(() => ({
  borderLeft: '3px solid rgb(var(--v-theme-secondary))',
  background: props.highlighted ? 'rgba(var(--v-theme-secondary), 0.08)' : 'transparent',
  transition: reducedMotion.value ? 'none' : 'background-color 250ms ease-out',
}))
</script>
