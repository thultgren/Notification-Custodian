<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { call, useAction } from '../api'
import RuleEditor from '../components/RuleEditor.vue'
import { blankRule, copy, describeRule } from '../format'
import type { Provider, Rule, RuleBody, Suggestion } from '../types'

const route = useRoute()
const router = useRouter()
const rules = ref<Rule[] | null>(null)
const editing = ref<(RuleBody & { id?: string }) | null>(null)
const { busy, error, run } = useAction()
const first = ref(false)
const providers = ref<Provider[]>([])
const suggestions = ref<Suggestion[]>([])
const load = () => run(async () => {
  const all = await Promise.all([call<Rule[]>('GET', '/rules'), call<Provider[]>('GET', '/ai/providers'), call<Suggestion[]>('GET', '/ai/suggestions')])
  ;[rules.value, providers.value, suggestions.value] = all
})
function edit(rule: RuleBody & { id?: string }, atTop = false) {
  first.value = atTop
  editing.value = copy(rule)
}

const request = ref('')
const provider = ref('')
const problem = ref('')
const assistant = useAction()
const draft = () => assistant.run(async () => {
  problem.value = ''
  const provider_id = provider.value || providers.value[0]!.id
  const answer = await call<{ rule: RuleBody | null; problem: string }>('POST', '/ai/draft-rule', { provider_id, request: request.value })
  if (answer.rule) { edit(answer.rule, rules.value?.some((r) => r.action === 'ask_ai')); request.value = '' }
  else problem.value = answer.problem
})

onMounted(() => {
  load()
  if (typeof route.query.app === 'string') {
    const rule = blankRule()
    rule.name = `Old ${route.query.name} alerts`.slice(0, 100)
    rule.match.conditions = [{ field: 'app_id', op: 'equals', value: route.query.app, case_sensitive: false, negate: false }]
    editing.value = rule
    router.replace('/rules')
  }
})
const change = (work: () => Promise<unknown>) => run(async () => { await work(); rules.value = await call<Rule[]>('GET', '/rules') })
function move(index: number, by: number) {
  const ids = rules.value!.map((r) => r.id)
  ids.splice(index + by, 0, ...ids.splice(index, 1))
  change(() => call('PUT', '/rules/order', { ids }))
}
function toggle(rule: Rule) {
  const { id, ...body } = rule
  change(() => call('PUT', `/rules/${id}`, { ...body, enabled: !rule.enabled }))
}
function remove(rule: Rule) {
  if (confirm(`Delete the rule “${rule.name}”?`)) change(() => call('DELETE', `/rules/${rule.id}`))
}
</script>

<template>
  <header class="mb-1 flex items-center gap-3"><h1 class="flex-1">Rules</h1><button v-if="!editing" class="btn btn-main" @click="edit(blankRule())">New rule</button></header>
  <p class="hint mb-5">The first rule that matches decides what happens. Webhook rules always run too.</p>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <RuleEditor v-if="editing" :key="editing.id ?? 'new'" :rule="editing" :first="first" class="mb-6" @saved="editing = null; load()" @cancel="editing = null" />
  <form v-if="providers.length && !editing" class="mb-6" @submit.prevent="draft">
    <label class="label" for="request">Describe a rule in your own words</label>
    <div class="flex flex-wrap gap-2">
      <input id="request" v-model="request" class="field !w-auto min-w-56 flex-1" required minlength="3" maxlength="1000" placeholder="Remove Lose It! reminders after 12 hours" />
      <select v-if="providers.length > 1" v-model="provider" class="field !w-auto" aria-label="AI provider"><option value="">{{ providers[0]!.name }}</option><option v-for="p in providers.slice(1)" :key="p.id" :value="p.id">{{ p.name }}</option></select>
      <button class="btn" :disabled="assistant.busy.value">{{ assistant.busy.value ? 'Writing…' : 'Draft it' }}</button>
    </div>
    <p class="hint mt-1">Sends your words and the names of apps that may use this AI. You check the rule before it is saved.</p>
    <p v-if="problem || assistant.error.value" role="alert" class="mt-1 text-sm text-danger">{{ problem || assistant.error.value }}</p>
  </form>
  <section v-if="suggestions.length && !editing" class="mb-6">
    <h2>Replace AI with a fixed rule</h2>
    <p class="hint mb-2">These would have made the same choice as the AI, without asking it.</p>
    <ul class="card divide-y divide-line">
      <li v-for="s in suggestions" :key="s.rule.name" class="px-4 py-3.5 sm:flex sm:items-center sm:gap-4">
        <div class="min-w-0 flex-1"><p class="text-sm break-words">{{ describeRule(s.rule) }}</p>
          <p class="hint">Agrees with {{ s.agreed }} of the {{ s.matched }} decisions it matches. The AI made {{ s.total }} for this app.</p></div>
        <button class="btn mt-2 shrink-0 sm:mt-0" @click="edit(s.rule, true)">Review rule</button>
      </li>
    </ul>
  </section>
  <p v-if="rules && !rules.length && !editing" class="hint">No rules yet. Alerts stay on your phone until you add one.</p>
  <ol v-if="rules?.length" class="card divide-y divide-line">
    <li v-for="(rule, i) in rules" :key="rule.id" class="px-4 py-3.5 sm:flex sm:items-center sm:gap-4">
      <div class="min-w-0 flex-1" :class="{ 'opacity-50': !rule.enabled }">
        <p class="font-medium">{{ rule.name }} <span v-if="!rule.enabled" class="text-sm font-normal text-soft">off</span><span v-else-if="rule.dry_run" class="text-sm font-normal text-warn">dry run</span></p>
        <p class="hint break-words">{{ describeRule(rule) }}</p>
      </div>
      <div class="mt-2 flex shrink-0 gap-1.5 sm:mt-0">
        <button class="btn !px-3" :disabled="busy || i === 0" :aria-label="`Move ${rule.name} up`" @click="move(i, -1)">↑</button>
        <button class="btn !px-3" :disabled="busy || i === rules.length - 1" :aria-label="`Move ${rule.name} down`" @click="move(i, 1)">↓</button>
        <button class="btn" :disabled="busy" @click="toggle(rule)">{{ rule.enabled ? 'Turn off' : 'Turn on' }}</button>
        <button class="btn" @click="edit(rule)">Edit</button>
        <button class="btn btn-danger" :disabled="busy" @click="remove(rule)">Delete</button>
      </div>
    </li>
  </ol>
</template>
