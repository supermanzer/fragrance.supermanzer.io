<template>
  <div v-if="evaluation.already_in_collection" class="py-12 text-center">
    <v-icon icon="mdi-check-circle-outline" color="success" size="48" class="mb-4" />
    <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-2">
      {{ displayName }} is already in your collection
    </h2>
    <p class="text-body-1 mb-1">
      You have it marked as {{ ratingLabel(evaluation.already_in_collection) }}.
    </p>
    <p v-if="evaluation.previously_recommended" class="text-body-2 text-medium-emphasis mb-1">
      It was also recommended to you before.
    </p>
    <div class="d-flex flex-wrap justify-center ga-3 mt-6">
      <v-btn color="primary" variant="flat" rounded="lg" to="/fragrance">View collection</v-btn>
      <v-btn variant="text" rounded="lg" @click="emit('reset')">New evaluation</v-btn>
    </div>
  </div>

  <v-card v-else elevation="1" rounded="lg">
    <v-card-text class="pa-6">
      <h2
        v-if="verdict"
        ref="headingRef"
        tabindex="-1"
        class="text-h5 font-weight-regular d-flex align-center ga-2 mb-1"
      >
        <v-icon :icon="verdictIcon(verdict)" :color="verdictColor(verdict)" />
        {{ verdictLabel(verdict) }}
      </h2>
      <h2 v-else ref="headingRef" tabindex="-1" class="text-h5 font-weight-regular mb-1">
        {{ displayName }}
      </h2>

      <div class="mb-4">
        <div class="text-h6 font-weight-medium" style="line-height: 1.3">{{ displayName }}</div>
        <div class="text-body-2 text-medium-emphasis">{{ evaluation.house }}</div>
      </div>

      <p class="text-body-1 mb-6" style="line-height: 1.6">{{ evaluation.enjoy_reasoning }}</p>

      <div v-if="evaluation.summary" class="mb-6">
        <div class="text-caption text-medium-emphasis">In short</div>
        <p class="text-body-1 mb-0" style="line-height: 1.6">{{ evaluation.summary }}</p>
      </div>

      <v-divider class="mb-6" />

      <section class="mb-6">
        <h3 v-if="evaluation.duplicates.length" class="text-h6 font-weight-regular mb-2">Possible duplicates</h3>
        <p v-if="evaluation.is_duplicative" class="text-body-1 mb-2">
          This is close to something you already own.
        </p>
        <v-list v-if="evaluation.duplicates.length" lines="two" density="comfortable" class="pa-0">
          <v-list-item
            v-for="dup in evaluation.duplicates"
            :key="dup.fragrance_id"
            class="px-0"
          >
            <v-list-item-title class="d-flex flex-wrap align-center ga-2">
              <NuxtLink
                to="/fragrance?tab=own"
                :aria-label="`${dup.name} by ${dup.house}, ${overlapLabel(dup.overlap)}, open in your collection`"
              >
                {{ dup.name }}
              </NuxtLink>
              <span class="text-body-2 text-medium-emphasis">{{ dup.house }}</span>
              <v-chip size="small" variant="tonal" :color="overlapColor(dup.overlap)">
                {{ overlapLabel(dup.overlap) }}
              </v-chip>
            </v-list-item-title>
            <v-list-item-subtitle class="text-wrap">{{ dup.reason }}</v-list-item-subtitle>
          </v-list-item>
        </v-list>
        <p v-else class="text-body-2 text-medium-emphasis mb-0">
          Nothing in your Owned collection overlaps closely with this.
        </p>
      </section>

      <div v-if="evaluation.profile_missing" class="d-flex ga-2 mb-3 text-caption text-medium-emphasis">
        <v-icon icon="mdi-information-outline" size="small" />
        <span>
          You do not have a taste profile yet, so this read is based on your collection alone. It gets sharper after your first run.
        </span>
      </div>
      <div v-if="!evaluation.description_grounded" class="d-flex ga-2 mb-3 text-caption text-medium-emphasis">
        <v-icon icon="mdi-information-outline" size="small" />
        <span>
          We could not verify this fragrance against a source, so this evaluation relies on its name alone.
        </span>
      </div>
      <div v-if="sourceHref" class="text-caption mb-3">
        <a :href="sourceHref" target="_blank" rel="noopener noreferrer">
          Source: {{ urlHost(sourceHref) }}
        </a>
      </div>

      <div class="d-flex flex-wrap align-center ga-3 mt-6">
        <span v-if="added" class="text-body-2 text-medium-emphasis d-inline-flex align-center ga-1">
          <v-icon icon="mdi-check" size="small" />
          Added to your collection
        </span>
        <LapsedGate
          v-else
          :locked="isLapsed"
          label="Add to collection"
          reason="Adding fragrances needs an active subscription."
        >
          <v-btn
            color="primary"
            variant="flat"
            rounded="lg"
            :disabled="isLapsed"
            @click="emit('add')"
          >
            Add to collection
          </v-btn>
        </LapsedGate>
        <v-btn variant="text" rounded="lg" @click="emit('reset')">New evaluation</v-btn>
      </div>
    </v-card-text>
  </v-card>
</template>

<script setup lang="ts">
import type { Evaluation } from '~/composables/useEvaluations'

const props = defineProps<{
  readonly evaluation: Evaluation
  readonly added?: boolean
}>()

const emit = defineEmits<{
  add: []
  reset: []
}>()

const { isLapsed } = useSubscription()
const headingRef = ref<HTMLElement | null>(null)

const verdict = computed(() => props.evaluation.would_enjoy)
const displayName = computed(() => props.evaluation.collection_match?.name || props.evaluation.name || props.evaluation.query)
const sourceHref = computed(() => safeHttpUrl(props.evaluation.source_url))

function focusHeading(): void {
  headingRef.value?.focus()
}

defineExpose({ focusHeading })
</script>
