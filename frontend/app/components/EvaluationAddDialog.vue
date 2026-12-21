<template>
  <v-dialog :model-value="modelValue" max-width="480" @update:model-value="onToggle">
    <v-card rounded="xl">
      <v-card-title class="pt-6 px-6 pb-2 text-h5 font-weight-regular">Add to collection</v-card-title>
      <v-card-text class="px-6">
        <p class="text-body-1 mb-4">{{ name }} by {{ house }}</p>
        <AppAlert v-model="error" class="mb-4" />
        <div id="eval-add-rating" class="text-body-2 mb-2">How would you rate it?</div>
        <v-btn-toggle
          v-model="status"
          divided
          variant="outlined"
          rounded="lg"
          :color="status ? statusColor(status) : undefined"
          aria-labelledby="eval-add-rating"
          class="mb-4"
        >
          <v-btn value="own">Own</v-btn>
          <v-btn value="like">Like</v-btn>
          <v-btn value="dislike">Dislike</v-btn>
        </v-btn-toggle>
        <v-textarea
          v-model="notes"
          label="Notes (optional)"
          variant="outlined"
          rounded="lg"
          rows="2"
          auto-grow
          maxlength="2000"
        />
      </v-card-text>
      <v-card-actions class="px-6 pb-6 pt-4">
        <v-spacer />
        <v-btn variant="text" rounded="lg" @click="close">Cancel</v-btn>
        <v-btn
          color="primary"
          variant="flat"
          rounded="lg"
          :loading="saving"
          :disabled="!status"
          @click="add"
        >
          Add
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { useFragrance, type Fragrance } from '~/composables/useFragrance'
import { isSubscriptionRequired } from '~/composables/useApi'

const props = defineProps<{
  readonly modelValue: boolean
  readonly name: string
  readonly house: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  added: [fragrance: Fragrance]
}>()

const { createFragrance } = useFragrance()

const status = ref<Fragrance['status'] | null>(null)
const notes = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

// Fresh dialog every time it opens: no preselected rating, no stale error.
watch(() => props.modelValue, (open) => {
  if (open) {
    status.value = null
    notes.value = ''
    error.value = null
  }
})

function onToggle(value: boolean): void {
  emit('update:modelValue', value)
}

function close(): void {
  emit('update:modelValue', false)
}

async function add(): Promise<void> {
  if (!status.value || saving.value) return
  saving.value = true
  error.value = null
  try {
    const created = await createFragrance({
      name: props.name,
      house: props.house,
      status: status.value,
      notes: notes.value,
    })
    emit('added', created)
    close()
  } catch (err: unknown) {
    const e = err as { status?: number; data?: { detail?: string } }
    if (isSubscriptionRequired(err)) {
      error.value = READ_ONLY_WRITE_NOTICE
    } else if (e.status === 400 || e.status === 409) {
      error.value = e.data?.detail ?? 'That fragrance is already in your collection.'
    } else {
      error.value = 'Could not add this fragrance. Please try again.'
    }
  } finally {
    saving.value = false
  }
}
</script>
