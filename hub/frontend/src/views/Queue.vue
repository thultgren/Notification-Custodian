<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { call, now, store, useAction } from '../api'
import { ago, until } from '../format'
import type { Alert } from '../types'

const router = useRouter()
const app = ref('')
const { busy, error, run } = useAction()
const apps = computed(() => Array.from(new Map(store.alerts.map((a) => [a.app_id, a.app_name || a.app_id]))).sort((a, b) => a[1].localeCompare(b[1])))
const shown = computed(() => store.alerts.filter((a) => !app.value || a.app_id === app.value))
const unclaimed = computed(() => store.relays.some((r) => r.peers.some((p) => p.connected && !p.phone_id)))

function plan(alert: Alert): string {
  const d = alert.decision
  if (alert.status === 'dismissing') return 'Dismissing…'
  if (d.expires_at) {
    if (alert.dry_run_logged && d.dry_run) return `Would have been dismissed by “${d.rule_name}”`
    return `${d.dry_run ? 'Would be dismissed' : 'Will be dismissed'} ${until(d.expires_at, now.value)} by “${d.rule_name}”`
  }
  if (d.rule_name) return d.reason ? `“${d.rule_name}” did nothing: ${d.reason}` : `Kept by “${d.rule_name}”`
  return ''
}
const dismiss = (alert: Alert) => run(() => call('POST', `/alerts/${alert.id}/dismiss`))
const makeRule = (alert: Alert) => router.push({ path: '/rules', query: { app: alert.app_id, name: alert.app_name || alert.app_id } })
</script>

<template>
  <header class="mb-5 flex flex-wrap items-center gap-3">
    <h1 class="flex-1">Alerts <span v-if="store.loaded" class="font-normal text-soft">{{ store.alerts.length }}</span></h1>
    <span v-if="!store.live && store.loaded" class="text-sm text-warn">Reconnecting…</span>
    <select v-if="apps.length > 1" v-model="app" aria-label="Filter by app" class="field !w-auto max-w-52">
      <option value="">All apps</option><option v-for="[id, name] in apps" :key="id" :value="id">{{ name }}</option>
    </select>
  </header>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <p v-if="unclaimed" class="mb-4 rounded-lg bg-warn-bg px-4 py-3 text-sm">
    A new phone is connected. <RouterLink to="/relays" class="font-medium underline">Say whose it is</RouterLink> to see its alerts.
  </p>
  <p v-if="!store.loaded" class="hint">Loading…</p>
  <p v-else-if="!store.relays.length" class="hint">
    No relay yet. <RouterLink to="/relays" class="font-medium text-accent underline">Connect one</RouterLink> to start reading your iPhone's alerts.
  </p>
  <p v-else-if="!store.alerts.length" class="hint">No alerts right now.</p>
  <ul v-else class="card divide-y divide-line">
    <li v-for="alert in shown" :key="alert.id" class="px-4 py-3.5" :class="{ 'opacity-60': !alert.reachable }">
      <div class="flex items-baseline gap-2 text-sm text-soft">
        <span class="min-w-0 truncate font-medium">{{ alert.app_name || alert.app_id }}</span>
        <span v-if="store.phones.length > 1" class="shrink-0">{{ alert.phone_name }}</span>
        <time :datetime="alert.created_at" class="ml-auto shrink-0">{{ ago(alert.created_at, now) }}</time>
      </div>
      <div class="mt-0.5 sm:flex sm:items-end sm:gap-4">
        <div class="min-w-0 flex-1 break-words">
          <p v-if="alert.title === null" class="hint">Text will return when a relay reconnects.</p>
          <p class="font-medium">{{ alert.title }}</p>
          <p v-if="alert.subtitle" class="text-sm">{{ alert.subtitle }}</p>
          <p v-if="alert.message" class="line-clamp-3 text-sm">{{ alert.message }}</p>
          <p v-if="plan(alert)" class="mt-1 text-sm text-accent">{{ plan(alert) }}</p>
          <p v-if="alert.last_error" class="mt-1 text-sm text-danger">{{ alert.last_error }}</p>
        </div>
        <div class="mt-2 flex shrink-0 gap-2 sm:mt-0">
          <button class="btn" @click="makeRule(alert)">Make rule</button>
          <button class="btn" :disabled="busy || !!alert.dismiss_block || alert.status !== 'active'" :title="alert.dismiss_block" @click="dismiss(alert)">Dismiss</button>
        </div>
      </div>
      <p v-if="alert.dismiss_block" class="hint mt-1">Can't be dismissed: {{ alert.dismiss_block }}.</p>
    </li>
  </ul>
</template>
