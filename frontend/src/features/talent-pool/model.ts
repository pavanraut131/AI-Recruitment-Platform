import type { AgentRunEvent } from "@/lib/api/campaign-events"
import type { Schema } from "@/lib/api/client"

/*
 * The Talent pool tab's logic (EPIC-06-08 §4.2, E8-06), apart from React:
 * which state a run puts the tab in, the steps of a running search, the brief
 * as the agent understood it, a suggestion's verdicts in reading order, and
 * the outreach message as it is copied for one person.
 */

export type AgentRun = Schema<"AgentRun">
export type AgentRunDetail = Schema<"AgentRunDetail">
export type AgentRunStatus = Schema<"AgentRunStatus">
export type AgentSuggestion = Schema<"AgentSuggestion">
export type AgentDecision = Schema<"AgentDecision">
export type Verdict = Schema<"Verdict">
export type VerdictKind = Schema<"VerdictKind">
export type SuggestionStatus = Schema<"SuggestionStatus">

/** The search rounds a run may do (spec §7.7): "round 1 of up to 3". */
export const MAX_ROUNDS = 3

/** Statuses while a run is active: one per campaign, and a new search is not offered. */
export const ACTIVE_STATUSES: ReadonlySet<AgentRunStatus> = new Set([
  "queued",
  "running",
  "waiting_quota",
  "awaiting_approval",
  "applying",
])

/**
 * Statuses in which the worker moves the run on by itself: the tab polls
 * them as a fallback to the event stream. A run waiting for decisions only
 * changes when someone decides.
 */
export const MOVING_STATUSES: ReadonlySet<AgentRunStatus> = new Set(["queued", "running", "waiting_quota", "applying"])

/** How often a moving run is refetched, whether or not its events arrive. */
export const POLL_MS = 5_000

/** What the tab shows (spec §4.2's states; E8-06). */
export type TabState =
  | "never_run"
  | "queued"
  | "running"
  | "waiting_quota"
  | "deciding"
  | "completed"
  | "no_matches"
  | "failed"
  | "cancelled"
  | "expired"

/** The tab's state for the campaign's newest run (`undefined`: no run yet). */
export function tabState(run: Pick<AgentRun, "status" | "suggestion_count"> | undefined): TabState {
  if (!run) return "never_run"
  switch (run.status) {
    case "awaiting_approval":
    case "applying":
      return "deciding"
    case "completed":
      return run.suggestion_count === 0 ? "no_matches" : "completed"
    default:
      return run.status
  }
}

/* ── Progress ─────────────────────────────────────────────── */

export type StepState = "done" | "active" | "upcoming"
export type ProgressStep = {
  key: Phase
  label: string
  detail: string | null
  state: StepState
}
type Phase = "brief" | "search" | "check" | "draft"

const PHASES: readonly Phase[] = ["brief", "search", "check", "draft"]

/** The graph's nodes (backend `rediscovery.py`) in the phase a person reads them as. */
const PHASE_OF_NODE: Record<string, Phase> = {
  understand: "brief",
  plan_search: "search",
  retrieve: "search",
  evaluate: "search",
  check_each: "check",
  select: "draft",
  draft: "draft",
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`
}

/**
 * The four steps of a running search (spec §4.2 step 2), each done, active or
 * upcoming. A queued run (no step yet) has every step upcoming. `progress` is
 * the run's last event, which alone knows how many candidates are being checked.
 */
export function progressSteps(
  run: Pick<AgentRun, "step" | "rounds" | "candidates_checked">,
  progress?: Pick<AgentRunEvent, "of"> | null,
): ProgressStep[] {
  const phase = run.step ? PHASE_OF_NODE[run.step] : undefined
  const current = phase ? PHASES.indexOf(phase) : -1
  const of = progress?.of ?? 0
  return PHASES.map((key, index) => {
    const state: StepState = index < current ? "done" : index === current ? "active" : "upcoming"
    switch (key) {
      case "brief":
        return { key, state, label: "Reading the brief", detail: null }
      case "search":
        return {
          key,
          state,
          label: "Searching the pool",
          detail: state === "upcoming" ? null : `Round ${Math.max(run.rounds, 1)} of up to ${MAX_ROUNDS}`,
        }
      case "check": {
        const label = of > 0 ? `Checking ${plural(of, "candidate")}` : "Checking candidates"
        const detail =
          state === "upcoming"
            ? null
            : of > 0
              ? `${run.candidates_checked} of ${of} checked`
              : `${run.candidates_checked} checked`
        return { key, state, label, detail }
      }
      case "draft":
        return { key, state, label: "Drafting a message", detail: null }
    }
  })
}

/* ── The brief ────────────────────────────────────────────── */

export type Requirement = { id: string; text: string; searchable: boolean }
export type IgnoredRequirement = { text: string; attribute: string }
export type Brief = {
  role: string
  mustHaves: Requirement[]
  niceToHaves: Requirement[]
  seniority: string | null
  minYears: number | null
  ignored: IgnoredRequirement[]
}

const SENIORITY_LABELS: Record<string, string> = {
  junior: "Junior",
  mid: "Mid-level",
  senior: "Senior",
  staff: "Staff",
}

/** The grounds a brief never selects on (spec §10.4), in a sentence's words. */
const PROTECTED_LABELS: Record<string, string> = {
  age: "age",
  sex_or_gender: "sex or gender",
  race_or_ethnicity: "race or ethnicity",
  religion_or_belief: "religion or belief",
  disability_or_health: "disability or health",
  pregnancy_or_family: "pregnancy or family",
  marital_status: "marital status",
  sexual_orientation: "sexual orientation",
  nationality: "nationality",
}

export function seniorityLabel(seniority: string): string {
  return SENIORITY_LABELS[seniority] ?? seniority
}

export function protectedLabel(attribute: string): string {
  return PROTECTED_LABELS[attribute] ?? attribute.replaceAll("_", " ")
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function requirements(value: unknown): Requirement[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((item) =>
    isRecord(item) && typeof item.id === "string" && typeof item.text === "string"
      ? [
          {
            id: item.id,
            text: item.text,
            searchable: item.searchable !== false,
          },
        ]
      : [],
  )
}

/**
 * The run's `brief` (the API types it as an object: it is the backend's
 * `JobBrief`) in the shape the tab shows, or `null` before the agent has read
 * the brief. Anything malformed is left out rather than shown wrong.
 */
export function parseBrief(value: AgentRunDetail["brief"]): Brief | null {
  if (!isRecord(value) || typeof value.role !== "string") return null
  const ignored = Array.isArray(value.ignored)
    ? value.ignored.flatMap((item) =>
        isRecord(item) && typeof item.text === "string" && typeof item.attribute === "string"
          ? [{ text: item.text, attribute: item.attribute }]
          : [],
      )
    : []
  return {
    role: value.role,
    mustHaves: requirements(value.must_haves),
    niceToHaves: requirements(value.nice_to_haves),
    seniority: typeof value.seniority === "string" ? value.seniority : null,
    minYears: typeof value.min_years === "number" ? value.min_years : null,
    ignored,
  }
}

export type SearchRound = { round: number; queries: string[] }

/** The run's `queries` (`[{round, queries: [{text, covers}]}]`), round by round. */
export function parseQueries(value: AgentRunDetail["queries"]): SearchRound[] {
  if (!Array.isArray(value)) return []
  return value
    .flatMap((entry) => {
      if (!isRecord(entry) || typeof entry.round !== "number" || !Array.isArray(entry.queries)) return []
      const queries = entry.queries.flatMap((query) =>
        isRecord(query) && typeof query.text === "string" ? [query.text] : [],
      )
      return [{ round: entry.round, queries }]
    })
    .sort((a, b) => a.round - b.round)
}

/* ── Suggestions ──────────────────────────────────────────── */

export const VERDICT_LABELS: Record<VerdictKind, string> = {
  met: "Has it",
  partial: "Partly",
  missing: "Missing",
  unverified: "No evidence",
}

/** Must-haves first, then nice-to-haves, each in the brief's order (the API's). */
export function orderedVerdicts(verdicts: readonly Verdict[]): {
  mustHaves: Verdict[]
  niceToHaves: Verdict[]
} {
  return {
    mustHaves: verdicts.filter((verdict) => verdict.must_have),
    niceToHaves: verdicts.filter((verdict) => !verdict.must_have),
  }
}

/** "3 of 4 must-haves with evidence" (spec §4.2 step 3). */
export function mustHaveSummary(suggestion: Pick<AgentSuggestion, "met_count" | "must_have_count">): string {
  const { met_count: met, must_have_count: count } = suggestion
  if (count === 0) return "No must-haves to check"
  return `${met} of ${plural(count, "must-have")} with evidence`
}

export type DecisionCounts = {
  total: number
  added: number
  adding: number
  skipped: number
  pending: number
}

export function decisionCounts(suggestions: readonly Pick<AgentSuggestion, "status">[]): DecisionCounts {
  const count = (status: SuggestionStatus) => suggestions.filter((suggestion) => suggestion.status === status).length
  return {
    total: suggestions.length,
    added: count("applied"),
    adding: count("approved"),
    skipped: count("skipped"),
    pending: count("pending"),
  }
}

/** Whether a suggestion can still be decided (or decided again): pending, or decided but not applied yet. */
export function isDecidable(run: Pick<AgentRun, "status">, suggestion: Pick<AgentSuggestion, "status">): boolean {
  return (
    run.status === "awaiting_approval" &&
    (suggestion.status === "pending" || suggestion.status === "approved" || suggestion.status === "skipped")
  )
}

/** Each suggestion's latest decision (the record keeps every one, oldest first). */
export function latestDecisions(decisions: readonly AgentDecision[]): Map<string, AgentDecision> {
  const latest = new Map<string, AgentDecision>()
  for (const decision of decisions) latest.set(decision.suggestion_id, decision)
  return latest
}

/* ── The outreach message ─────────────────────────────────── */

export const FIRST_NAME = "{first_name}"
export const RECRUITER_NAME = "{recruiter_name}"

/** The first word of a name, for the greeting ("Ana Lima" → "Ana"). */
export function firstName(name: string | null | undefined): string | null {
  const first = name?.trim().split(/\s+/)[0]
  return first ? first : null
}

/**
 * The message as it is copied for one person (spec §4.2 step 4): the
 * template with `{first_name}` and `{recruiter_name}` filled in, and the
 * person's "why you" line as a paragraph after the greeting. Plain text
 * throughout; nothing here is ever rendered as HTML.
 */
export function composeMessage(
  template: string,
  { firstName: first, recruiterName, line }: { firstName: string | null; recruiterName: string; line?: string | null },
): string {
  const filled = template
    .replaceAll(FIRST_NAME, first ?? "there")
    .replaceAll(RECRUITER_NAME, recruiterName)
    .trim()
  const why = line?.trim()
  if (!why) return filled
  const lines = filled.split("\n")
  // After the greeting's paragraph: the first blank line, or else the first line.
  const blank = lines.findIndex((text, index) => index > 0 && text.trim() === "")
  const at = blank === -1 ? 1 : blank
  const head = lines.slice(0, at).join("\n").trimEnd()
  const tail = lines.slice(at).join("\n").trim()
  return tail ? `${head}\n\n${why}\n\n${tail}` : `${head}\n\n${why}`
}

/* ── Failures ─────────────────────────────────────────────── */

const FAILURE_TITLES: Record<Schema<"AgentErrorCode">, string> = {
  provider: "The AI provider couldn't finish the search",
  budget_exceeded: "The search went over its limits and was stopped",
  timeout: "The search took too long and was stopped",
  internal: "The search stopped because of a problem on our side",
}

export function failureTitle(code: Schema<"AgentErrorCode"> | null): string {
  return code ? FAILURE_TITLES[code] : "The search stopped"
}
