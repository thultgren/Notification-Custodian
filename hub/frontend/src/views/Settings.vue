<script setup lang="ts">
import { reactive, ref } from 'vue'
import { call, signedOut, store, useAction, zones } from '../api'
import AccountSecurity from '../components/AccountSecurity.vue'
import Household from '../components/Household.vue'
import type { Me } from '../types'

const me = store.me!
const form = reactive({
  timezone: me.timezone, global_dry_run: me.global_dry_run, history_enabled: me.history_enabled,
  history_retention_days: me.history_retention_days, labels: me.dismiss_labels.join(', '), mqtt_enabled: me.mqtt_enabled,
})
const saved = ref(false)
const { busy, error, run } = useAction()
async function save() {
  saved.value = false
  const { labels, ...rest } = form
  const dismiss_labels = labels.split(',').map((x) => x.trim()).filter(Boolean)
  saved.value = await run(async () => { store.me = await call<Me>('PATCH', '/settings', { ...rest, dismiss_labels }) })
}
const signOut = () => run(async () => { await call('POST', '/logout'); signedOut() })
</script>

<template>
  <h1 class="mb-5">Settings</h1>
  <form class="max-w-lg space-y-6" @submit.prevent="save" @input="saved = false">
    <label class="flex gap-3 text-sm"><input v-model="form.global_dry_run" type="checkbox" class="mt-1 self-start accent-accent" /><span><strong class="font-medium">Dry run for all rules</strong><br /><span class="text-soft">Show what rules would do, without dismissing anything.</span></span></label>
    <div>
      <label class="flex gap-3 text-sm"><input v-model="form.history_enabled" type="checkbox" class="mt-1 self-start accent-accent" /><span><strong class="font-medium">Keep history</strong><br /><span class="text-soft">Save alerts on this hub, within each app's privacy settings. Turning this off keeps what is already saved.</span></span></label>
      <div class="mt-3 pl-7"><label class="label" for="days">Delete after</label><select id="days" v-model="form.history_retention_days" class="field"><option :value="7">7 days</option><option :value="30">30 days</option><option :value="90">90 days</option><option :value="null">Never</option></select></div>
    </div>
    <div><label class="label" for="zone">Time zone</label><select id="zone" v-model="form.timezone" class="field"><option v-for="z in zones" :key="z">{{ z }}</option></select></div>
    <div><label class="label" for="labels">Words that mean “dismiss”</label><input id="labels" v-model="form.labels" class="field" autocomplete="off" />
      <p class="hint mt-1">The hub only presses an alert's button if its label is here. Separate them with commas. Add your language's word for “Clear” if your iPhone isn't in English. Calls are never touched.</p></div>
    <label v-if="me.mqtt_available" class="flex gap-3 text-sm"><input v-model="form.mqtt_enabled" type="checkbox" class="mt-1 self-start accent-accent" /><span><strong class="font-medium">Send my alerts to MQTT</strong><br /><span class="text-soft">For home automation. Anyone who can read this hub's MQTT broker can read them. Each app's “Store” setting decides what is sent.</span></span></label>
    <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
    <div class="flex items-center gap-3"><button class="btn btn-main" :disabled="busy">Save</button><span v-if="saved" role="status" class="text-sm text-accent">Saved</span></div>
  </form>
  <AccountSecurity />
  <Household v-if="store.me?.role === 'admin'" />
  <section class="mt-10 max-w-lg border-t border-line pt-5 text-sm"><p class="mb-3 text-soft">Signed in as {{ store.me?.username }}. Version {{ store.me?.version }}.</p><button class="btn" :disabled="busy" @click="signOut">Sign out</button></section>
</template>
