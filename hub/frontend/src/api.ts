import { reactive, ref } from 'vue'
import type { Alert, Me, Phone, Relay } from './types'

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

export const store = reactive({
  ready: false,
  needsSetup: false,
  needsSetupCode: false,
  me: null as Me | null,
  alerts: [] as Alert[],
  relays: [] as Relay[],
  phones: [] as Phone[],
  loaded: false,
  live: false,
})
/** The current time, for countdowns. */
export const now = ref(Date.now())
setInterval(() => { now.value = Date.now() }, 10_000)

export async function call<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  const raw = body instanceof Blob
  if (body !== undefined) headers['Content-Type'] = raw ? 'application/octet-stream' : 'application/json'
  if (store.me) headers['X-CSRF-Token'] = store.me.csrf_token
  let response: Response
  try {
    response = await fetch(`/api${path}`, { method, headers, body: raw ? body : body === undefined ? undefined : JSON.stringify(body) })
  } catch {
    throw new ApiError(0, "Can't reach the hub. Check your connection.")
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    if (response.status === 401 && store.me) signedOut()
    throw new ApiError(response.status, data?.detail ?? `The hub answered with error ${response.status}.`)
  }
  return (response.status === 204 ? undefined : await response.json()) as T
}

let source: EventSource | null = null

export async function refresh(): Promise<void> {
  if (!store.me) return
  const [alerts, relays, phones] = await Promise.all([
    call<Alert[]>('GET', '/alerts'), call<Relay[]>('GET', '/relays'), call<Phone[]>('GET', '/phones'),
  ])
  Object.assign(store, { alerts, relays, phones, loaded: true })
  now.value = Date.now()
}

export function signedIn(me: Me): void {
  store.me = me
  store.needsSetup = false
  source?.close()
  source = new EventSource('/api/events')
  source.addEventListener('changed', () => { store.live = true; refresh().catch(() => {}) })
  source.onerror = () => {
    store.live = false
    // The browser retries by itself, except when the session has ended.
    call('GET', '/me').catch(() => {})
  }
}

export function signedOut(): void {
  source?.close()
  source = null
  Object.assign(store, { me: null, alerts: [], relays: [], phones: [], loaded: false, live: false })
}

export async function start(): Promise<void> {
  const status = await call<{ needs_setup: boolean; needs_setup_code: boolean }>('GET', '/status')
  store.needsSetup = status.needs_setup
  store.needsSetupCode = status.needs_setup_code
  if (!status.needs_setup) {
    try { signedIn(await call<Me>('GET', '/me')) } catch (e) { if ((e as ApiError).status !== 401) throw e }
  }
  store.ready = true
}

/** Runs one action at a time and keeps its error for the page to show. */
export function useAction() {
  const busy = ref(false)
  const error = ref('')
  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy.value) return false
    busy.value = true
    error.value = ''
    try {
      await work()
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : String(e)
      return false
    } finally { busy.value = false }
  }
  return { busy, error, run }
}

export const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
export const zones: string[] = Array.from(new Set([...Intl.supportedValuesOf('timeZone'), 'UTC', browserZone])).sort()
