<template>
  <div class="pt-8">
    <div class="d-flex flex-column mb-8">
      <h1 class="text-h3 mb-1">Recommendations</h1>
      <p class="text-body-2 text-medium-emphasis mb-0">{{ subhead }}</p>
    </div>

    <FragranceSearch
      scope="recommendations"
      class="mb-8"
      :disabled="!hasLoaded"
      :list-filter="listFilter"
      @filter="listFilter.apply"
    />

    <div
      v-if="showJumpRow"
      class="d-flex flex-wrap ga-1 mb-8"
    >
      <VBtn
        v-for="group in groups"
        :key="group.id"
        variant="text"
        size="small"
        density="comfortable"
        min-width="36"
        :aria-label="`Jump to ${group.letter}`"
        @click="jumpTo(group.id)"
      >
        {{ group.letter }}
      </VBtn>
    </div>

    <VFadeTransition mode="out-in">
      <VSkeletonLoader
        v-if="!hasLoaded || listFilter.pending"
        key="loading"
        type="heading, list-item-three-line@3"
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
            @click="fetchRecommendations()"
          >
            Retry
          </VBtn>
        </template>
      </VAlert>

      <div
        v-else-if="!picks.length"
        key="empty"
        class="text-center pa-8"
      >
        <VIcon
          icon="mdi-sort-alphabetical-ascending"
          size="64"
          class="text-medium-emphasis mb-4"
        />
        <p class="text-body-1 text-medium-emphasis">No recommendations yet.</p>
        <p class="text-body-2 text-medium-emphasis mt-1">
          Picks from your monthly runs will be listed here, A to Z.
        </p>
        <VBtn
          color="primary"
          variant="flat"
          rounded="lg"
          to="/runs"
          class="mt-6"
        >
          See your runs
        </VBtn>
      </div>

      <div
        v-else-if="!groups.length"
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

      <div
        v-else
        key="populated"
      >
        <section
          v-for="group in groups"
          :key="group.id"
          :aria-labelledby="group.id"
          class="mb-8"
        >
          <h2
            :id="group.id"
            class="text-h5 text-medium-emphasis font-weight-regular mb-2"
          >
            {{ group.letter }}
          </h2>
          <div class="d-flex flex-column">
            <template
              v-for="(pick, index) in group.items"
              :key="pick.id"
            >
              <VDivider v-if="index > 0" class="my-2" />
              <PickCard
                :pick="pick"
                :rating-in-flight="ratingInFlight.get(pick.id) ?? null"
                :run-to="{ path: '/runs', query: { run: String(pick.run), pick: String(pick.id) } }"
                :run-date="pick.run_triggered_at"
                @rate="handleRate"
              />
            </template>
          </div>
        </section>
      </div>
    </VFadeTransition>

    <VSnackbar
      :model-value="!!snackbar"
      :color="snackbar?.color"
      :timeout="4000"
      variant="tonal"
      location="bottom"
      @update:model-value="(v) => { if (!v) snackbar = null }"
    >
      {{ snackbar?.message }}
    </VSnackbar>
  </div>
</template>

<script setup lang="ts">
import { useGoTo } from 'vuetify'
import { useRecommendations } from '~/composables/useRecommendations'
import type { RatingFeedback } from '~/composables/useRating'
import type { Recommendation } from '~/composables/useRuns'
import { groupByLetter, prefersReducedMotion } from '~/utils/browse'
import type { RatingAction } from '~/utils/rating'
import { useListFilter } from '~/composables/useListFilter'

const JUMP_ROW_MIN_PICKS = 20

const { picks, hasLoaded, error, ratingInFlight, fetchRecommendations, ratePick } = useRecommendations()
const goTo = useGoTo()
const snackbar = ref<RatingFeedback | null>(null)

// --- Search filter: /recommendations?q=<text> ---
const listFilter = useListFilter('recommendations')
const groups = computed(() => groupByLetter(picks.value.filter(p => listFilter.matches(p.id))))
const showJumpRow = computed(() => !error.value && picks.value.length >= JUMP_ROW_MIN_PICKS)

const subhead = computed(() => {
  if (!hasLoaded.value || error.value || !picks.value.length) return 'Every pick, listed A to Z'
  const n = picks.value.length
  return n === 1 ? '1 pick, listed A to Z' : `${n} picks, listed A to Z`
})

function jumpTo(id: string): void {
  void goTo(`#${id}`, {
    offset: -80,
    duration: prefersReducedMotion() ? 0 : 250,
    easing: 'easeOutCubic',
  })
}

async function handleRate(pick: Recommendation, action: RatingAction): Promise<void> {
  snackbar.value = await ratePick(pick, action)
}

onMounted(fetchRecommendations)
</script>
