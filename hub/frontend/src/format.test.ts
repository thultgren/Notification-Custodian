import { describe, expect, it } from 'vitest'
import { ago, blankRule, describeDecision, describeRule, duration, plan, until } from './format'
import type { Alert } from './types'

describe('time', () => {
  it('shows the two largest units', () => {
    expect([0, 1, 59, 60, 200, 1440, 1500, 2885].map(duration)).toEqual([
      'under 1 min', '1 min', '59 min', '1 h', '3 h 20 min', '1 d', '1 d 1 h', '2 d',
    ])
  })
  it('is relative to now', () => {
    const now = Date.parse('2026-12-23T12:00:00Z')
    expect(ago('2026-12-23T11:59:40Z', now)).toBe('just now')
    expect(ago('2026-12-23T10:00:00Z', now)).toBe('2 h ago')
    expect(until('2026-12-23T12:30:00Z', now)).toBe('in 30 min')
    expect(until('2026-12-23T11:00:00Z', now)).toBe('now')
  })
})

describe('describeRule', () => {
  it('reads as a sentence', () => {
    const rule = blankRule()
    expect(describeRule(rule)).toBe('Every alert: dismiss after 12 h')
    rule.match.conditions = [
      { field: 'app_id', op: 'equals', value: 'com.espn', case_sensitive: false, negate: false },
      { field: 'category', op: 'equals', value: 7, case_sensitive: false, negate: false },
    ]
    rule.match.schedule = { days: [5, 6], start: '22:00:00', end: '07:00:00' }
    rule.action = 'keep'
    expect(describeRule(rule)).toBe('If app ID is “com.espn” and category is News, Sat, Sun 22:00–07:00: keep')
  })
  it('understands negated yes/no conditions', () => {
    const rule = blankRule()
    rule.match.conditions = [{ field: 'pre_existing', op: 'equals', value: true, case_sensitive: false, negate: true }]
    expect(describeRule(rule)).toContain('is new')
  })
})

describe('AI', () => {
  const alert = (decision: object, status = 'active') => ({
    status, dry_run_logged: false,
    decision: { action: 'keep', rule_id: 'r', rule_name: 'Tidy', expires_at: null, dry_run: false, reason: '', ai: null, ...decision },
  }) as Alert
  it('explains each state', () => {
    expect(plan(alert({ ai: 'asking', reason: 'Asking the AI' }), 0)).toBe('Asking the AI…')
    expect(plan(alert({ ai: 'failed', reason: "Can't reach the provider" }), 0)).toContain('no answer')
    expect(plan(alert({ ai: 'answered', reason: 'From a person.' }), 0)).toBe('Kept by “Tidy”. From a person.')
    expect(plan(alert({ reason: 'Not allowed' }), 0)).toBe('“Tidy” did nothing: Not allowed')
  })
  it('describes a decision', () => {
    expect(describeDecision({ action: 'set_ttl', ttl_minutes: 90, confidence: 0.6 })).toBe('dismiss it after 1 h 30 min, 60% sure')
  })
})
