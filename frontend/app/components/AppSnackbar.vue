<!-- The app's one snackbar for transient feedback. Light surface with a status-coloured
     outline and icon, like the tonal alerts but opaque so it stays legible over page
     content. Open state is one-way in, `update:model-value` out. -->
<template>
  <VSnackbar
    :model-value="modelValue"
    :timeout="timeout"
    color="surface"
    variant="elevated"
    :elevation="3"
    rounded="lg"
    location="top"
    :class="['app-snackbar', `app-snackbar--${color}`]"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div class="d-flex align-center ga-3">
      <VIcon
        :icon="ICONS[color]"
        :color="color"
        size="22"
      />
      <span class="text-body-2">{{ message }}</span>
    </div>
  </VSnackbar>
</template>

<script setup lang="ts">
import type { RatingFeedback } from '~/composables/useRating'

const ICONS = {
  success: 'mdi-check-circle-outline',
  error: 'mdi-alert-circle-outline',
  info: 'mdi-information-outline',
} as const

withDefaults(
  defineProps<{
    modelValue: boolean
    message?: string
    color?: RatingFeedback['color']
    timeout?: number
  }>(),
  { message: '', color: 'info', timeout: 4000 },
)

const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()
</script>

<style scoped>
/* Content-sized rather than Vuetify's 344-672px band; outline carries the status colour. */
.app-snackbar :deep(.v-snackbar__wrapper) {
  min-width: 0;
  width: fit-content;
  max-width: min(420px, calc(100vw - 32px));
  border: 1px solid var(--snack-accent, rgb(var(--v-theme-info)));
}
.app-snackbar :deep(.v-snackbar__content) {
  padding: 12px 16px;
}
.app-snackbar--success { --snack-accent: rgb(var(--v-theme-success)); }
.app-snackbar--error { --snack-accent: rgb(var(--v-theme-error)); }
.app-snackbar--info { --snack-accent: rgb(var(--v-theme-info)); }
</style>
