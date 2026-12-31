import type { Schema } from "@/lib/api/client"
import { STAGE_LABELS, displayName, type CategoryTone, type Stage } from "@/lib/applications"
import { applicationHref, campaignHref, candidatesHref } from "@/lib/routes"

import { plural } from "./summary"

/*
 * Home v2's decisions in pure functions (docs/specs/HOME-v2.md): the review
 * queue's order, what needs attention and, when the queue is empty, the ranked
 * next-best actions, the pipeline across open campaigns and the getting-started
 * steps. Words follow the design README's voice; numbers are only the API's.
 */

export type HomeData = Schema<"Home">
export type ReviewItem = Schema<"ReviewItem">
export type Campaign = Schema<"Campaign">
export type StageCounts = Schema<"StageCounts">
type Stats = Schema<"Stats">

/**
 * The thresholds behind "stuck", "waiting" and "quiet" (backend
 * `hiring.service`: STUCK_AFTER, OFFER_WAITING_AFTER, QUIET_AFTER). The API
 * applies them; Home only says them in its sentences.
 */
export const STUCK_DAYS = 7
export const OFFER_WAITING_DAYS = 5
export const QUIET_DAYS = 7

/** Queue rows shown before "See all". */
export const QUEUE_VISIBLE = 6

const DAY_MS = 24 * 60 * 60 * 1000

/** Whole days from `iso` to `now` (0 for a moment in the future). */
export function daysSince(iso: string, now: Date): number {
  return Math.max(0, Math.floor((now.getTime() - new Date(iso).getTime()) / DAY_MS))
}

/* ── The review queue ──────────────────────────────────────────────────── */

const CATEGORY_RANK: Record<string, number> = { strong_match: 0, moderate_match: 1 }

/**
 * The queue's order, as the API sends it: strong before possible, then score
 * (best first, unscored last), then newest, then id. Applied again on the
 * client when rows are slotted in or brought back by Undo.
 */
export function orderReviewItems(items: readonly ReviewItem[]): ReviewItem[] {
  return [...items].sort(
    (a, b) =>
      (CATEGORY_RANK[a.category ?? ""] ?? 2) - (CATEGORY_RANK[b.category ?? ""] ?? 2) ||
      (b.score ?? -1) - (a.score ?? -1) ||
      b.created_at.localeCompare(a.created_at) ||
      a.id.localeCompare(b.id),
  )
}

/** The index of the first possible match after a strong one (the "Possible matches" divider), or -1. */
export function possibleDividerIndex(items: readonly ReviewItem[]): number {
  const index = items.findIndex((item) => item.category !== "strong_match")
  return index > 0 ? index : -1
}

/**
 * Live updates without rows moving under the pointer (spec §4, H2): what the
 * queue has shown (`known`), and since when anything new counts as an arrival
 * (`since`: when Home loaded, or its newest row if that is later).
 */
export type QueueBaseline = { known: ReadonlySet<string>; since: string }

export function queueBaseline(items: readonly ReviewItem[], now: Date): QueueBaseline {
  const newest = items.reduce((latest, item) => (item.created_at > latest ? item.created_at : latest), now.toISOString())
  return { known: new Set(items.map((item) => item.id)), since: newest }
}

/**
 * Splits the API's rows into those shown and the new arrivals that wait behind
 * the "N new" pill: a row the queue has not shown, scored after `since`.
 * Older rows it has not shown (one moving up after a row above it was
 * reviewed) slot in quietly: they were there before, just below the first 10.
 */
export function splitArrivals(
  items: readonly ReviewItem[],
  baseline: QueueBaseline,
): { shown: ReviewItem[]; arrivals: ReviewItem[] } {
  const shown: ReviewItem[] = []
  const arrivals: ReviewItem[] = []
  for (const item of items) {
    if (!baseline.known.has(item.id) && item.created_at > baseline.since) arrivals.push(item)
    else shown.push(item)
  }
  return { shown: orderReviewItems(shown), arrivals: orderReviewItems(arrivals) }
}

/* ── Pipeline ──────────────────────────────────────────────────────────── */

export type PipelineKey = keyof StageCounts

/** The pipeline's columns, New → Hired (Sourced: added from the talent pool); "not a fit" sits apart. */
export const PIPELINE: readonly { key: PipelineKey; label: string }[] = [
  { key: "unreviewed", label: "New" },
  { key: "sourced", label: STAGE_LABELS.sourced },
  { key: "screened", label: STAGE_LABELS.screened },
  { key: "phone_call", label: STAGE_LABELS.phone_call },
  { key: "technical", label: STAGE_LABELS.technical },
  { key: "offer", label: STAGE_LABELS.offer },
  { key: "hired", label: STAGE_LABELS.hired },
]

export const PIPELINE_LABELS: Record<PipelineKey, string> = {
  ...(Object.fromEntries(PIPELINE.map(({ key, label }) => [key, label])) as Record<PipelineKey, string>),
  rejected_manual: STAGE_LABELS.rejected_manual,
}

const NO_STAGES: StageCounts = {
  unreviewed: 0,
  sourced: 0,
  screened: 0,
  phone_call: 0,
  technical: 0,
  offer: 0,
  hired: 0,
  rejected_manual: 0,
}

/** Applications by stage, summed over the campaigns. */
export function sumStages(campaigns: readonly Campaign[]): StageCounts {
  const total = { ...NO_STAGES }
  for (const { counts } of campaigns) {
    for (const key of Object.keys(total) as PipelineKey[]) total[key] += counts.by_stage[key]
  }
  return total
}

export function stageTotal(counts: StageCounts): number {
  return Object.values(counts).reduce((sum, count) => sum + count, 0)
}

/** The campaigns with someone in `key`, most first, then by title. */
export function stageBreakdown(campaigns: readonly Campaign[], key: PipelineKey): { campaign: Campaign; count: number }[] {
  return campaigns
    .map((campaign) => ({ campaign, count: campaign.counts.by_stage[key] }))
    .filter(({ count }) => count > 0)
    .sort((a, b) => b.count - a.count || a.campaign.title.localeCompare(b.campaign.title))
}

/** Where a pipeline count leads: the campaign's Candidates tab, filtered to the stage (New: no filter for "no stage" exists). */
export function stageHref(campaignId: string, key: PipelineKey): string {
  return key === "unreviewed" ? candidatesHref(campaignId) : candidatesHref(campaignId, { stage: key as Stage })
}

/**
 * Whether Home's campaign list holds every open campaign (`GET /home` sends at
 * most 10): only then are sums over it the open campaigns' totals.
 */
export function listsEveryOpenCampaign(home: HomeData, stats: Stats): boolean {
  return home.active_campaigns.length >= stats.campaigns.active
}

/**
 * Applications nobody has looked at that the queue does not list: unlikely
 * matches and not-a-match ones (H1: unreviewed minus the queue's total). Counted
 * over the open campaigns when Home lists them all, else from `/stats`.
 */
export function unlikelyWaiting(home: HomeData, stats: Stats): number {
  const unreviewed = listsEveryOpenCampaign(home, stats)
    ? sumStages(home.active_campaigns).unreviewed
    : stats.applications.by_stage.unreviewed
  return Math.max(0, unreviewed - home.ready_for_review.total)
}

/**
 * Workspace counts from Home's own campaigns, for when `GET /stats` failed:
 * Home then counts what it lists (the open campaigns), not closed ones.
 */
export function statsFromHome(home: HomeData): Stats {
  const stages = sumStages(home.active_campaigns)
  const open = home.active_campaigns.length
  return {
    campaigns: { total: open, active: open, closed: 0, archived: 0 },
    resumes: { total: 0, pending: 0, extracting: 0, processing: 0, done: 0, failed: 0, quota_exceeded: 0 },
    applications: {
      total: stageTotal(stages),
      by_category: { strong_match: 0, moderate_match: 0, weak_match: 0, low_match: 0 },
      by_stage: stages,
    },
    people: 0,
  }
}

/* ── Needs attention and next-best actions ─────────────────────────────── */

export type ActionKind =
  | "failed"
  | "flagged"
  | "pool"
  | "offer"
  | "stuck"
  | "quiet"
  | "unlikely"
  | "upload"
  | "no-open"

export type ActionItem = {
  key: string
  kind: ActionKind
  title: string
  detail: string | null
  /** A link, or an upload to a campaign (opens the file chooser). */
  action: { label: string; href: string } | { label: string; upload: Campaign }
}

/** "Java Backend Developer" or "Java Backend Developer (2), Data Engineer (1) and 2 more". */
function campaignCounts(entries: readonly { campaign: { title: string }; count: number }[]): string {
  if (entries.length === 1) return entries[0].campaign.title
  const named = entries.slice(0, 2).map(({ campaign, count }) => `${campaign.title} (${count})`)
  const more = entries.length - named.length
  return more > 0 ? `${named.join(", ")} and ${more} more` : named.join(" and ")
}

function lastChange(campaign: Campaign | undefined, now: Date): string | null {
  if (!campaign) return null
  const days = daysSince(campaign.last_activity_at, now)
  return `${campaign.client.name} · last change ${days === 1 ? "yesterday" : `${days} days ago`}`
}

/** `canSource`: may decide the talent pool's suggestions (`talent:source`, with the agency's `talent_rediscovery` on). */
type AttentionOptions = { now: Date; canUpload: boolean; canSource: boolean }

function failedItem(home: HomeData): ActionItem | null {
  const failed = home.attention.failed_resumes
  const total = failed.reduce((sum, entry) => sum + entry.count, 0)
  if (total === 0) return null
  return {
    key: "failed",
    kind: "failed",
    title: `${plural(total, "resume")} couldn't be read`,
    detail: campaignCounts(failed),
    action: { label: "Open uploads", href: campaignHref(failed[0].campaign.id, "uploads") },
  }
}

/**
 * Undecided candidates whose resume hides text or addresses the AI, nobody
 * has dismissed (E7-05, EPIC-07 §7.3): one line, leading to the campaign with
 * the most, its Candidates tab filtered to "Flagged".
 */
function flaggedItem(home: HomeData): ActionItem | null {
  const flagged = home.attention.flagged
  const total = flagged.reduce((sum, entry) => sum + entry.count, 0)
  if (total === 0) return null
  return {
    key: "flagged",
    kind: "flagged",
    title: `${plural(total, "candidate")} flagged for a look`,
    detail: campaignCounts(flagged),
    action: { label: "Review them", href: candidatesHref(flagged[0].campaign.id, { flagged: true }) },
  }
}

/**
 * One line per open campaign whose talent-pool search waits for decisions
 * (E8-07), most pending first as the API sends them. Only for those who can
 * decide them; the line goes once every suggestion is approved or skipped.
 */
function poolItems(home: HomeData, { canSource }: AttentionOptions): ActionItem[] {
  if (!canSource) return []
  return home.attention.pool_suggestions.map(({ campaign, pending }) => {
    const client = home.active_campaigns.find((each) => each.id === campaign.id)?.client.name
    return {
      key: `pool:${campaign.id}`,
      kind: "pool",
      title: `${plural(pending, "suggestion")} from your talent pool waiting`,
      detail: client ? `${campaign.title} · ${client}` : campaign.title,
      action: { label: "Review suggestions", href: campaignHref(campaign.id, "talent") },
    }
  })
}

function offerItem(home: HomeData, now: Date): ActionItem | null {
  const { count, oldest } = home.attention.offers_waiting
  if (count === 0) return null
  const days = oldest?.stage_changed_at ? daysSince(oldest.stage_changed_at, now) : OFFER_WAITING_DAYS
  const title =
    count === 1
      ? `1 offer has waited ${days} days for an answer`
      : `${count} offers have waited ${OFFER_WAITING_DAYS}+ days for an answer`
  const who = oldest ? `${displayName(oldest.person.name)} · ${oldest.campaign.title}` : null
  return {
    key: "offer",
    kind: "offer",
    title,
    detail: who && count > 1 ? `Longest: ${who}, ${days} days` : who,
    action: oldest
      ? { label: "Open application", href: applicationHref(oldest.campaign.id, oldest.id) }
      : { label: "Open campaigns", href: "/campaigns" },
  }
}

function stuckItems(home: HomeData): ActionItem[] {
  return home.attention.stuck.map(({ stage, count, campaigns }) => ({
    key: `stuck:${stage}`,
    kind: "stuck",
    title: `${plural(count, "candidate")} ${count === 1 ? "has" : "have"} been in ${STAGE_LABELS[stage]} for ${STUCK_DAYS}+ days`,
    detail: campaignCounts(campaigns),
    action: { label: "Review them", href: candidatesHref(campaigns[0].campaign.id, { stage }) },
  }))
}

function quietItems(home: HomeData, { now, canUpload }: AttentionOptions): ActionItem[] {
  return home.attention.quiet_campaigns.map((ref) => {
    const campaign = home.active_campaigns.find((each) => each.id === ref.id)
    return {
      key: `quiet:${ref.id}`,
      kind: "quiet",
      title: `${ref.title} has had no activity this week`,
      detail: lastChange(campaign, now),
      action:
        canUpload && campaign
          ? { label: "Upload resumes", upload: campaign }
          : { label: "Open campaign", href: campaignHref(ref.id) },
    }
  })
}

/**
 * "Needs attention" beside a busy queue: failed uploads first (they block
 * scoring), flagged resumes, then the talent pool's suggestions waiting for a
 * decision, an offer waiting, people stuck in a stage, quiet campaigns.
 */
export function attentionItems(home: HomeData, options: AttentionOptions): ActionItem[] {
  return [
    failedItem(home),
    flaggedItem(home),
    ...poolItems(home, options),
    offerItem(home, options.now),
    ...stuckItems(home),
    ...quietItems(home, options),
  ].filter(
    (item): item is ActionItem => item !== null,
  )
}

/**
 * When the queue is empty, what to do next, best first (spec §4, H2): a
 * candidate's offer waiting, the talent pool's suggestions (E8-07), people
 * stuck in a stage, flagged resumes (E7-05), failed uploads, a quiet
 * campaign, then the unlikely matches nobody has looked at. So Home never
 * reads "nothing to do" while there is something to do: with none of those,
 * it offers more resumes for the latest open campaign, or a new campaign when
 * none is open.
 */
export function nextBestActions(
  home: HomeData,
  unlikely: number,
  options: AttentionOptions & { canCreateCampaign: boolean },
): ActionItem[] {
  const items = [
    offerItem(home, options.now),
    ...poolItems(home, options),
    ...stuckItems(home),
    flaggedItem(home),
    failedItem(home),
    ...quietItems(home, options),
  ].filter(
    (item): item is ActionItem => item !== null,
  )
  const campaigns = home.active_campaigns
  if (unlikely > 0 && campaigns.length > 0) {
    const waiting = campaigns
      .filter((campaign) => campaign.counts.by_stage.unreviewed > 0)
      .sort((a, b) => b.counts.by_stage.unreviewed - a.counts.by_stage.unreviewed)
    const target = waiting[0] ?? campaigns[0]
    const tones: CategoryTone[] = ["weak", "low"]
    items.push({
      key: "unlikely",
      kind: "unlikely",
      title: `${plural(unlikely, "unlikely match", "unlikely matches")} ${unlikely === 1 ? "hasn't" : "haven't"} had a first look`,
      detail: waiting.length > 1 ? `Across ${plural(waiting.length, "campaign")}, most in ${target.title}` : target.title,
      action: { label: "Look through them", href: candidatesHref(target.id, { tones }) },
    })
  }
  if (items.length > 0) return items
  if (campaigns.length === 0) {
    return [
      {
        key: "no-open",
        kind: "no-open",
        title: "No campaign is open",
        detail: "Closed and archived ones are on the Campaigns page.",
        action: options.canCreateCampaign
          ? { label: "New campaign", href: "/campaigns/new" }
          : { label: "Open campaigns", href: "/campaigns" },
      },
    ]
  }
  const latest = campaigns[0]
  return [
    {
      key: "upload",
      kind: "upload",
      title: `More resumes for ${latest.title}`,
      detail: "Each one is read, scored against its must-haves and ranked.",
      action: options.canUpload
        ? { label: "Upload resumes", upload: latest }
        : { label: "Open campaign", href: campaignHref(latest.id) },
    },
  ]
}

/* ── Getting started ───────────────────────────────────────────────────── */

export type Onboarding = Schema<"Onboarding">
export type StepKey = keyof Onboarding

export const STEP_ORDER: readonly StepKey[] = ["client", "campaign", "resume", "teammate"]

/**
 * Where Getting started goes: the focal point for a new agency (no campaign or
 * no resume yet), a side block while steps are left, nowhere once all are done.
 */
export function onboardingPlace(onboarding: Onboarding): "main" | "side" | null {
  if (!onboarding.campaign || !onboarding.resume) return "main"
  return STEP_ORDER.every((key) => onboarding[key]) ? null : "side"
}

export function stepsDone(onboarding: Onboarding): number {
  return STEP_ORDER.filter((key) => onboarding[key]).length
}

/** The first step to do (the one primary button), skipping one that needs an earlier step. */
export function nextStep(onboarding: Onboarding): StepKey | null {
  return STEP_ORDER.find((key) => !onboarding[key] && !(key === "resume" && !onboarding.campaign)) ?? null
}
