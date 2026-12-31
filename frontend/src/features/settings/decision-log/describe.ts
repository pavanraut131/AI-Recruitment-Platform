import type { Schema } from "@/lib/api/client"
import {
  CATEGORY_META,
  displayName,
  REJECTION_REASONS,
  stageLabel,
  type Category,
  type Stage,
} from "@/lib/applications"

/*
 * The decision log's entries in words (E7-07, spec EPIC-07 §4.5): who did
 * what, and the details a reader needs to judge it. Pure, so every kind of
 * entry is tested without rendering.
 */

export type DecisionLog = Schema<"DecisionLog">
export type DecisionLogEntry = Schema<"DecisionLogEntry">
export type DecisionLogKind = Schema<"DecisionLogKind">
export type DisagreementWindow = Schema<"DisagreementWindow">

/** The kinds a reader filters by, in the order of the filter. */
export const KIND_LABELS = {
  score: "Scores",
  stage_changed: "Stage changes",
  category_changed: "Category changes",
  flag_dismissed: "Flags dismissed",
  rescore_requested: "Rescores asked for",
  identity_revealed: "Identities revealed",
} as const satisfies Record<DecisionLogKind, string>

export const KINDS = Object.keys(KIND_LABELS) as DecisionLogKind[]

const FLAG_LABELS: Record<string, string> = {
  hidden_text: "hidden text",
  instructions: "instructions aimed at the AI",
}

/** Who acted: the AI for an upload's score, a former member for a name the agency no longer has. */
export function actorName(entry: Pick<DecisionLogEntry, "actor">): string {
  if (entry.actor === null) return "HireFlow AI"
  return entry.actor.name?.trim() || "Former member"
}

function category(value: string | null): string {
  return value && value in CATEGORY_META ? CATEGORY_META[value as Category].label : "no category"
}

function stage(value: string | null): string {
  return stageLabel(value as Stage | null)
}

/** What happened, as one sentence without its subject: "Marked not a fit: Overqualified". */
export function describe(entry: DecisionLogEntry): string {
  switch (entry.kind) {
    case "score": {
      const assessment = entry.assessment
      if (!assessment) return entry.actor ? "Rescored" : "Scored"
      const verb = entry.actor ? "Rescored" : "Scored on upload"
      return `${verb}: ${Math.round(assessment.score)}, ${category(assessment.category)}`
    }
    case "stage_changed": {
      if (entry.to_value === "rejected_manual") {
        return entry.reason ? `Marked not a fit: ${REJECTION_REASONS[entry.reason]}` : "Marked not a fit"
      }
      if (entry.from_value === "rejected_manual") return `Restored from Not a fit to ${stage(entry.to_value)}`
      if (entry.to_value === "sourced" && entry.agent_run_id) return "Added from the talent pool (an agent suggestion)"
      if (entry.to_value === null) return `Cleared the stage (was ${stage(entry.from_value)})`
      return `Moved from ${stage(entry.from_value)} to ${stage(entry.to_value)}`
    }
    case "category_changed":
      return entry.to_value === null
        ? `Went back to the AI's category, ${category(entry.ai_category)}`
        : `Set the category to ${category(entry.to_value)}`
    case "flag_dismissed": {
      const flags = entry.flags.map((flag) => FLAG_LABELS[flag] ?? flag.replaceAll("_", " "))
      return flags.length ? `Dismissed the flags: ${flags.join(", ")}` : "Dismissed the flags"
    }
    case "rescore_requested":
      return "Asked for a rescore"
    case "identity_revealed":
      return "Revealed who the candidate is"
  }
}

/** The lines under the sentence: the AI's view of a person's action, the must-haves named, the note. */
export function details(entry: DecisionLogEntry): string[] {
  const lines: string[] = []
  if (entry.kind === "score" && entry.assessment) {
    const a = entry.assessment
    const verified = a.quotes - a.quotes_dropped
    const tokens = (a.input_tokens + a.output_tokens).toLocaleString("en-GB")
    lines.push(
      `Requirements version ${a.brief_version} · ${a.model} · prompt ${a.prompt_version} · ${tokens} tokens · ${verified} of ${a.quotes} quotes found in the resume`,
    )
    if (a.stale) lines.push("The requirements have changed since.")
  }
  if ((entry.kind === "stage_changed" || entry.kind === "category_changed") && entry.ai_category) {
    lines.push(`The AI said ${category(entry.ai_category)}.`)
  }
  if (entry.must_haves.length) {
    const version = entry.brief_version ? ` (requirements version ${entry.brief_version})` : ""
    lines.push(`Missing: ${entry.must_haves.map((m) => m.text).join(", ")}${version}`)
  }
  return lines
}

/** The candidate and campaign an entry is about: "Ada Lovelace · Backend Engineer". */
export function subject(entry: Pick<DecisionLogEntry, "application">): string {
  return `${displayName(entry.application.person.name)} · ${entry.application.campaign.title}`
}

/** "4 of 8 (50%)", "none of 3 (0%)", or null with no decision. */
export function shareText(window: DisagreementWindow): string | null {
  if (window.decisions === 0 || window.share === null) return null
  const count = window.disagreements === 0 ? "none" : String(window.disagreements)
  return `${count} of ${window.decisions} (${Math.round(window.share * 100)}%)`
}

/**
 * The warning sign of §9.4: enough decisions that a share of zero means
 * something, and none of them against the AI.
 */
export const RUBBER_STAMP_MIN_DECISIONS = 10

export function looksRubberStamped(window: DisagreementWindow): boolean {
  return window.decisions >= RUBBER_STAMP_MIN_DECISIONS && window.disagreements === 0
}

/** The first day of "the last `days` days", in UTC, as the API's `since` takes it. */
export function sinceDaysAgo(days: number, now: Date = new Date()): string {
  const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - (days - 1)))
  return start.toISOString().slice(0, 10)
}

/** "31 Dec 2026, 09:35": when, to the minute, in the reader's time zone. */
export function formatWhen(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return "—"
  return date.toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  })
}
