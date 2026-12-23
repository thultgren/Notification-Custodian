<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { call, now, store, useAction } from '../api'
import ProviderEditor from '../components/ProviderEditor.vue'
import { ago, describeDecision } from '../format'
import type { AiDecision, Me, Provider } from '../types'

const providers = ref<Provider[] | null>(null)
const decisions = ref<AiDecision[]>([])
const waiting = ref<AiDecision[]>([])
const usage = ref({ calls: 0, input_tokens: 0, output_tokens: 0 })
const editing = ref<Provider | 'new' | null>(null)
const { busy, error, run } = useAction()

async function load() {
  const all = await Promise.all([
    call<Provider[]>('GET', '/ai/providers'), call<AiDecision[]>('GET', '/ai/decisions?review=true'),
    call<AiDecision[]>('GET', '/ai/decisions'), call<typeof usage.value>('GET', '/ai/usage'),
  ])
  ;[providers.value, waiting.value, decisions.value, usage.value] = all
}
onMounted(() => run(load))
watch(() => store.alerts, () => { if (!busy.value) load().catch(() => {}) })

function answer(d: AiDecision, verdict: 'keep' | 'dismiss') {
  run(async () => {
    try { await call('POST', `/ai/decisions/${d.id}/verdict`, { verdict }) } finally { await load() }
  })
}
function remove(p: Provider) {
  if (confirm(`Remove ${p.name}? Its API key is deleted too.`)) run(async () => { await call('DELETE', `/ai/providers/${p.id}`); await load() })
}

const me = store.me!
const form = reactive({
  on: !!me.ai_catch_all, provider_id: me.ai_catch_all?.provider_id ?? '',
  instructions: me.ai_catch_all?.instructions ?? '', ttl_minutes: me.ai_catch_all?.ttl_minutes ?? 10080,
  ai_daily_limit: me.ai_daily_limit, words: me.redact_words.join(', '),
})
const saved = ref(false)
const settings = useAction()
async function save() {
  saved.value = false
  const { on, provider_id, instructions, ttl_minutes, ai_daily_limit, words } = form
  const redact_words = words.split(',').map((x) => x.trim()).filter(Boolean)
  const ai_catch_all = on ? { provider_id: provider_id || providers.value![0]!.id, instructions, ttl_minutes } : null
  saved.value = await settings.run(async () => { store.me = await call<Me>('PATCH', '/settings', { ai_catch_all, ai_daily_limit, redact_words }) })
}

const look = reactive({ alert_id: '', provider_id: '' })
interface Look { blocked: string; sent: Record<string, string> | null }
const seen = ref<Look | null>(null)
const looking = useAction()
const lookable = computed(() => store.alerts.filter((a) => a.title !== null))
watch(look, () => {
  seen.value = null
  const provider_id = look.provider_id || providers.value?.[0]?.id
  if (look.alert_id && provider_id) looking.run(async () => { seen.value = await call<Look>('POST', '/ai/try', { alert_id: look.alert_id, provider_id }) })
})
</script>

<template>
  <h1>AI</h1>
  <p class="hint mt-1 mb-6 max-w-prose">AI is optional. It can judge alerts that a fixed rule can't, and help you write rules. <RouterLink to="/privacy" class="font-medium text-accent underline">Privacy</RouterLink> decides which apps it may see.</p>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>

  <section v-if="waiting.length" class="mb-8">
    <h2>Needs your review</h2>
    <p class="hint mb-2">The AI wasn't sure, so these alerts stayed. Your answers also improve the rules it suggests.</p>
    <ul class="card divide-y divide-line">
      <li v-for="d in waiting" :key="d.id" class="px-4 py-3.5 sm:flex sm:items-end sm:gap-4">
        <div class="min-w-0 flex-1 break-words">
          <p class="text-sm text-soft"><span class="font-medium">{{ d.app_name || d.app_id }}</span> · {{ ago(d.at, now) }}<template v-if="!d.live"> · no longer on the phone</template></p>
          <p v-if="d.title" class="font-medium">{{ d.title }}</p>
          <p v-if="d.message" class="line-clamp-3 text-sm">{{ d.message }}</p>
          <p v-if="!d.title && !d.message" class="hint">The text wasn't stored.</p>
          <p class="mt-1 text-sm text-accent">The AI would {{ describeDecision(d) }}. {{ d.reason }}</p>
        </div>
        <div class="mt-2 flex shrink-0 gap-2 sm:mt-0">
          <button class="btn" :disabled="busy" @click="answer(d, 'keep')">Keep</button>
          <button class="btn" :disabled="busy" @click="answer(d, 'dismiss')">Dismiss</button>
        </div>
      </li>
    </ul>
  </section>

  <section class="mb-8">
    <div class="mb-2 flex items-center gap-3"><h2 class="flex-1">Providers</h2><button v-if="!editing" class="btn" :class="{ 'btn-main': providers && !providers.length }" @click="editing = 'new'">Add provider</button></div>
    <ProviderEditor v-if="editing" :key="editing === 'new' ? 'new' : editing.id" :provider="editing === 'new' ? null : editing" class="mb-3" @saved="editing = null; run(load)" @cancel="editing = null" />
    <p v-if="providers && !providers.length && !editing" class="hint">None yet. Use a model on your own computer with Ollama, or a cloud service with an API key.</p>
    <ul v-if="providers?.length" class="card divide-y divide-line">
      <li v-for="p in providers" :key="p.id" class="px-4 py-3.5 sm:flex sm:items-center sm:gap-4">
        <div class="min-w-0 flex-1">
          <p class="font-medium">{{ p.name }}</p>
          <p class="hint break-all">{{ p.model }} · {{ p.verified_local ? 'local' : 'cloud' }}</p>
          <p v-if="p.local && !p.verified_local" class="text-sm text-warn">You marked this as local, but its address isn't on your network or can't be found. It is treated as cloud.</p>
          <p v-if="p.key_lost" class="text-sm text-danger">The saved API key can't be read. Edit this provider and enter it again.</p>
        </div>
        <div class="mt-2 flex gap-2 sm:mt-0"><button class="btn" @click="editing = p">Edit</button><button class="btn btn-danger" :disabled="busy" @click="remove(p)">Remove</button></div>
      </li>
    </ul>
  </section>

  <template v-if="providers?.length">
    <form class="mb-8 max-w-lg space-y-6" @submit.prevent="save" @input="saved = false">
      <div>
        <label class="flex gap-3 text-sm"><input v-model="form.on" type="checkbox" class="mt-1 self-start accent-accent" /><span><strong class="font-medium">Ask AI about everything else</strong><br /><span class="text-soft">Alerts that no rule matches. To use AI for some apps only, make a rule with “Let AI decide”.</span></span></label>
        <div v-if="form.on" class="mt-3 space-y-3 pl-7">
          <div><label class="label" for="what">What should the AI do?</label><textarea id="what" v-model="form.instructions" class="field" rows="4" required maxlength="2000" placeholder="Dismiss promotions and reminders to open an app. Keep anything from a person, and anything about money, travel or deliveries." /></div>
          <div v-if="providers.length > 1"><label class="label" for="who">Provider</label><select id="who" v-model="form.provider_id" class="field"><option value="" hidden>{{ providers[0]!.name }}</option><option v-for="p in providers" :key="p.id" :value="p.id">{{ p.name }}</option></select></div>
        </div>
      </div>
      <div><label class="label" for="words">Words to hide from AI</label><input id="words" v-model="form.words" class="field" autocomplete="off" placeholder="names, streets, employers" />
        <p class="hint mt-1">Separate them with commas. Links, email addresses and long numbers are already hidden where redaction is on. Other names aren't.</p></div>
      <div><label class="label" for="limit">Questions per day, at most</label><input id="limit" v-model.number="form.ai_daily_limit" type="number" min="0" max="100000" required class="field !w-32" />
        <p class="hint mt-1">Today: {{ usage.calls }} questions, {{ (usage.input_tokens + usage.output_tokens).toLocaleString() }} tokens. Days follow UTC.</p></div>
      <p v-if="settings.error.value" role="alert" class="text-sm text-danger">{{ settings.error.value }}</p>
      <div class="flex items-center gap-3"><button class="btn btn-main" :disabled="settings.busy.value">Save</button><span v-if="saved" role="status" class="text-sm text-accent">Saved</span></div>
    </form>

    <section class="mb-8 max-w-lg">
      <h2>See what AI sees</h2>
      <p class="hint mb-2">Shows what would be sent about an alert, without sending it.</p>
      <div class="flex flex-wrap gap-2">
        <select v-model="look.alert_id" class="field !w-auto min-w-0 flex-1" aria-label="Alert"><option value="">Choose an alert</option><option v-for="a in lookable" :key="a.id" :value="a.id">{{ a.app_name || a.app_id }}: {{ a.title }}</option></select>
        <select v-if="providers.length > 1" v-model="look.provider_id" class="field !w-auto" aria-label="Provider"><option value="">{{ providers[0]!.name }}</option><option v-for="p in providers.slice(1)" :key="p.id" :value="p.id">{{ p.name }}</option></select>
      </div>
      <div aria-live="polite" class="mt-3 text-sm">
        <p v-if="looking.error.value" class="text-danger">{{ looking.error.value }}</p>
        <p v-else-if="seen?.blocked">Nothing. {{ seen.blocked }}.</p>
        <dl v-else-if="seen?.sent" class="card grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 p-4 break-words">
          <template v-for="(value, key) in seen.sent" :key="key"><template v-if="value"><dt class="text-soft">{{ key }}</dt><dd class="min-w-0">{{ value }}</dd></template></template>
        </dl>
      </div>
    </section>

    <section v-if="decisions.length">
      <h2 class="mb-2">Recent decisions</h2>
      <ul class="card divide-y divide-line">
        <li v-for="d in decisions" :key="d.id" class="px-4 py-3 text-sm">
          <p class="text-soft"><span class="font-medium">{{ d.app_name || d.app_id }}</span> · {{ ago(d.at, now) }} · {{ d.provider_name }}</p>
          <p class="break-words">{{ d.title }}</p>
          <p class="text-soft">AI: {{ describeDecision(d) }}. {{ d.reason }}<template v-if="d.verdict"> You chose to {{ d.verdict }} it.</template></p>
          <p v-if="!d.verdict && !d.needs_review" class="mt-1"><button class="py-1 font-medium text-accent underline" :disabled="busy" @click="answer(d, d.action === 'keep' ? 'dismiss' : 'keep')">Should have been {{ d.action === 'keep' ? 'dismissed' : 'kept' }}</button></p>
        </li>
      </ul>
    </section>
  </template>
</template>
