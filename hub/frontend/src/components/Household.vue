<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { call, store, useAction } from '../api'

interface Member { id: string; username: string; role: string; two_step: boolean; phones: number; relays: number }
const members = ref<Member[]>([])
const code = ref<{ code: string; text: string } | null>(null)
const { busy, error, run } = useAction()
const load = async () => { members.value = await call<Member[]>('GET', '/household') }
onMounted(() => run(load))

const invite = () => run(async () => {
  const { code: value } = await call<{ code: string }>('POST', '/household/invites')
  code.value = { code: value, text: 'They open this hub, choose “I was invited” and enter this code. It works once, for 2 days.' }
})
const reset = (m: Member) => run(async () => {
  const { code: value } = await call<{ code: string }>('POST', `/household/${m.id}/reset`)
  code.value = { code: value, text: `On the sign-in page, ${m.username} chooses “I have a code for a new password”. It works once, for an hour, and turns off their two-step sign-in.` }
})
function remove(m: Member) {
  if (confirm(`Remove ${m.username}? Their rules, history, phones and relays are deleted from this hub.`))
    run(async () => { await call('DELETE', `/household/${m.id}`); await load() })
}
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
</script>

<template>
  <section class="mt-10 max-w-lg border-t border-line pt-6">
    <div class="flex items-center gap-3"><h2 class="flex-1">People</h2><button class="btn" :disabled="busy" @click="invite">Invite someone</button></div>
    <p class="hint mt-1 mb-3">Everyone has their own phones, rules and privacy settings. The app never shows one person's alerts to another, but whoever runs the hub's computer could read what it stores.</p>
    <p v-if="error" role="alert" class="mb-3 text-sm text-danger">{{ error }}</p>
    <div v-if="code" class="card mb-3 p-4"><p class="font-mono text-2xl tracking-wider select-all">{{ code.code }}</p><p class="mt-1 text-sm">{{ code.text }}</p></div>
    <ul class="card divide-y divide-line">
      <li v-for="m in members" :key="m.id" class="flex flex-wrap items-center gap-2 px-4 py-3">
        <div class="min-w-32 flex-1"><p class="text-sm font-medium">{{ m.username }}<template v-if="m.username === store.me?.username"> (you)</template></p>
          <p class="hint">{{ plural(m.phones, 'phone') }}, {{ plural(m.relays, 'relay') }}{{ m.two_step ? ', two-step sign-in' : '' }}</p></div>
        <template v-if="m.username !== store.me?.username"><button class="btn" :disabled="busy" @click="reset(m)">Reset password</button><button class="btn btn-danger" :disabled="busy" @click="remove(m)">Remove</button></template>
      </li>
    </ul>
  </section>
</template>
