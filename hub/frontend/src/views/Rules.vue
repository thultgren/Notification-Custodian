<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { call, useAction } from '../api'
import RuleEditor from '../components/RuleEditor.vue'
import { blankRule, copy, describeRule } from '../format'
import type { Rule, RuleBody } from '../types'

const route = useRoute()
const router = useRouter()
const rules = ref<Rule[] | null>(null)
const editing = ref<(RuleBody & { id?: string }) | null>(null)
const { busy, error, run } = useAction()
const load = () => run(async () => { rules.value = await call<Rule[]>('GET', '/rules') })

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
  <header class="mb-1 flex items-center gap-3"><h1 class="flex-1">Rules</h1><button v-if="!editing" class="btn btn-main" @click="editing = blankRule()">New rule</button></header>
  <p class="hint mb-5">The first rule that matches decides what happens. Webhook rules always run too.</p>
  <p v-if="error" role="alert" class="mb-4 text-sm text-danger">{{ error }}</p>
  <RuleEditor v-if="editing" :key="editing.id ?? 'new'" :rule="editing" class="mb-6" @saved="editing = null; load()" @cancel="editing = null" />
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
        <button class="btn" @click="editing = copy(rule)">Edit</button>
        <button class="btn btn-danger" :disabled="busy" @click="remove(rule)">Delete</button>
      </div>
    </li>
  </ol>
</template>
