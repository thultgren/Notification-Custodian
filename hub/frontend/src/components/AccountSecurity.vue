<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { call, useAction } from '../api'

interface Account { two_step: boolean; recovery_codes: number; other_sessions: number }
const account = ref<Account | null>(null)
const { busy, error, run } = useAction()
const load = async () => { account.value = await call<Account>('GET', '/account') }
onMounted(() => run(load))

const open = ref<'' | 'password' | 'two-step' | 'off'>('')
const form = reactive({ password: '', new_password: '', code: '' })
const setup = ref<{ key: string; qr: string } | null>(null)
const recovery = ref<string[]>([])
const message = ref('')
function show(panel: typeof open.value) {
  open.value = panel
  Object.assign(form, { password: '', new_password: '', code: '' })
  setup.value = null
  message.value = error.value = ''
}
const act = (work: () => Promise<unknown>, done: string) => run(async () => {
  await work()
  await load()
  show('')
  message.value = done
})
const changePassword = () => act(() => call('POST', '/account/password', { password: form.password, new_password: form.new_password }), 'Password changed. Other browsers are signed out.')
const signOutOthers = () => act(() => call('DELETE', '/account/other-sessions'), 'Other browsers are signed out.')
const turnOff = () => act(() => call('POST', '/account/two-step/off', { password: form.password }), 'Two-step sign-in is off.')
const begin = () => run(async () => { setup.value = await call('POST', '/account/two-step', { password: form.password }) })
const confirmCode = () => act(async () => {
  recovery.value = (await call<{ recovery_codes: string[] }>('POST', '/account/two-step/confirm', { code: form.code })).recovery_codes
}, '')
</script>

<template>
  <section class="mt-10 max-w-lg border-t border-line pt-6">
    <h2 class="mb-3">Sign-in</h2>
    <p v-if="message" role="status" class="mb-3 text-sm text-accent">{{ message }}</p>
    <p v-if="error" role="alert" class="mb-3 text-sm text-danger">{{ error }}</p>
    <div v-if="recovery.length" class="card mb-4 p-4">
      <p class="text-sm"><strong class="font-medium">Two-step sign-in is on. Save these recovery codes now.</strong> Each one works once, if you lose your authenticator app. They won't be shown again.</p>
      <ul class="my-3 grid grid-cols-2 gap-1 font-mono text-sm select-all"><li v-for="c in recovery" :key="c">{{ c }}</li></ul>
      <button class="btn" @click="recovery = []">I saved them</button>
    </div>

    <form v-if="open === 'password'" class="card space-y-4 p-4" @submit.prevent="changePassword">
      <div><label class="label" for="old">Current password</label><input id="old" v-model="form.password" type="password" class="field" required autocomplete="current-password" /></div>
      <div><label class="label" for="new">New password</label><input id="new" v-model="form.new_password" type="password" class="field" required minlength="10" maxlength="256" autocomplete="new-password" /><p class="hint mt-1">At least 10 characters.</p></div>
      <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">Change password</button><button type="button" class="btn" @click="show('')">Cancel</button></div>
    </form>
    <form v-else-if="open === 'two-step' && setup" class="card space-y-4 p-4" @submit.prevent="confirmCode">
      <p class="text-sm">Scan this with your authenticator app, or type the key into it.</p>
      <img :src="setup.qr" alt="QR code for your authenticator app" class="w-48 rounded-md" />
      <p class="font-mono text-sm break-all select-all">{{ setup.key }}</p>
      <div><label class="label" for="totp">Code from the app</label><input id="totp" v-model="form.code" class="field" required inputmode="numeric" maxlength="8" autocomplete="one-time-code" /></div>
      <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">Turn on</button><button type="button" class="btn" @click="show('')">Cancel</button></div>
    </form>
    <form v-else-if="open" class="card space-y-4 p-4" @submit.prevent="open === 'off' ? turnOff() : begin()">
      <div><label class="label" for="confirm">Your password</label><input id="confirm" v-model="form.password" type="password" class="field" required autocomplete="current-password" /></div>
      <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">{{ open === 'off' ? 'Turn off two-step sign-in' : 'Continue' }}</button><button type="button" class="btn" @click="show('')">Cancel</button></div>
    </form>
    <template v-else-if="account">
      <div class="flex flex-wrap gap-2">
        <button class="btn" @click="show('password')">Change password</button>
        <button class="btn" @click="show(account.two_step ? 'off' : 'two-step')">{{ account.two_step ? 'Turn off two-step sign-in' : 'Turn on two-step sign-in' }}</button>
        <button v-if="account.other_sessions" class="btn" :disabled="busy" @click="signOutOthers">Sign out other browsers ({{ account.other_sessions }})</button>
      </div>
      <p v-if="account.two_step" class="hint mt-2">Two-step sign-in is on. {{ account.recovery_codes }} recovery codes left.</p>
    </template>
  </section>
</template>
