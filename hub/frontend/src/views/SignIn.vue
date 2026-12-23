<script setup lang="ts">
import { reactive } from 'vue'
import { browserZone, call, signedIn, store, useAction, zones } from '../api'
import type { Me } from '../types'

const form = reactive({
  username: '', password: '', timezone: browserZone, setup_code: '', history_enabled: false,
  history_retention_days: 30 as number | null, privacy_preset: 'balanced',
})
const { busy, error, run } = useAction()
const presets = [
  ['strict', 'Strict', 'Never stores alert text and never uses AI.'],
  ['balanced', 'Balanced', 'Leaves messages alone. Never stores alerts from password, banking and health apps.'],
  ['open', 'Open', 'Rules apply to every app. Still never stores text from password, banking and health apps.'],
]
function submit() {
  run(async () => {
    const { username, password } = form
    signedIn(await call<Me>('POST', store.needsSetup ? '/setup' : '/login', store.needsSetup ? form : { username, password }))
  })
}
</script>

<template>
  <main class="mx-auto max-w-md px-4 py-10 sm:py-16">
    <h1>{{ store.needsSetup ? 'Set up Notification Custodian' : 'Sign in' }}</h1>
    <p v-if="store.needsSetup" class="hint mt-1">Create the account that manages this hub.</p>
    <form class="mt-6 space-y-5" @submit.prevent="submit">
      <div v-if="store.needsSetupCode">
        <label class="label" for="code">Setup code</label>
        <input id="code" v-model="form.setup_code" class="field" required autocomplete="off" />
        <p class="hint mt-1">It is in the hub's log.</p>
      </div>
      <div>
        <label class="label" for="username">Username</label>
        <input id="username" v-model="form.username" class="field" required maxlength="64" autocomplete="username" autocapitalize="none" />
      </div>
      <div>
        <label class="label" for="password">Password</label>
        <input id="password" v-model="form.password" class="field" type="password" required :minlength="store.needsSetup ? 10 : undefined"
          :autocomplete="store.needsSetup ? 'new-password' : 'current-password'" />
        <p v-if="store.needsSetup" class="hint mt-1">At least 10 characters.</p>
      </div>
      <template v-if="store.needsSetup">
        <div>
          <label class="label" for="zone">Time zone</label>
          <select id="zone" v-model="form.timezone" class="field"><option v-for="z in zones" :key="z">{{ z }}</option></select>
        </div>
        <fieldset>
          <legend class="label">Privacy</legend>
          <label v-for="[value, name, text] in presets" :key="value" class="flex gap-3 py-1.5 text-sm">
            <input v-model="form.privacy_preset" type="radio" name="preset" :value="value" class="mt-1 self-start accent-accent" />
            <span><strong class="font-medium">{{ name }}.</strong> <span class="text-soft">{{ text }}</span></span>
          </label>
          <p class="hint mt-1">You can change this for any app later.</p>
        </fieldset>
        <fieldset>
          <legend class="label">History</legend>
          <label class="flex gap-3 text-sm">
            <input v-model="form.history_enabled" type="checkbox" class="mt-1 self-start accent-accent" />
            <span>Keep a history of alerts on this hub. You need it for search, the digest, and testing rules on past alerts.</span>
          </label>
          <div v-if="form.history_enabled" class="mt-3">
            <label class="label" for="days">Delete after</label>
            <select id="days" v-model="form.history_retention_days" class="field">
              <option :value="7">7 days</option><option :value="30">30 days</option><option :value="90">90 days</option><option :value="null">Never</option>
            </select>
          </div>
        </fieldset>
      </template>
      <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
      <button class="btn btn-main w-full" :disabled="busy">{{ store.needsSetup ? 'Create account' : 'Sign in' }}</button>
    </form>
  </main>
</template>
