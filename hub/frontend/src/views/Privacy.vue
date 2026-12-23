<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { call, store, useAction } from '../api'
import { CATEGORIES } from '../format'
import { SETTINGS, type Policy, type Setting } from '../types'

const NAMES: Record<Setting, string> = { storage: 'Store', ai: 'AI', redaction: 'Redact for AI', automatic_dismissal: 'Rules may dismiss' }
const VALUES: Record<Setting, Record<string, string>> = {
  storage: { none: 'Nothing', metadata_only: 'App and time only', full: 'Everything' },
  ai: { none: 'Never', local_only: 'Local only', cloud_allowed: 'Local or cloud' },
  redaction: { on: 'Yes', off: 'No' },
  automatic_dismissal: { blocked: 'No', allowed: 'Yes' },
}
const SCOPES = { default: 'Everything else', category: 'Categories', pattern: 'App groups', app: 'Apps' } as const
const policies = ref<Policy[] | null>(null)
const filter = ref('')
const open = ref('')
const { busy, error, run } = useAction()
const draft = reactive({ scope: 'app' as Policy['scope'], key: '' })
const beyond = ref(0)
async function load() {
  const answer = await call<{ policies: Policy[]; history_beyond: number }>('GET', '/privacy')
  policies.value = answer.policies
  beyond.value = answer.history_beyond
}
function cleanHistory() {
  if (confirm('Remove what these settings would no longer store from your saved history? This cannot be undone.')) change(() => call('POST', '/privacy/clean-history'))
}
onMounted(() => run(load))
const change = (work: () => Promise<unknown>) => run(async () => { await work(); await load() })
const groups = computed(() => (Object.keys(SCOPES) as Policy['scope'][])
  .map((scope) => ({ scope, rows: (policies.value ?? []).filter((p) => p.scope === scope && label(p).toLowerCase().includes(filter.value.toLowerCase())) }))
  .filter((g) => g.rows.length))
const apps = computed(() => Array.from(new Map(store.alerts.map((a) => [a.app_id, a.app_name]))))
const label = (p: Policy) => p.scope === 'category' ? CATEGORIES[Number(p.key)] ?? p.key : p.scope === 'default' ? 'Everything else' : p.key
const SUMMARY: Record<Setting, Record<string, string>> = {
  storage: { none: 'Not stored', metadata_only: 'Text not stored', full: 'Stored' },
  ai: { none: 'no AI', local_only: 'local AI only', cloud_allowed: 'AI allowed' },
  redaction: { on: 'redacted for AI', off: 'not redacted' },
  automatic_dismissal: { blocked: "rules can't dismiss", allowed: 'rules may dismiss' },
}
function summary(p: Policy): string {
  const text = SETTINGS.map((s) => SUMMARY[s][p[s] ?? '']).filter(Boolean).join(', ')
  return text ? text[0]!.toUpperCase() + text.slice(1) : 'Same as above'
}
function save(policy: Policy, name: Setting, value: string) {
  const { scope, key } = policy
  const values = Object.fromEntries(SETTINGS.map((s) => [s, policy[s]]))
  change(() => call('PUT', '/privacy', { scope, key, ...values, [name]: value || null }))
}
function add() {
  change(async () => {
    await call('PUT', '/privacy', { ...draft, scope: draft.scope === 'app' && draft.key.includes('*') ? 'pattern' : draft.scope })
    open.value = draft.scope === 'app' && draft.key.includes('*') ? `pattern${draft.key}` : draft.scope + draft.key
    draft.key = draft.scope === 'category' ? '0' : ''
  })
}
function applyPreset(name: string) {
  if (confirm(`Switch to the ${name} preset? It replaces the default and the previous preset. Your own app settings stay.`)) change(() => call('POST', '/privacy/preset', { preset: name }))
}
</script>

<template>
  <h1>Privacy</h1>
  <p class="hint mt-1 mb-5 max-w-prose">Choose what the hub may do with each app's alerts. A setting for an app wins over one for a group, then a category, then everything else. “Same as above” uses the next level.</p>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <div v-if="beyond" class="mb-6 rounded-lg bg-warn-bg px-4 py-3 text-sm sm:flex sm:items-center sm:gap-4">
    <p class="flex-1">Your history has {{ beyond }} older {{ beyond === 1 ? 'alert' : 'alerts' }} with more detail than these settings allow now.</p>
    <button class="btn mt-2 sm:mt-0" :disabled="busy" @click="cleanHistory">Clean up history</button>
  </div>
  <section class="mb-6 flex flex-wrap items-center gap-2">
    <h2 class="mr-2">Start from a preset</h2>
    <button v-for="name in ['strict', 'balanced', 'open']" :key="name" class="btn capitalize" :disabled="busy" @click="applyPreset(name)">{{ name }}</button>
  </section>
  <section class="mb-6">
    <h2 class="mb-2">Add an app or category</h2>
    <form class="flex flex-wrap gap-2" @submit.prevent="add">
      <select v-model="draft.scope" class="field !w-auto" aria-label="Kind" @change="draft.key = draft.scope === 'category' ? '0' : ''"><option value="app">App</option><option value="category">Category</option></select>
      <select v-if="draft.scope === 'category'" v-model="draft.key" class="field !w-auto flex-1" aria-label="Category"><option v-for="(name, n) in CATEGORIES" :key="n" :value="String(n)">{{ name }}</option></select>
      <template v-else>
        <input v-model="draft.key" list="apps" required class="field !w-auto min-w-48 flex-1" placeholder="com.example.app or com.example.*" aria-label="App ID" autocapitalize="none" autocomplete="off" />
        <datalist id="apps"><option v-for="[id, name] in apps" :key="id" :value="id">{{ name }}</option></datalist>
      </template>
      <button class="btn btn-main" :disabled="busy">Add</button>
    </form>
  </section>
  <input v-if="(policies?.length ?? 0) > 10" v-model="filter" type="search" class="field mb-4" placeholder="Filter this list" aria-label="Filter privacy settings" />
  <section v-for="group in groups" :key="group.scope" class="mb-6">
    <h2 class="mb-2">{{ SCOPES[group.scope] }}</h2>
    <ul class="card divide-y divide-line">
      <li v-for="p in group.rows" :key="p.id" class="px-4 py-3">
        <button v-if="p.scope !== 'default'" class="block w-full text-left" :aria-expanded="open === p.scope + p.key" @click="open = open === p.scope + p.key ? '' : p.scope + p.key">
          <span class="block text-sm font-medium break-all">{{ label(p) }}</span>
          <span class="hint">{{ summary(p) }}</span>
        </button>
        <div v-if="p.scope === 'default' || open === p.scope + p.key" class="grid grid-cols-2 gap-x-3 gap-y-2 sm:grid-cols-4" :class="{ 'mt-3': p.scope !== 'default' }">
          <label v-for="s in SETTINGS" :key="s" class="text-xs text-soft">{{ NAMES[s] }}
            <select class="field mt-0.5 !px-2 text-ink" :value="p[s] ?? ''" :disabled="busy" @change="save(p, s, ($event.target as HTMLSelectElement).value)">
              <option v-if="p.scope !== 'default'" value="">Same as above</option><option v-for="(name, v) in VALUES[s]" :key="v" :value="v">{{ name }}</option>
            </select>
          </label>
          <button v-if="p.scope !== 'default'" class="btn btn-danger col-span-full justify-self-start" :disabled="busy" :aria-label="`Remove ${label(p)}`" @click="change(() => call('DELETE', `/privacy/${p.id}`))">Remove</button>
        </div>
      </li>
    </ul>
  </section>
</template>
