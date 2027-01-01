import type { AgentDecision, AgentRun, AgentRunDetail, AgentSuggestion, Verdict } from "./model"

/* Test fixtures for the Talent pool tab: a run in any state, its detail, suggestions and verdicts. */

export const CAMPAIGN_ID = "11111111-1111-4111-8111-111111111111"
export const RUN_ID = "33333333-3333-4333-8333-333333333333"
export const OWNER_ID = "u0000000-0000-4000-8000-000000000001"
export const COLLEAGUE_ID = "u0000000-0000-4000-8000-000000000009"

export function runFixture(overrides: Partial<AgentRun> = {}): AgentRun {
  return {
    id: RUN_ID,
    campaign_id: CAMPAIGN_ID,
    kind: "rediscovery",
    status: "awaiting_approval",
    step: "wait",
    rounds: 1,
    candidates_checked: 6,
    suggestion_count: 2,
    model_calls: 9,
    input_tokens: 12_000,
    output_tokens: 2_000,
    embedding_tokens: 300,
    cost_usd: "0.0081",
    error_code: null,
    error_detail: null,
    retry_at: null,
    expires_at: "2027-01-11T09:00:00Z",
    cancel_requested_at: null,
    started_by_user_id: OWNER_ID,
    created_at: "2026-12-28T09:00:00Z",
    started_at: "2026-12-28T09:00:01Z",
    finished_at: null,
    ...overrides,
  }
}

export function verdict(overrides: Partial<Verdict> & Pick<Verdict, "requirement_id" | "requirement">): Verdict {
  return { must_have: true, verdict: "met", evidence: [], ...overrides }
}

export function suggestionFixture(overrides: Partial<AgentSuggestion> = {}): AgentSuggestion {
  return {
    id: "s-ana",
    rank: 1,
    status: "pending",
    person: {
      id: "p-ana",
      name: "Ana Lima",
      latest_role: "Payments Backend Engineer",
      identity_hidden: false,
    },
    met_count: 1,
    must_have_count: 2,
    must_have_score: 0.5,
    outreach_line: "You built payment ledgers in Go at Finch Pay.",
    application_id: null,
    applied_at: null,
    created_at: "2026-12-28T09:02:00Z",
    verdicts: [
      verdict({
        requirement_id: "m1",
        requirement: "Go",
        evidence: [
          {
            chunk_id: "c-1",
            label: "Experience · Finch Pay, 2019–2023",
            quote: "Built the payment ledger in Go",
            verbatim: true,
          },
        ],
      }),
      verdict({
        requirement_id: "m2",
        requirement: "Kubernetes",
        verdict: "missing",
      }),
      verdict({
        requirement_id: "n1",
        requirement: "Kafka",
        must_have: false,
        verdict: "unverified",
      }),
    ],
    ...overrides,
  }
}

export const BO = suggestionFixture({
  id: "s-bo",
  rank: 2,
  person: { id: "p-bo", name: "Bo Chen", latest_role: "Platform Engineer", identity_hidden: false },
  outreach_line: null,
  verdicts: [
    verdict({ requirement_id: "m1", requirement: "Go", verdict: "partial" }),
    verdict({ requirement_id: "m2", requirement: "Kubernetes" }),
  ],
})

export const BRIEF = {
  role: "Backend Engineer",
  must_haves: [
    { id: "m1", text: "Go", kind: "skill", searchable: true },
    { id: "m2", text: "Kubernetes", kind: "skill", searchable: true },
    {
      id: "m3",
      text: "Right to work in the UK",
      kind: "credential",
      searchable: false,
    },
  ],
  nice_to_haves: [{ id: "n1", text: "Kafka", kind: "skill", searchable: true }],
  seniority: "senior",
  min_years: 5,
  ignored: [{ text: "under 35", attribute: "age" }],
}

export const TEMPLATE = "Hi {first_name},\n\nWe're hiring a Backend Engineer.\n\nBest,\n{recruiter_name}"

export function decisionFixture(overrides: Partial<AgentDecision> = {}): AgentDecision {
  return {
    id: "d-1",
    suggestion_id: "s-ana",
    decision: "approve",
    message: null,
    evidence_opened: true,
    decided_by_user_id: OWNER_ID,
    decided_at: "2026-12-28T10:00:00Z",
    ...overrides,
  }
}

export function detailFixture(overrides: Partial<AgentRunDetail> = {}): AgentRunDetail {
  return {
    ...runFixture(),
    brief: BRIEF,
    queries: [{ round: 1, queries: [{ text: "payments backend Go", covers: ["m1"] }] }],
    outreach_template: TEMPLATE,
    suggestions: [suggestionFixture(), BO],
    decisions: [],
    steps: [],
    ...overrides,
  }
}
