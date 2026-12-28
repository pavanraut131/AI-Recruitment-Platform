import type { Schema } from "@/lib/api/client"

/*
 * Home's words (docs/design/README.md, voice): a short greeting by first name,
 * the date and the day's numbers, built only from numbers the API gives.
 */

/** "Tuesday 24 November" (en-GB, the reader's time zone). */
export function longDate(date: Date): string {
  return date.toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })
}

/** "Good morning" until noon (from 5am), "Good afternoon" until 6pm, "Good evening" otherwise; the reader's clock. */
export function timeOfDayGreeting(date: Date): string {
  const hour = date.getHours()
  if (hour >= 5 && hour < 12) return "Good morning"
  if (hour >= 12 && hour < 18) return "Good afternoon"
  return "Good evening"
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-GB")} ${count === 1 ? one : many}`
}

/** One fact in Home's numbers row: a count set in ink (when there is one) and its words. */
export type HomeFact = { key: string; count: number | null; label: string }

/**
 * The day's numbers, as Home's quiet row under its title (the same pattern as
 * a campaign's numbers): the candidates waiting for a first look, the open
 * campaigns, and the resumes of the last 24 hours, the last only when Home
 * lists every open campaign (otherwise the sum would undercount). `null` when
 * there is no campaign at all (the first-run invitation takes over).
 *
 * "Waiting for a first look" is the Ready for review queue's total (strong and
 * possible matches with no stage, in open campaigns), so the headline and the
 * queue under it agree. It used to count every application with no stage,
 * closed campaigns and unlikely matches included (walkthrough 2026-12-28, B7).
 */
export function homeFacts(home: Schema<"Home">, stats: Schema<"Stats">): HomeFact[] | null {
  const open = stats.campaigns.active
  if (stats.campaigns.total === 0) return null
  if (open === 0) return [{ key: "open", count: null, label: "No campaigns are open" }]
  const waiting = home.ready_for_review.total
  const listsEveryCampaign = home.active_campaigns.length >= open
  const newResumes = listsEveryCampaign
    ? home.active_campaigns.reduce((sum, campaign) => sum + campaign.counts.new_resumes_24h, 0)
    : 0
  const facts: HomeFact[] = [
    waiting === 0
      ? { key: "waiting", count: null, label: "Everyone has had a first look" }
      : { key: "waiting", count: waiting, label: "waiting for a first look" },
    { key: "open", count: open, label: open === 1 ? "open campaign" : "open campaigns" },
  ]
  if (newResumes > 0) {
    facts.push({ key: "new", count: newResumes, label: newResumes === 1 ? "new resume today" : "new resumes today" })
  }
  return facts
}

/* ── Campaign cards ─────────────────────────────────────────────────────── */

type StageCounts = Schema<"StageCounts">

/**
 * A campaign's pipeline as the card's stacked bar draws it (spec §4: chart
 * greens, never amber): new (no stage yet), in progress (sourced from the
 * talent pool, screened, phone screen, technical), offer and hired; each a
 * share of every application, so the track left over is the ones marked not a
 * fit.
 */
export type CampaignStack = { fresh: number; progress: number; closing: number; total: number }

export function campaignStack(stages: StageCounts): CampaignStack {
  const total = Object.values(stages).reduce((sum, count) => sum + count, 0)
  return {
    fresh: stages.unreviewed,
    progress: stages.sourced + stages.screened + stages.phone_call + stages.technical,
    closing: stages.offer + stages.hired,
    total,
  }
}

/** The stacked bar's legend in words: "7 new", "9 in progress", "1 offer, 1 hired". */
export function campaignLegend(stages: StageCounts): { key: "fresh" | "progress" | "closing"; label: string }[] {
  const stack = campaignStack(stages)
  const legend: { key: "fresh" | "progress" | "closing"; label: string }[] = []
  if (stack.fresh > 0) legend.push({ key: "fresh", label: `${stack.fresh.toLocaleString("en-GB")} new` })
  if (stack.progress > 0) legend.push({ key: "progress", label: `${stack.progress.toLocaleString("en-GB")} in progress` })
  if (stack.closing > 0) {
    const parts = []
    if (stages.offer > 0) parts.push(plural(stages.offer, "offer"))
    if (stages.hired > 0) parts.push(`${stages.hired.toLocaleString("en-GB")} hired`)
    legend.push({ key: "closing", label: parts.join(", ") })
  }
  return legend
}

/**
 * The card's line under its title: the client, then what is new today, or how
 * long it has been quiet (`quietDays` and more without activity).
 */
export function campaignSubline(campaign: Schema<"Campaign">, now: Date, quietDays: number): string {
  const parts = [campaign.client.name]
  const { new_resumes_24h: today } = campaign.counts
  const idle = Math.floor((now.getTime() - new Date(campaign.last_activity_at).getTime()) / 86_400_000)
  if (today > 0) parts.push(`${today.toLocaleString("en-GB")} new today`)
  else if (idle >= quietDays) parts.push(`no activity for ${idle} days`)
  return parts.join(" · ")
}

/**
 * When the last upload finished, for "All uploads processed, last one …":
 * "at 08:12" today, "on Thursday at 16:40" this week, "on 3 Dec" before
 * (the reader's clock).
 */
export function lastProcessedPhrase(iso: string, now: Date): string {
  const at = new Date(iso)
  const time = at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  if (at >= startOfToday) return `at ${time}`
  const sixDaysBefore = new Date(startOfToday.getTime() - 6 * 86_400_000)
  if (at >= sixDaysBefore) return `on ${at.toLocaleDateString("en-GB", { weekday: "long" })} at ${time}`
  return `on ${at.toLocaleDateString("en-GB", { day: "numeric", month: "short" })}`
}

/* ── This week ──────────────────────────────────────────────────────────── */

type WeekDay = Schema<"WeekDay">

/** A `date` (YYYY-MM-DD, a UTC day) in en-GB words. */
function utcDay(date: string, options: Intl.DateTimeFormatOptions): string {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("en-GB", { ...options, timeZone: "UTC" })
}

/** "Sat 5 – Fri 11 Dec", or "Sat 28 Nov – Fri 4 Dec" across a month. */
export function weekRange(days: readonly WeekDay[]): string {
  if (days.length === 0) return ""
  const first = days[0].date
  const last = days[days.length - 1].date
  const sameMonth = first.slice(0, 7) === last.slice(0, 7)
  const start = sameMonth
    ? utcDay(first, { weekday: "short", day: "numeric" })
    : utcDay(first, { weekday: "short", day: "numeric", month: "short" })
  return `${start} – ${utcDay(last, { weekday: "short", day: "numeric", month: "short" })}`
}

/** A day's short weekday ("Sat"), for the sparklines' text alternative. */
export function weekdayShort(date: string): string {
  return utcDay(date, { weekday: "short" })
}

/** "+9 on last week", "−10 on last week" or "Same as last week". */
export function weekDelta(current: number, previous: number): string {
  const delta = current - previous
  if (delta === 0) return "Same as last week"
  return `${delta > 0 ? "+" : "−"}${Math.abs(delta).toLocaleString("en-GB")} on last week`
}

/**
 * A sparkline's points in a `width` × `height` box with `pad` inside: the
 * days left to right, zero on the baseline, the week's highest at the top.
 */
export function sparkPoints(values: readonly number[], width: number, height: number, pad: number): [number, number][] {
  const max = Math.max(1, ...values)
  const step = values.length > 1 ? (width - 2 * pad) / (values.length - 1) : 0
  return values.map((value, index) => [pad + index * step, height - pad - (value / max) * (height - 2 * pad)])
}
