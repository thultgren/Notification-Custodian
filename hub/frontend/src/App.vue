<script setup lang="ts">
import { onMounted } from 'vue'
import { RouterLink, RouterView } from 'vue-router'
import { call, signedIn, start, store, useAction } from './api'
import type { Me } from './types'
import SignIn from './views/SignIn.vue'

const { error, run } = useAction()
const links = [
  ['/', 'Alerts'], ['/rules', 'Rules'], ['/history', 'History'], ['/ai', 'AI'],
  ['/privacy', 'Privacy'], ['/relays', 'Relays'], ['/settings', 'Settings'],
] as const
onMounted(() => run(start))
const goLive = useAction()
function turnOffDryRun() {
  if (confirm('Rules will start dismissing alerts from your iPhone. This cannot be undone for alerts that are dismissed.'))
    goLive.run(async () => signedIn(await call<Me>('PATCH', '/settings', { global_dry_run: false })))
}
</script>

<template>
  <div v-if="!store.ready" class="mx-auto max-w-sm p-6 text-center">
    <template v-if="error">
      <p role="alert" class="mb-3">{{ error }}</p>
      <button class="btn" @click="run(start)">Try again</button>
    </template>
    <p v-else class="hint">Loading…</p>
  </div>
  <SignIn v-else-if="!store.me" />
  <div v-else class="mx-auto max-w-5xl md:flex">
    <nav aria-label="Main" class="sticky top-0 z-10 flex gap-1 overflow-x-auto border-b border-line bg-page px-3 py-2 md:h-screen md:w-44 md:shrink-0 md:flex-col md:border-0 md:px-4 md:py-8">
      <span class="hidden px-3 pb-4 text-sm leading-tight font-semibold md:block">Notification<br />Custodian</span>
      <RouterLink v-for="[to, name] in links" :key="to" :to="to"
        class="rounded-md px-3 py-2 text-sm whitespace-nowrap text-soft hover:text-ink"
        exact-active-class="bg-card !text-ink font-medium shadow-xs">{{ name }}</RouterLink>
    </nav>
    <main class="min-w-0 flex-1 px-4 pt-5 pb-16 md:px-8 md:pt-8">
      <div v-if="store.me.global_dry_run" class="mb-6 rounded-lg bg-warn-bg px-4 py-3 text-sm sm:flex sm:items-center sm:gap-4">
        <p class="flex-1"><strong class="text-warn">Dry run is on.</strong> Rules show what they would do, but nothing is dismissed.</p>
        <button class="btn mt-2 sm:mt-0" :disabled="goLive.busy.value" @click="turnOffDryRun">Turn off dry run</button>
      </div>
      <p v-if="goLive.error.value" role="alert" class="mb-4 text-sm text-danger">{{ goLive.error.value }}</p>
      <RouterView />
    </main>
  </div>
</template>
