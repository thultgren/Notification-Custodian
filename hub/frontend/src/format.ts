import type { Match, RuleBody } from './types'

export const CATEGORIES = [
  'Other', 'Incoming call', 'Missed call', 'Voicemail', 'Social', 'Schedule', 'Email', 'News',
  'Health and fitness', 'Business and finance', 'Location', 'Entertainment',
]
export const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
export const ACTIONS = {
  dismiss_after_ttl: 'Dismiss after a time',
  dismiss_now: 'Dismiss right away',
  archive_to_digest: 'Dismiss and save to digest',
  keep: 'Keep',
  escalate_webhook: 'Send to a webhook',
} as const
export const FIELDS = {
  app_id: 'App ID', app_name: 'App name', text: 'Any text', title: 'Title', subtitle: 'Subtitle',
  message: 'Message', category: 'Category', pre_existing: 'Was already on the phone',
} as const
export const OPS = { equals: 'is', contains: 'contains', starts_with: 'starts with', regex: 'matches regex' } as const

/** The two largest units, such as "3 h 20 min". */
export function duration(minutes: number): string {
  const total = Math.max(0, Math.round(minutes))
  const parts: [number, string][] = [
    [Math.floor(total / 1440), 'd'], [Math.floor((total % 1440) / 60), 'h'], [total % 60, 'min'],
  ]
  const start = parts.findIndex(([n]) => n > 0)
  if (start < 0) return 'under 1 min'
  return parts.slice(start, start + 2).filter(([n]) => n > 0).map(([n, unit]) => `${n} ${unit}`).join(' ')
}

export function ago(iso: string, now: number): string {
  const minutes = (now - Date.parse(iso)) / 60_000
  return minutes < 1 ? 'just now' : `${duration(minutes)} ago`
}

export function until(iso: string, now: number): string {
  const minutes = (Date.parse(iso) - now) / 60_000
  return minutes <= 0 ? 'now' : `in ${duration(minutes)}`
}

function describeMatch(match: Match): string {
  const parts = match.conditions.map((c) => {
    if (c.field === 'pre_existing') return c.value === c.negate ? 'is new' : 'was already on the phone'
    const value = c.field === 'category' ? CATEGORIES[Number(c.value)] ?? c.value : `“${c.value}”`
    return `${FIELDS[c.field].replace(/^[A-Z](?=[a-z])/, (x) => x.toLowerCase())} ${c.negate ? 'not: ' : ''}${OPS[c.op]} ${value}`
  })
  const text = parts.length ? `If ${parts.join(match.mode === 'all' ? ' and ' : ' or ')}` : 'Every alert'
  if (!match.schedule) return text
  const { days, start, end } = match.schedule
  const when = days.length ? days.map((d) => DAYS[d]).join(', ') : 'every day'
  return `${text}, ${when} ${start === end ? 'all day' : `${start.slice(0, 5)}–${end.slice(0, 5)}`}`
}

export function describeRule(rule: RuleBody): string {
  const action = rule.action === 'dismiss_after_ttl' ? `dismiss after ${duration(rule.ttl_minutes ?? 0)}`
    : ACTIONS[rule.action].toLowerCase()
  return `${describeMatch(rule.match)}: ${action}`
}

export function blankRule(): RuleBody {
  return {
    name: '', enabled: true, dry_run: false, phone_id: null, action: 'dismiss_after_ttl', ttl_minutes: 720,
    webhook_url: null, stop_processing: false, match: { mode: 'all', conditions: [], schedule: null },
  }
}

/** structuredClone can't copy Vue's reactive objects. */
export function copy<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}
