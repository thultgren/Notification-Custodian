export interface Me {
  username: string
  role: string
  timezone: string
  history_enabled: boolean
  history_retention_days: number | null
  global_dry_run: boolean
  dismiss_labels: string[]
  ai_catch_all: CatchAll | null
  ai_daily_limit: number
  mqtt_enabled: boolean
  mqtt_available: boolean
  redact_words: string[]
  csrf_token: string
  version: string
}

export interface Alert {
  id: string
  phone_id: string
  phone_name: string
  app_id: string
  app_name: string
  title: string | null
  subtitle: string | null
  message: string | null
  category: number
  created_at: string
  status: 'active' | 'dismissing'
  reachable: boolean
  last_error: string
  dismiss_block: string
  dry_run_logged: boolean
  decision: {
    action: string
    rule_id: string | null
    rule_name: string | null
    expires_at: string | null
    dry_run: boolean
    reason: string
    ai: 'asking' | 'answered' | 'failed' | null
  }
}

export interface CatchAll { provider_id: string; instructions: string; ttl_minutes: number }

export interface Provider {
  id: string
  name: string
  kind: 'openai' | 'anthropic' | 'gemini'
  base_url: string
  model: string
  local: boolean
  has_key: boolean
  key_lost: boolean
  verified_local: boolean
}

export interface AiDecision {
  id: string
  alert_id: string
  app_id: string
  app_name: string
  rule_name: string
  provider_name: string
  model: string
  action: 'keep' | 'dismiss_now' | 'set_ttl' | 'archive_to_digest'
  ttl_minutes: number | null
  confidence: number
  reason: string | null
  needs_review: boolean
  verdict: 'keep' | 'dismiss' | null
  at: string
  live: boolean
  title: string | null
  message: string | null
}

export interface Suggestion { rule: RuleBody; matched: number; agreed: number; total: number }

export type Field =
  | 'app_id' | 'app_name' | 'title' | 'subtitle' | 'message' | 'text' | 'category' | 'pre_existing'
export type Op = 'equals' | 'contains' | 'starts_with' | 'regex'

export interface Condition {
  field: Field
  op: Op
  value: string | number | boolean
  case_sensitive: boolean
  negate: boolean
}

export interface Match {
  mode: 'all' | 'any'
  conditions: Condition[]
  schedule: { days: number[]; start: string; end: string } | null
}

export type Action = 'dismiss_now' | 'dismiss_after_ttl' | 'keep' | 'archive_to_digest' | 'escalate_webhook' | 'ask_ai'

export interface RuleBody {
  name: string
  enabled: boolean
  dry_run: boolean
  phone_id: string | null
  match: Match
  action: Action
  ttl_minutes: number | null
  webhook_url: string | null
  provider_id: string | null
  instructions: string | null
  stop_processing: boolean
}
export interface Rule extends RuleBody { id: string }

export interface Phone {
  id: string
  name: string
  timezone: string
  offset_minutes: number | null
  traveling: boolean
}

export interface Relay {
  id: string
  name: string
  relay_type: string
  firmware_version: string
  online: boolean
  last_seen_at: string | null
  latency_ms: number | null
  can_update: boolean
  update: { state: 'sending' | 'restarting' | 'done' | 'failed'; detail: string; version: string } | null
  peers: {
    peer_id: string
    name: string
    phone_id: string | null
    connected: boolean
    rssi: number | null
    last_seen_at: string
    snapshot: 'running' | 'complete' | 'incomplete' | null
  }[]
}

export const SETTINGS = ['storage', 'ai', 'redaction', 'automatic_dismissal'] as const
export type Setting = (typeof SETTINGS)[number]

export interface Policy extends Record<Setting, string | null> {
  id: string
  scope: 'app' | 'pattern' | 'category' | 'default'
  key: string
  from_preset: boolean
}

export interface HistoryEntry {
  id: string
  app_id: string
  app_name: string
  title: string | null
  subtitle: string | null
  message: string | null
  created_at: string
  resolved_at: string | null
  resolution: string | null
  digest: boolean
  dry_run: boolean
  rule_name: string | null
}
