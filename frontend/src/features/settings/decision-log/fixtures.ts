import type { DecisionLog, DecisionLogEntry, DisagreementWindow } from "./describe"

/* The decision log's fixtures: one candidate's entries and the summary. */

export const APPLICATION = {
  id: "a0000000-0000-4000-8000-000000000001",
  campaign: { id: "c0000000-0000-4000-8000-000000000001", title: "Backend Engineer", status: "active" as const },
  person: {
    id: "p0000000-0000-4000-8000-000000000001",
    name: "Ada Lovelace",
    email: "ada@example.com",
    current_role: null,
    identity_hidden: false,
  },
}

let sequence = 0

export function entryFixture(overrides: Partial<DecisionLogEntry> = {}): DecisionLogEntry {
  sequence += 1
  return {
    id: `event:${sequence}`,
    kind: "stage_changed",
    occurred_at: "2026-12-30T09:35:00Z",
    application: APPLICATION,
    actor: { id: "u0000000-0000-4000-8000-000000000001", name: "Ana Recruiter" },
    from_value: "screened",
    to_value: "phone_call",
    ai_category: "strong_match",
    decision: true,
    against_ai: false,
    reason: null,
    note: null,
    must_haves: [],
    brief_version: null,
    flags: [],
    agent_run_id: null,
    assessment: null,
    ...overrides,
  }
}

export function scoreFixture(overrides: Partial<DecisionLogEntry> = {}): DecisionLogEntry {
  sequence += 1
  const id = `s0000000-0000-4000-8000-${String(sequence).padStart(12, "0")}`
  return entryFixture({
    id: `score:${id}`,
    kind: "score",
    actor: null,
    from_value: null,
    to_value: null,
    ai_category: null,
    decision: false,
    assessment: {
      id,
      score: 81.4,
      category: "strong_match",
      must_score: 1,
      nice_score: 0,
      years_score: 1,
      years_of_experience: 6,
      min_years: 3,
      requirements: [
        {
          id: "m1",
          text: "Python",
          kind: "skill",
          must_have: true,
          verdict: "met",
          evidence: [
            { quote: "Built payment APIs in Python.", label: "Experience · Finch Pay", section: "experience" },
          ],
        },
        { id: "n1", text: "Kafka", kind: "skill", must_have: false, verdict: "missing", evidence: [] },
      ],
      quotes: 3,
      quotes_dropped: 1,
      brief_version: 2,
      stale: false,
      model: "gemini-2.5-flash",
      prompt_version: "assess_candidate/1",
      created_at: "2026-12-30T09:00:00Z",
      input_tokens: 1200,
      output_tokens: 345,
    },
    ...overrides,
  })
}

export function windowFixture(overrides: Partial<DisagreementWindow> = {}): DisagreementWindow {
  return {
    since: "2026-12-01T00:00:00Z",
    until: "2026-12-31T00:00:00Z",
    decisions: 8,
    disagreements: 2,
    share: 0.25,
    ...overrides,
  }
}

export function logFixture(items: DecisionLogEntry[], overrides: Partial<DecisionLog> = {}): DecisionLog {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 50,
    disagreement: {
      current: windowFixture(),
      previous: windowFixture({ decisions: 0, disagreements: 0, share: null }),
    },
    ...overrides,
  }
}
