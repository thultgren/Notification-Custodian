<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { ApiError, browserZone, call, signedIn, store, useAction, zones } from '../api'
import type { Me } from '../types'

// "setup" makes the first account. "join" and "reset" need a code from an admin.
const mode = ref<'login' | 'setup' | 'join' | 'reset'>(store.needsSetup ? 'setup' : 'login')
const isNew = computed(() => mode.value === 'setup' || mode.value === 'join')
const needsCode = ref(false)
const form = reactive({
  username: '', password: '', timezone: browserZone, code: '', history_enabled: false,
  history_retention_days: 30 as number | null, privacy_preset: 'balanced',
})
const { busy, error, run } = useAction()
const TITLES = { login: 'Sign in', setup: 'Set up Notification Custodian', join: 'Create your account', reset: 'Choose a new password' }
const BUTTONS = { login: 'Sign in', setup: 'Create account', join: 'Create account', reset: 'Save and sign in' }
const presets = [
  ['strict', 'Strict', 'Never stores alert text and never uses AI.'],
  ['balanced', 'Balanced', 'Leaves messages alone. Never stores alerts from password, banking and health apps.'],
  ['open', 'Open', 'Rules apply to every app. Still never stores text from password, banking and health apps.'],
]
function go(to: typeof mode.value) {
  mode.value = to
  needsCode.value = false
  error.value = ''
  form.code = form.password = ''
}
function submit() {
  run(async () => {
    const { code, username, password, ...rest } = form
    const [path, body] = {
      login: ['/login', { username, password, code }],
      setup: ['/setup', { username, password, setup_code: code, ...rest }],
      join: ['/join', { username, password, code, ...rest }],
      reset: ['/reset-password', { password, code }],
    }[mode.value] as [string, object]
    try { signedIn(await call<Me>('POST', path, body)) } catch (e) {
      // The password was right, and this account also needs a code.
      if (mode.value === 'login' && e instanceof ApiError && e.status === 403 && !needsCode.value) needsCode.value = true
      else throw e
    }
  })
}
</script>

<template>
  <main class="mx-auto max-w-md px-4 py-10 sm:py-16">
    <h1>{{ TITLES[mode] }}</h1>
    <p v-if="mode === 'setup'" class="hint mt-1">Create the account that manages this hub.</p>
    <form class="mt-6 space-y-5" @submit.prevent="submit">
      <div v-if="(mode === 'setup' && store.needsSetupCode) || mode === 'join' || mode === 'reset'">
        <label class="label" for="code">Code</label>
        <input id="code" v-model="form.code" class="field" required maxlength="32" autocomplete="off" />
        <p class="hint mt-1">{{ mode === 'setup' ? "It is in the hub's log." : 'You get it from the person who manages this hub.' }}</p>
      </div>
      <div v-if="mode !== 'reset'">
        <label class="label" for="username">Username</label>
        <input id="username" v-model="form.username" class="field" required maxlength="64" autocomplete="username" autocapitalize="none" />
      </div>
      <div>
        <label class="label" for="password">Password</label>
        <input id="password" v-model="form.password" class="field" type="password" required :minlength="mode === 'login' ? undefined : 10"
          :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" />
        <p v-if="mode !== 'login'" class="hint mt-1">At least 10 characters.</p>
      </div>
      <div v-if="needsCode">
        <label class="label" for="second">Code from your authenticator app</label>
        <input id="second" v-model="form.code" class="field" required maxlength="32" autocomplete="one-time-code" />
        <p class="hint mt-1">Or one of your recovery codes.</p>
      </div>
      <template v-if="isNew">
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
      <button class="btn btn-main w-full" :disabled="busy">{{ BUTTONS[mode] }}</button>
    </form>
    <div v-if="!store.needsSetup" class="mt-6 flex flex-wrap gap-x-5 gap-y-2 text-sm">
      <button v-if="mode !== 'login'" class="font-medium text-accent underline" @click="go('login')">Sign in instead</button>
      <template v-else>
        <button class="font-medium text-accent underline" @click="go('join')">I was invited</button>
        <button class="font-medium text-accent underline" @click="go('reset')">I have a code for a new password</button>
      </template>
    </div>
  </main>
</template>
