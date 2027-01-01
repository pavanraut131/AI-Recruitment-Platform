import type { Schema } from "@/lib/api/client"

/* Home's test data: campaigns, queue rows and a whole `GET /home` and `GET /stats`. */

export type HomeData = Schema<"Home">
type Stats = Schema<"Stats">
type StageCounts = Schema<"StageCounts">

export const BACKEND = "c0000000-0000-4000-8000-000000000001"
export const DATA = "c0000000-0000-4000-8000-000000000002"
export const GENERAL = { id: "00000000-0000-4000-8000-00000000c001", name: "General" }

export function stages(overrides: Partial<StageCounts> = {}): StageCounts {
  return { unreviewed: 0, sourced: 0, screened: 0, phone_call: 0, technical: 0, offer: 0, hired: 0, rejected_manual: 0, ...overrides }
}

export function makeCampaign(overrides: Partial<Schema<"Campaign">> = {}): Schema<"Campaign"> {
  return {
    id: BACKEND,
    title: "Backend hire, Q1",
    role: "Backend Engineer",
    description: null,
    required_skills: ["Python"],
    status: "active",
    blind_review: false,
    client: GENERAL,
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-01T09:00:00Z",
    last_activity_at: "2026-11-17T09:00:00Z",
    counts: {
      resumes: 12,
      in_progress: 0,
      failed: 0,
      new_resumes_24h: 5,
      applications: 9,
      strong_matches: 4,
      by_stage: stages({ unreviewed: 5, sourced: 0, screened: 2, phone_call: 1, offer: 1 }),
    },
    ...overrides,
  }
}

export function makeItem(id: string, overrides: Partial<Schema<"ReviewItem">> = {}): Schema<"ReviewItem"> {
  return {
    id,
    campaign: { id: DATA, title: "Data team", status: "active" },
    client: GENERAL,
    person: { id: `person-${id}`, name: "Ada Lovelace", email: "ada@example.com", current_role: "Data lead at Finch Pay", identity_hidden: false },
    score: 91,
    category: "strong_match",
    pipeline_stage: null,
    created_at: "2026-11-18T08:00:00Z",
    summary: "All 3 must-haves; 7 years of Python",
    ...overrides,
  }
}

export const WEEK_DATES = ["2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18"]

export const NO_ATTENTION: HomeData["attention"] = {
  failed_resumes: [],
  stuck: [],
  offers_waiting: { count: 0, oldest: null },
  quiet_campaigns: [],
  pool_suggestions: [],
  flagged: [],
}

export function makeHome(overrides: Partial<HomeData> = {}): HomeData {
  return {
    active_campaigns: [
      makeCampaign(),
      makeCampaign({
        id: DATA,
        title: "Data team",
        role: "Data Engineer",
        counts: {
          resumes: 3,
          in_progress: 0,
          failed: 0,
          new_resumes_24h: 0,
          applications: 3,
          strong_matches: 1,
          by_stage: stages({ unreviewed: 2, rejected_manual: 1 }),
        },
      }),
    ],
    processing: { total: 0, items: [], last_processed_at: null },
    recent_strong_matches: [],
    ready_for_review: { total: 0, items: [] },
    attention: NO_ATTENTION,
    week: {
      days: WEEK_DATES.map((date) => ({ date, resumes: 0, strong_matches: 0 })),
      previous: { resumes: 0, strong_matches: 0 },
    },
    onboarding: { client: true, campaign: true, resume: true, teammate: true },
    ...overrides,
  }
}

export function makeStats({
  total = 2,
  active = 2,
  unreviewed = 7,
  applications = 12,
}: { total?: number; active?: number; unreviewed?: number; applications?: number } = {}): Stats {
  return {
    campaigns: { total, active, closed: total - active, archived: 0 },
    resumes: { total: 0, pending: 0, extracting: 0, processing: 0, done: 0, failed: 0, quota_exceeded: 0 },
    applications: {
      total: applications,
      by_category: { strong_match: 0, moderate_match: 0, weak_match: 0, low_match: 0 },
      by_stage: stages({ unreviewed }),
    },
    people: 0,
  }
}
