<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { call, store, useAction } from '../api'
import type { HistoryEntry } from '../types'

const PAGE = 50
const rows = ref<HistoryEntry[] | null>(null)
const q = ref('')
const digest = ref(false)
const more = ref(false)
const { busy, error, run } = useAction()
let latest = 0
async function load(append = false) {
  const mine = ++latest
  const params = new URLSearchParams({ q: q.value, digest_only: String(digest.value), limit: String(PAGE) })
  const last = append ? rows.value?.at(-1) : undefined
  if (last) params.set('before', last.created_at)
  error.value = ''
  try {
    const found = await call<HistoryEntry[]>('GET', `/history?${params}`)
    if (mine !== latest) return
    rows.value = append ? [...(rows.value ?? []), ...found] : found
    more.value = found.length === PAGE
  } catch (e) { if (mine === latest) error.value = (e as Error).message }
}
let timer: ReturnType<typeof setTimeout> | undefined
watch(q, () => { clearTimeout(timer); timer = setTimeout(load, 250) })
watch(digest, () => load())
onMounted(() => load())
const RESULTS: Record<string, string> = { auto_dismissed: 'Dismissed by a rule', manual_dismissed: 'Dismissed by you here', ios_cleared: 'Cleared on the phone' }
function outcome(row: HistoryEntry): string {
  const parts = [row.resolution ? RESULTS[row.resolution] ?? row.resolution : 'Still on the phone']
  if (row.rule_name && row.resolution === 'auto_dismissed') parts[0] = `Dismissed by “${row.rule_name}”`
  if (row.dry_run && row.resolution !== 'auto_dismissed') parts.push(`dry run of “${row.rule_name}”`)
  return parts.join(' · ')
}
const date = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
function clear() {
  if (confirm('Delete all history? This cannot be undone.')) run(async () => { await call('DELETE', '/history'); await load() })
}
</script>

<template>
  <header class="mb-5 flex items-center gap-3"><h1 class="flex-1">History</h1><button v-if="rows?.length" class="btn btn-danger" :disabled="busy" @click="clear">Delete all</button></header>
  <p v-if="!store.me?.history_enabled" class="mb-5 rounded-lg bg-warn-bg px-4 py-3 text-sm">History is off, so new alerts aren't saved. <RouterLink to="/settings" class="font-medium underline">Turn it on in Settings</RouterLink></p>
  <div class="mb-4 flex flex-wrap gap-3">
    <input v-model="q" type="search" class="field min-w-40 flex-1" placeholder="Search text or app" aria-label="Search history" />
    <label class="flex items-center gap-2 text-sm"><input v-model="digest" type="checkbox" class="accent-accent" /> Digest only</label>
  </div>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <p v-if="rows && !rows.length" class="hint">{{ q || digest ? 'Nothing matches.' : 'Nothing saved yet.' }}</p>
  <ul v-if="rows?.length" class="card divide-y divide-line">
    <li v-for="row in rows" :key="row.id" class="px-4 py-3 break-words">
      <div class="flex gap-2 text-sm text-soft"><span class="min-w-0 truncate font-medium">{{ row.app_name || row.app_id }}</span><time :datetime="row.created_at" class="ml-auto shrink-0">{{ date(row.created_at) }}</time></div>
      <p v-if="row.title === null" class="hint">Text not stored</p>
      <p class="font-medium">{{ row.title }}</p>
      <p v-if="row.subtitle" class="text-sm">{{ row.subtitle }}</p><p v-if="row.message" class="text-sm">{{ row.message }}</p>
      <p class="hint mt-0.5">{{ outcome(row) }}</p>
    </li>
  </ul>
  <button v-if="more" class="btn mt-4" @click="load(true)">Show older</button>
</template>
