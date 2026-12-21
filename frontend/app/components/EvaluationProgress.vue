<template>
  <div class="py-12 text-center">
    <div role="status" aria-live="polite">
      <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-1">
        {{ heading }}
      </h2>
      <p v-if="phase === 'evaluating'" class="text-body-2 text-medium-emphasis mb-3">{{ house }}</p>
      <p class="text-body-2 mb-1">{{ body }}</p>
      <p class="text-caption text-medium-emphasis mb-6">You can leave this page. We will keep your place.</p>
    </div>
    <v-progress-linear indeterminate color="primary" height="2" rounded class="mb-6" />
    <v-skeleton-loader
      :type="phase === 'evaluating' ? 'heading, paragraph, paragraph' : 'heading, paragraph'"
      class="mx-auto mb-6"
      max-width="480"
    />
    <v-btn v-if="phase === 'looking_up'" variant="text" rounded="lg" @click="emit('cancel')">
      Start over
    </v-btn>
  </div>
</template>

<script setup lang="ts">
const props = defineProps<{
  readonly phase: 'looking_up' | 'evaluating'
  readonly query?: string
  readonly name?: string
  readonly house?: string
}>()

const emit = defineEmits<{
  cancel: []
}>()

const headingRef = ref<HTMLElement | null>(null)

const heading = computed(() =>
  props.phase === 'looking_up' ? `Looking up “${props.query ?? ''}”` : `Evaluating ${props.name ?? ''}`
)
const body = computed(() =>
  props.phase === 'looking_up'
    ? 'Searching trusted fragrance sources. This usually takes under a minute.'
    : 'Comparing it with your profile and the fragrances you own. This usually takes under a minute.'
)

function focusHeading(): void {
  headingRef.value?.focus()
}

defineExpose({ focusHeading })
</script>
