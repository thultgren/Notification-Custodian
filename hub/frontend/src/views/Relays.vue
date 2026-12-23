<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { browserZone, call, now, refresh, store, useAction, zones } from '../api'
import { ago } from '../format'
import type { Phone, Relay } from '../types'

const { busy, error, run } = useAction()
const code = ref<{ code: string; expires_at: string } | null>(null)
const secondsLeft = computed(() => code.value ? (Date.parse(code.value.expires_at) - now.value) / 1000 : 0)
const change = (work: () => Promise<unknown>) => run(async () => { await work(); await refresh() })
const newCode = () => run(async () => { code.value = await call('POST', '/pairing-codes'); now.value = Date.now() })
const TYPES: Record<string, string> = { windows: 'Windows', esp32: 'ESP32', linux: 'Linux', simulated: 'Simulated' }
type Peer = Relay['peers'][number]

const claiming = ref<{ relay: Relay; peer: Peer } | null>(null)
const form = reactive({ phone_id: '', name: '', timezone: browserZone })
function claim(relay: Relay, peer: Peer) {
  claiming.value = { relay, peer }
  Object.assign(form, { phone_id: store.phones.find((p) => p.name === peer.name)?.id ?? '', name: peer.name || 'My iPhone', timezone: store.me?.timezone ?? browserZone })
}
const link = (relay: Relay, peer: Peer, phone_id: string | null) => call('PUT', '/phone-links', { relay_id: relay.id, peer_id: peer.peer_id, phone_id })
async function saveClaim() {
  const { relay, peer } = claiming.value!
  await change(async () => {
    const id = form.phone_id || (await call<Phone>('POST', '/phones', { name: form.name, timezone: form.timezone })).id
    await link(relay, peer, id)
    claiming.value = null
  })
}
const phoneName = (id: string | null) => store.phones.find((p) => p.id === id)?.name
function peerState(peer: Peer): string {
  if (!peer.connected) return `last seen ${ago(peer.last_seen_at, now.value)}`
  const signal = peer.rssi === null ? '' : `, signal ${peer.rssi} dBm`
  return `${peer.snapshot === 'running' ? 'reading alerts' : 'connected'}${signal}`
}
function revoke(relay: Relay) {
  if (confirm(`Remove “${relay.name}”? It must be paired again to reconnect.`)) change(() => call('DELETE', `/relays/${relay.id}`))
}
function update(relay: Relay, event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) change(() => call('POST', `/relays/${relay.id}/firmware`, file))
}
function updateText({ update }: Relay): string {
  if (!update) return ''
  return {
    sending: `Sending version ${update.version}…`, restarting: `Restarting with version ${update.version}…`,
    done: `Updated to version ${update.version}.`, failed: `The update failed. ${update.detail}.`,
  }[update.state]
}
function removePhone(phone: Phone) {
  if (confirm(`Remove “${phone.name}”? Its history is deleted too.`)) change(() => call('DELETE', `/phones/${phone.id}`))
}
const setZone = (phone: Phone, timezone: string) => change(() => call('PUT', `/phones/${phone.id}`, { name: phone.name, timezone }))
</script>

<template>
  <header class="mb-1 flex items-center gap-3"><h1 class="flex-1">Relays</h1><button class="btn btn-main" :disabled="busy" @click="newCode">Pair a relay</button></header>
  <p class="hint mb-5">A relay stays near your iPhone and passes its alerts to this hub.</p>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <section v-if="code" class="card mb-6 p-4">
    <template v-if="secondsLeft > 0">
      <p class="text-sm">Enter this code in the relay. It works once, for the next {{ Math.ceil(secondsLeft / 60) }} min.</p>
      <p class="my-2 font-mono text-3xl tracking-wider select-all">{{ code.code }}</p>
    </template>
    <p v-else class="text-sm">That code has expired. Choose “Pair a relay” for a new one.</p>
  </section>
  <form v-if="claiming" class="card mb-6 space-y-4 p-4" @submit.prevent="saveClaim">
    <h2>Whose phone is “{{ claiming.peer.name || claiming.peer.peer_id }}”?</h2>
    <div v-if="store.phones.length"><label class="label" for="which">Phone</label>
      <select id="which" v-model="form.phone_id" class="field"><option value="">A new phone</option><option v-for="p in store.phones" :key="p.id" :value="p.id">{{ p.name }}</option></select>
    </div>
    <template v-if="!form.phone_id">
      <div><label class="label" for="pname">Name</label><input id="pname" v-model="form.name" class="field" required maxlength="64" /></div>
      <div><label class="label" for="pzone">Home time zone</label><select id="pzone" v-model="form.timezone" class="field"><option v-for="z in zones" :key="z">{{ z }}</option></select></div>
    </template>
    <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">Save</button><button type="button" class="btn" @click="claiming = null">Cancel</button></div>
  </form>
  <p v-if="store.loaded && !store.relays.length && !code" class="hint">No relays yet.</p>
  <ul class="space-y-3">
    <li v-for="relay in store.relays" :key="relay.id" class="card p-4">
      <div class="flex items-start gap-3">
        <div class="min-w-0 flex-1">
          <h2>{{ relay.name }}</h2>
          <p class="hint"><span :class="relay.online ? 'text-accent' : 'text-warn'">{{ relay.online ? 'Online' : 'Offline' }}</span>
            · {{ TYPES[relay.relay_type] ?? relay.relay_type }}{{ relay.firmware_version && ` ${relay.firmware_version}` }}
            <template v-if="!relay.online && relay.last_seen_at"> · last seen {{ ago(relay.last_seen_at, now) }}</template></p>
          <p v-if="relay.update" role="status" class="text-sm" :class="relay.update.state === 'failed' ? 'text-danger' : 'text-accent'">{{ updateText(relay) }}</p>
        </div>
        <label v-if="relay.can_update" class="btn cursor-pointer focus-within:outline-2">Update<input type="file" accept=".bin" class="sr-only" :aria-label="`Firmware file for ${relay.name}`" :disabled="busy" @change="update(relay, $event)" /></label>
        <button class="btn btn-danger" :disabled="busy" @click="revoke(relay)">Remove</button>
      </div>
      <p v-if="!relay.peers.length" class="hint mt-3">No phone has connected to this relay yet.</p>
      <ul v-else class="mt-3 divide-y divide-line border-t border-line">
        <li v-for="peer in relay.peers" :key="peer.peer_id" class="flex flex-wrap items-center gap-x-3 gap-y-2 pt-3 not-last:pb-3">
          <div class="min-w-40 flex-1 text-sm"><p class="font-medium">{{ phoneName(peer.phone_id) ?? (peer.name || peer.peer_id) }}</p><p class="text-soft">{{ peer.phone_id ? peerState(peer) : 'New phone. Its alerts are ignored until you claim it.' }}</p></div>
          <button v-if="peer.phone_id" class="btn" :disabled="busy" @click="change(() => link(relay, peer, null))">Unlink</button>
          <button v-else class="btn btn-main" :disabled="busy" @click="claim(relay, peer)">Claim</button>
        </li>
      </ul>
    </li>
  </ul>
  <section v-if="store.phones.length" class="mt-8">
    <h2 class="mb-2">Phones</h2>
    <ul class="card divide-y divide-line">
      <li v-for="phone in store.phones" :key="phone.id" class="flex flex-wrap items-center gap-3 px-4 py-3">
        <div class="min-w-32 flex-1"><p class="text-sm font-medium">{{ phone.name }}</p><p v-if="phone.traveling" class="text-sm text-warn">In another time zone right now. Using the phone's clock.</p></div>
        <select class="field !w-auto max-w-56" :value="phone.timezone" :aria-label="`Home time zone of ${phone.name}`" :disabled="busy" @change="setZone(phone, ($event.target as HTMLSelectElement).value)"><option v-for="z in zones" :key="z">{{ z }}</option></select>
        <button class="btn btn-danger" :disabled="busy" @click="removePhone(phone)">Remove</button>
      </li>
    </ul>
  </section>
</template>
