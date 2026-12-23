<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { call, store, useAction } from '../api'
import { ACTIONS, CATEGORIES, copy, DAYS, FIELDS, OPS } from '../format'
import type { Condition, Field, Provider, Rule, RuleBody } from '../types'

const props = defineProps<{ rule: RuleBody & { id?: string }; first?: boolean }>()
const emit = defineEmits<{ saved: []; cancel: [] }>()
const form = reactive(copy(props.rule))
const unit = ref(form.ttl_minutes && form.ttl_minutes % 1440 === 0 ? 1440 : form.ttl_minutes && form.ttl_minutes % 60 === 0 ? 60 : 1)
const amount = ref((form.ttl_minutes ?? 720) / unit.value)
const { busy, error, run } = useAction()
const providers = ref<Provider[] | null>(null)
onMounted(() => run(async () => {
  providers.value = await call<Provider[]>('GET', '/ai/providers')
  form.provider_id ??= providers.value[0]?.id ?? null
}))
interface TestResult { tested: number; matched: number; examples: { app_id: string; title: string | null; message: string | null }[] }
const result = ref<TestResult | null>(null)
const testError = ref('')

const isText = (field: Field) => field !== 'category' && field !== 'pre_existing'
function add() {
  form.match.conditions.push({ field: 'text', op: 'contains', value: '', case_sensitive: false, negate: false })
}
function fieldChanged(c: Condition) {
  if (isText(c.field)) { if (typeof c.value !== 'string') c.value = '' }
  else { c.op = 'equals'; c.value = c.field === 'category' ? 0 : true }
}
function toggleSchedule(on: boolean) {
  form.match.schedule = on ? { days: [], start: '22:00', end: '07:00' } : null
}

let timer: ReturnType<typeof setTimeout> | undefined
let latest = 0
watch(() => [form.match, form.phone_id], () => {
  clearTimeout(timer)
  timer = setTimeout(async () => {
    const mine = ++latest
    if (form.match.conditions.some((c) => c.value === '')) { result.value = null; testError.value = ''; return }
    try {
      const answer = await call<TestResult>('POST', '/rules/test', { match: form.match, phone_id: form.phone_id })
      if (mine === latest) { result.value = answer; testError.value = '' }
    } catch (e) { if (mine === latest) { result.value = null; testError.value = (e as Error).message } }
  }, 300)
}, { deep: true, immediate: true })

async function save() {
  const { id, ...body } = form
  const ai = form.action === 'ask_ai'
  body.ttl_minutes = form.action === 'dismiss_after_ttl' || ai ? Math.round(amount.value * unit.value) : null
  body.webhook_url = form.action === 'escalate_webhook' ? form.webhook_url : null
  body.provider_id = ai ? form.provider_id : null
  body.instructions = ai ? form.instructions : null
  if (await run(() => call<Rule>(id ? 'PUT' : 'POST', id ? `/rules/${id}` : `/rules?first=${!!props.first}`, body))) emit('saved')
}
</script>

<template>
  <form class="card space-y-5 p-4 sm:p-5" @submit.prevent="save">
    <div>
      <label class="label" for="name">Name</label>
      <input id="name" v-model="form.name" class="field" required maxlength="100" placeholder="Old dinner reminders" />
    </div>
    <fieldset>
      <legend class="label">When an alert matches</legend>
      <div class="space-y-2">
        <div v-for="(c, i) in form.match.conditions" :key="i" class="rounded-md border border-line p-3">
          <div class="grid gap-2 sm:grid-cols-[10rem_9rem_1fr]">
            <select v-model="c.field" class="field" :aria-label="`Condition ${i + 1} field`" @change="fieldChanged(c)">
              <option v-for="(name, key) in FIELDS" :key="key" :value="key">{{ name }}</option>
            </select>
            <select v-if="isText(c.field)" v-model="c.op" class="field" :aria-label="`Condition ${i + 1} comparison`">
              <option v-for="(name, key) in OPS" :key="key" :value="key">{{ name }}</option>
            </select>
            <span v-else class="hidden sm:block" />
            <input v-if="isText(c.field)" v-model="c.value" class="field" :class="{ 'font-mono': c.op === 'regex' }" required maxlength="1000"
              :aria-label="`Condition ${i + 1} value`" autocapitalize="none" autocomplete="off" />
            <select v-else-if="c.field === 'category'" v-model="c.value" class="field" :aria-label="`Condition ${i + 1} value`">
              <option v-for="(name, n) in CATEGORIES" :key="n" :value="n">{{ name }}</option>
            </select>
            <select v-else v-model="c.value" class="field" :aria-label="`Condition ${i + 1} value`"><option :value="true">Yes</option><option :value="false">No</option></select>
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-sm">
            <label class="flex items-center gap-2"><input v-model="c.negate" type="checkbox" class="accent-accent" /> Not</label>
            <label v-if="isText(c.field)" class="flex items-center gap-2"><input v-model="c.case_sensitive" type="checkbox" class="accent-accent" /> Match case</label>
            <button type="button" class="ml-auto py-1 text-danger" @click="form.match.conditions.splice(i, 1)">Remove</button>
          </div>
        </div>
      </div>
      <p v-if="!form.match.conditions.length" class="hint mb-2">No conditions, so this matches every alert.</p>
      <div class="mt-2 flex flex-wrap items-center gap-3">
        <button type="button" class="btn" @click="add">Add condition</button>
        <select v-if="form.match.conditions.length > 1" v-model="form.match.mode" class="field !w-auto" aria-label="How to combine conditions">
          <option value="all">All must match</option><option value="any">Any may match</option>
        </select>
      </div>
    </fieldset>
    <div>
      <label class="flex items-center gap-2 text-sm">
        <input type="checkbox" class="accent-accent" :checked="!!form.match.schedule" @change="toggleSchedule(($event.target as HTMLInputElement).checked)" />
        Only alerts that arrive at certain times
      </label>
      <div v-if="form.match.schedule" class="mt-3 space-y-3">
        <div class="flex flex-wrap items-center gap-2 text-sm">
          <input v-model="form.match.schedule.start" type="time" required class="field !w-auto" aria-label="From" /> to
          <input v-model="form.match.schedule.end" type="time" required class="field !w-auto" aria-label="To" />
        </div>
        <div class="flex flex-wrap gap-x-4 gap-y-2 text-sm">
          <label v-for="(day, n) in DAYS" :key="n" class="flex items-center gap-1.5"><input v-model="form.match.schedule.days" type="checkbox" :value="n" class="accent-accent" />{{ day }}</label>
        </div>
        <p class="hint">No days selected means every day. Uses the phone's time zone.</p>
      </div>
    </div>
    <div v-if="store.phones.length > 1">
      <label class="label" for="phone">Phone</label>
      <select id="phone" v-model="form.phone_id" class="field"><option :value="null">All phones</option><option v-for="p in store.phones" :key="p.id" :value="p.id">{{ p.name }}</option></select>
    </div>
    <div>
      <label class="label" for="action">Then</label>
      <div class="flex flex-wrap items-center gap-2">
        <select id="action" v-model="form.action" class="field sm:!w-auto"><option v-for="(name, key) in ACTIONS" :key="key" :value="key">{{ name }}</option></select>
        <template v-if="form.action === 'dismiss_after_ttl'">
          <input v-model.number="amount" type="number" min="1" step="1" required class="field !w-24" aria-label="Amount of time" />
          <select v-model="unit" class="field !w-auto" aria-label="Unit of time"><option :value="1">minutes</option><option :value="60">hours</option><option :value="1440">days</option></select>
        </template>
      </div>
      <input v-if="form.action === 'escalate_webhook'" v-model="form.webhook_url" type="url" required class="field mt-2" placeholder="https://…" aria-label="Webhook address" />
      <p v-if="form.action === 'ask_ai' && providers && !providers.length" class="mt-2 text-sm text-warn"><RouterLink to="/ai" class="font-medium underline">Add an AI provider</RouterLink> first.</p>
      <div v-else-if="form.action === 'ask_ai'" class="mt-3 space-y-3">
        <div><label class="label" for="instructions">What should the AI do?</label>
          <textarea id="instructions" v-model="form.instructions" class="field" rows="3" required maxlength="2000" placeholder="Dismiss promotions. Keep anything about an order or a delivery." /></div>
        <div v-if="(providers?.length ?? 0) > 1"><label class="label" for="provider">Provider</label>
          <select id="provider" v-model="form.provider_id" class="field"><option v-for="p in providers" :key="p.id" :value="p.id">{{ p.name }}</option></select></div>
        <div class="flex flex-wrap items-center gap-2 text-sm">Wait at most
          <input v-model.number="amount" type="number" min="1" step="1" required class="field !w-24" aria-label="Longest time" />
          <select v-model="unit" class="field !w-auto" aria-label="Unit of time"><option :value="1">minutes</option><option :value="60">hours</option><option :value="1440">days</option></select>
          when the AI sets a timer</div>
        <p class="hint">If the AI is less than 85% sure, the alert stays and waits for your review. Each app's privacy settings decide what the AI may see.</p>
      </div>
      <p v-if="form.action === 'dismiss_after_ttl'" class="hint mt-1">Counted from when the alert reached the phone.</p>
      <p v-if="form.action === 'archive_to_digest' && !store.me?.history_enabled" class="mt-1 text-sm text-warn">This needs history, which is off in Settings.</p>
      <p v-if="form.action === 'escalate_webhook'" class="hint mt-1">Text is included only if the app's storage setting is full.</p>
    </div>
    <div class="space-y-2 text-sm">
      <label class="flex items-center gap-2"><input v-model="form.enabled" type="checkbox" class="accent-accent" /> Rule is on</label>
      <label class="flex items-center gap-2"><input v-model="form.dry_run" type="checkbox" class="accent-accent" /> Dry run: only show what it would do</label>
      <label class="flex items-center gap-2"><input v-model="form.stop_processing" type="checkbox" class="accent-accent" /> Don't check any later rules after this one</label>
    </div>
    <div class="border-t border-line pt-4 text-sm" aria-live="polite">
      <p v-if="testError" class="text-danger">{{ testError }}</p>
      <template v-else-if="result">
        <p><strong class="font-medium">Matches {{ result.matched }} of {{ result.tested }}</strong> <span class="text-soft">current and past alerts</span></p>
        <ul v-if="result.examples.length" class="mt-1 text-soft"><li v-for="(x, i) in result.examples.slice(0, 5)" :key="i" class="truncate">{{ x.title ?? x.app_id }}<template v-if="x.message">: {{ x.message }}</template></li></ul>
      </template>
      <p v-else class="text-soft">Fill in every condition to test the rule.</p>
    </div>
    <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
    <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">Save rule</button><button type="button" class="btn" @click="emit('cancel')">Cancel</button></div>
  </form>
</template>
