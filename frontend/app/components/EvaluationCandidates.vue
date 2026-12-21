<template>
  <div v-if="manualMode">
    <v-form @submit.prevent="submitManual">
      <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-4">
        Enter the fragrance yourself
      </h2>
      <v-text-field
        v-model="manualName"
        label="Name"
        variant="outlined"
        rounded="lg"
        maxlength="100"
        autocomplete="off"
        :rules="requiredRules"
        class="mb-2"
      />
      <v-text-field
        v-model="manualHouse"
        label="House"
        variant="outlined"
        rounded="lg"
        maxlength="100"
        autocomplete="off"
        :rules="requiredRules"
      />
      <p class="text-caption text-medium-emphasis mb-4">
        We could not verify this one against a source, so the evaluation will rely on the name alone.
      </p>
      <div class="d-flex flex-wrap ga-3">
        <v-btn type="submit" color="primary" variant="flat" rounded="lg" :loading="busy">Evaluate</v-btn>
        <v-btn variant="text" rounded="lg" @click="manualMode = false">Back</v-btn>
      </div>
    </v-form>
  </div>

  <div v-else-if="candidates.length === 0" class="py-12 text-center">
    <v-icon icon="mdi-magnify-close" size="48" class="mb-4 text-medium-emphasis" />
    <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-2">
      We could not find “{{ query }}”
    </h2>
    <p class="text-body-2 text-medium-emphasis mb-6 mx-auto" style="max-width: 480px">
      Try the full name with the house, or check the spelling. If you know exactly what it is, you can enter it yourself.
    </p>
    <div class="d-flex flex-wrap justify-center ga-3">
      <v-btn color="primary" variant="flat" rounded="lg" @click="emit('refine')">Refine search</v-btn>
      <v-btn variant="text" rounded="lg" @click="manualMode = true">Enter it myself</v-btn>
    </div>
  </div>

  <div v-else>
    <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-1">Which one did you mean?</h2>
    <p class="text-body-2 text-medium-emphasis mb-4">
      Pick the exact fragrance so the evaluation is about the right bottle.
    </p>
    <ul aria-label="Matching fragrances" class="d-flex flex-column ga-3 pa-0" style="list-style: none">
      <li v-for="(candidate, index) in candidates" :key="index">
        <v-card variant="outlined" rounded="lg" hover>
          <div class="d-flex flex-column flex-md-row align-md-center ga-3 pa-4">
            <div class="flex-grow-1">
              <div class="text-h6 font-weight-medium" style="line-height: 1.3">{{ candidate.name }}</div>
              <div class="text-body-2 text-medium-emphasis">{{ candidate.house }}</div>
              <p
                v-if="candidate.snippet"
                class="text-body-2 mt-2 mb-1"
                style="line-height: 1.6; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden"
              >
                {{ candidate.snippet }}
              </p>
              <template v-if="safeHttpUrl(candidate.source_url)">
                <a
                  :href="safeHttpUrl(candidate.source_url) ?? undefined"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="text-body-2"
                  :aria-label="`View source for ${candidate.name} by ${candidate.house} (opens in new tab)`"
                >
                  View source
                </a>
              </template>
            </div>
            <v-btn
              color="primary"
              variant="flat"
              rounded="lg"
              :block="$vuetify.display.xs"
              :loading="busy && pendingIndex === index"
              :disabled="busy"
              :aria-label="`Choose ${candidate.name} by ${candidate.house}`"
              @click="choose(index)"
            >
              This one
            </v-btn>
          </div>
        </v-card>
      </li>
    </ul>
    <div class="d-flex flex-wrap ga-3 mt-4">
      <v-btn variant="text" rounded="lg" @click="emit('refine')">None of these, refine my search</v-btn>
      <v-btn variant="text" rounded="lg" @click="manualMode = true">Enter it myself</v-btn>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { EvaluationCandidate } from '~/composables/useEvaluations'

defineProps<{
  readonly candidates: EvaluationCandidate[]
  readonly query: string
  readonly busy: boolean
}>()

const emit = defineEmits<{
  choose: [index: number]
  manual: [payload: { name: string; house: string }]
  refine: []
}>()

const manualMode = ref(false)
const manualName = ref('')
const manualHouse = ref('')
const pendingIndex = ref<number | null>(null)
const headingRef = ref<HTMLElement | null>(null)

const requiredRules = [(v: string) => !!v?.trim() || 'Required']

function choose(index: number): void {
  pendingIndex.value = index
  emit('choose', index)
}

function submitManual(): void {
  const name = manualName.value.trim()
  const house = manualHouse.value.trim()
  if (!name || !house) return
  emit('manual', { name, house })
}

function focusHeading(): void {
  headingRef.value?.focus()
}

defineExpose({ focusHeading })
</script>
