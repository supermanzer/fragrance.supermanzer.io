<template>
  <section>
    <h2 ref="headingRef" tabindex="-1" class="text-h6 font-weight-regular mb-2">Previous evaluations</h2>

    <v-skeleton-loader v-if="loading" type="list-item-two-line@3" />

    <v-alert v-else-if="error" type="error" variant="tonal" rounded="lg">
      {{ error }}
      <template #append>
        <v-btn variant="text" rounded="lg" @click="emit('retry')">Retry</v-btn>
      </template>
    </v-alert>

    <div v-else-if="items.length === 0" class="py-8 text-center">
      <v-icon icon="mdi-history" size="40" class="mb-2 text-medium-emphasis" />
      <p class="text-body-1 mb-1">No evaluations yet.</p>
      <p class="text-body-2 text-medium-emphasis mb-0">
        Evaluations you run will be kept here so you can come back to them.
      </p>
    </div>

    <v-list v-else lines="two" class="pa-0 bg-transparent">
      <v-list-item
        v-for="item in items"
        :key="item.id"
        class="px-0"
        @click="emit('open', item.id)"
      >
        <v-list-item-title>{{ label(item) }}</v-list-item-title>
        <v-list-item-subtitle>
          {{ subtitle(item) }}
        </v-list-item-subtitle>
        <template #append>
          <v-chip size="small" variant="tonal" :color="chip(item).color" class="mr-2">
            {{ chip(item).text }}
          </v-chip>
          <v-btn
            v-if="canRemove(item)"
            icon="mdi-delete-outline"
            variant="text"
            :aria-label="`Remove ${label(item)} from history`"
            @click.stop="askRemove(item)"
          />
        </template>
      </v-list-item>
    </v-list>

    <v-dialog v-model="confirmOpen" max-width="380">
      <v-card rounded="xl">
        <v-card-title class="pt-6 px-6 pb-2 text-h5 font-weight-regular">Remove this evaluation?</v-card-title>
        <v-card-text class="px-6">
          This only removes it from your history. Your collection is not changed.
        </v-card-text>
        <v-card-actions class="px-6 pb-6 pt-4">
          <v-spacer />
          <v-btn variant="text" rounded="lg" @click="confirmOpen = false">Cancel</v-btn>
          <v-btn color="primary" variant="flat" rounded="lg" @click="confirmRemove">Remove</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </section>
</template>

<script setup lang="ts">
import type { Evaluation } from '~/composables/useEvaluations'

defineProps<{
  readonly items: Evaluation[]
  readonly loading: boolean
  readonly error: string | null
}>()

const emit = defineEmits<{
  open: [id: number]
  remove: [id: number]
  retry: []
}>()

const headingRef = ref<HTMLElement | null>(null)
const confirmOpen = ref(false)
const pendingId = ref<number | null>(null)

function label(item: Evaluation): string {
  return item.name || `“${item.query}”`
}

function subtitle(item: Evaluation): string {
  const date = new Date(item.created_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  return item.house ? `${item.house} · ${date}` : date
}

function chip(item: Evaluation): { text: string; color: string } {
  if (item.status === 'failed') return { text: 'Failed', color: 'error' }
  if (item.status === 'looking_up' || item.status === 'evaluating') return { text: 'In progress', color: 'default' }
  if (item.status === 'awaiting_confirmation') return { text: 'Needs confirmation', color: 'default' }
  if (item.already_in_collection) return { text: 'Already owned', color: statusColor(item.already_in_collection) }
  if (item.would_enjoy) return { text: verdictChipLabel(item.would_enjoy), color: verdictColor(item.would_enjoy) }
  return { text: 'Done', color: 'default' }
}

// The server rejects DELETE on in-flight rows (409), so don't offer it.
function canRemove(item: Evaluation): boolean {
  return item.status !== 'looking_up' && item.status !== 'evaluating'
}

function askRemove(item: Evaluation): void {
  pendingId.value = item.id
  confirmOpen.value = true
}

function confirmRemove(): void {
  if (pendingId.value !== null) emit('remove', pendingId.value)
  pendingId.value = null
  confirmOpen.value = false
  // The row (and its button) is gone after removal, so land on the section heading.
  nextTick(() => headingRef.value?.focus())
}
</script>
