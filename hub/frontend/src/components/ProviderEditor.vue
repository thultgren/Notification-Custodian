<script setup lang="ts">
import { reactive, ref } from 'vue'
import { call, useAction } from '../api'
import type { Provider } from '../types'

const props = defineProps<{ provider: Provider | null }>()
const emit = defineEmits<{ saved: []; cancel: [] }>()

// "Local" and "openai" are the same API. They differ in the address and in who sees the text.
const SERVICES = {
  local: { name: 'On my own hardware (Ollama and others)', kind: 'openai', base_url: 'http://host.docker.internal:11434/v1' },
  anthropic: { name: 'Anthropic', kind: 'anthropic', base_url: '' },
  gemini: { name: 'Google Gemini', kind: 'gemini', base_url: '' },
  openai: { name: 'OpenAI', kind: 'openai', base_url: '' },
  other: { name: 'Another OpenAI-compatible service', kind: 'openai', base_url: '' },
} as const
type Service = keyof typeof SERVICES
const p = props.provider
const service = ref<Service>(!p ? 'local' : p.local ? 'local' : p.kind !== 'openai' ? p.kind : p.base_url ? 'other' : 'openai')
const form = reactive({ name: p?.name ?? '', base_url: p?.base_url ?? SERVICES.local.base_url, model: p?.model ?? '', api_key: '' })
const models = ref<string[]>([])
const { busy, error, run } = useAction()
const checked = ref('')

function changed() {
  form.base_url = SERVICES[service.value].base_url
  form.model = ''
  models.value = []
}
function body() {
  const choice = SERVICES[service.value]
  return {
    name: form.name || (service.value === 'local' || service.value === 'other' ? form.model : choice.name) || 'New provider', kind: choice.kind,
    base_url: form.base_url, model: form.model || 'unknown', local: service.value === 'local', api_key: form.api_key || null,
  }
}
const findModels = () => run(async () => {
  models.value = await call<string[]>('POST', `/ai/providers/models${p ? `?provider_id=${p.id}` : ''}`, body())
  if (!models.value.length) throw new Error('This provider has no models yet.')
})
let saved: Provider | null = p
async function save() {
  checked.value = ''
  const done = await run(async () => {
    saved = await call<Provider>(saved ? 'PUT' : 'POST', saved ? `/ai/providers/${saved.id}` : '/ai/providers', body())
    checked.value = 'Saved. Testing with a made-up alert…'
    await call('POST', `/ai/providers/${saved.id}/test`)
  })
  checked.value = done || !checked.value ? '' : 'The provider is saved, but the test failed. Change something and try again, or close this.'
  if (done) emit('saved')
}
const close = () => (saved === p ? emit('cancel') : emit('saved'))
</script>

<template>
  <form class="card space-y-4 p-4 sm:p-5" @submit.prevent="save">
    <div><label class="label" for="service">Service</label>
      <select id="service" v-model="service" class="field" @change="changed"><option v-for="(s, key) in SERVICES" :key="key" :value="key">{{ s.name }}</option></select></div>
    <div v-if="service === 'local' || service === 'other'"><label class="label" for="url">Address</label>
      <input id="url" v-model="form.base_url" type="url" required maxlength="500" class="field" placeholder="https://example.com/v1" autocomplete="off" />
      <p v-if="service === 'local'" class="hint mt-1">host.docker.internal is the computer that runs the hub's container. Use another computer's address if the model runs there. Alerts from “Local only” apps are sent here, so don't use this for a server that passes them on to a cloud service.</p></div>
    <div><label class="label" for="key">API key <span v-if="service === 'local'" class="font-normal text-soft">(if it needs one)</span></label>
      <input id="key" v-model="form.api_key" type="password" maxlength="500" class="field" autocomplete="off" :required="service !== 'local' && !p?.has_key" :placeholder="p?.has_key ? 'Leave empty to keep the saved key' : ''" />
      <p class="hint mt-1">Stored encrypted on this hub.<template v-if="service !== 'local'"> The service sees the alerts you let it judge and bills you for them.</template></p></div>
    <div><label class="label" for="model">Model</label>
      <div class="flex gap-2"><input id="model" v-model="form.model" list="models" required maxlength="200" class="field" autocapitalize="none" autocomplete="off" />
        <button type="button" class="btn shrink-0" :disabled="busy" @click="findModels">Find models</button></div>
      <datalist id="models"><option v-for="m in models" :key="m" :value="m" /></datalist>
      <p v-if="models.length" class="hint mt-1">Found {{ models.length }}. Pick one from the list in the box above.</p>
      <p v-else class="hint mt-1">Sorting alerts is easy work. A small, cheap model is usually enough.</p></div>
    <div><label class="label" for="pname">Name <span class="font-normal text-soft">(optional)</span></label><input id="pname" v-model="form.name" maxlength="64" class="field" /></div>
    <p v-if="error" role="alert" class="text-sm break-words text-danger">{{ error }}</p>
    <p v-if="checked" role="status" class="text-sm text-soft">{{ checked }}</p>
    <div class="flex gap-2"><button class="btn btn-main" :disabled="busy">Save and test</button><button type="button" class="btn" @click="close">Close</button></div>
  </form>
</template>
