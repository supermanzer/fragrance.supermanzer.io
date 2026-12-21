<template>
  <v-form @submit.prevent="submit">
    <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-4">
      Which fragrance are you curious about?
    </h2>
    <v-text-field
      ref="fieldRef"
      v-model="query"
      label="Fragrance name"
      hint="Add the house if you know it, for example Bleu de Chanel Chanel"
      persistent-hint
      variant="outlined"
      rounded="lg"
      maxlength="200"
      clearable
      autocomplete="off"
      enterkeyhint="search"
      :rules="rules"
      :disabled="disabled"
    />
    <v-btn
      type="submit"
      color="primary"
      variant="flat"
      rounded="lg"
      class="mt-4"
      prepend-icon="mdi-magnify"
      :loading="busy"
      :disabled="disabled"
    >
      Find fragrance
    </v-btn>
  </v-form>
</template>

<script setup lang="ts">
const props = defineProps<{
  readonly busy: boolean
  readonly disabled: boolean
  readonly initialQuery?: string
}>()

const emit = defineEmits<{
  submit: [query: string]
}>()

const query = ref<string | null>(props.initialQuery ?? '')
const headingRef = ref<HTMLElement | null>(null)
const fieldRef = ref<{ focus: () => void } | null>(null)

const rules = [
  (v: string | null) => !!v?.trim() || 'Enter a fragrance name',
  (v: string | null) => (v?.trim().length ?? 0) >= 2 || 'Use at least 2 characters',
  (v: string | null) => (v?.length ?? 0) <= 200 || 'Use 200 characters or fewer',
]

function submit(): void {
  if (props.disabled || props.busy) return
  const value = query.value?.trim() ?? ''
  if (value.length < 2 || value.length > 200) return
  emit('submit', value)
}

function focusField(): void {
  fieldRef.value?.focus()
}

defineExpose({ focusField })
</script>
