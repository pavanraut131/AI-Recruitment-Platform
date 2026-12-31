import { UserRoundIcon } from "lucide-react"
import type { CSSProperties } from "react"

import { CATEGORY_META, CATEGORY_TEXT_CLASS, SCORE_BAR_CLASS, formatScore, type Category } from "@/lib/applications"
import { cn } from "@/lib/utils"

/*
 * An application's score as every screen shows it (docs/design/README.md,
 * score display): the number, a 5-segment meter and a plain-word label
 * ("Strong match"). Colours are category tokens; the one inline style is a
 * bar's width, set as a CSS variable (`--bar`) and used by a `w-(--bar)`
 * class (no other inline styles).
 */

/** A thin horizontal bar filled to `percent` (0–100). */
export function Meter({
  percent,
  barClassName,
  className,
}: {
  percent: number
  barClassName: string
  className?: string
}) {
  const clamped = Math.min(100, Math.max(0, percent))
  return (
    <div className={cn("h-1 overflow-hidden rounded-full bg-border", className)} aria-hidden="true">
      <div
        data-slot="score-bar"
        className={cn("h-full w-(--bar) rounded-full", barClassName)}
        style={{ "--bar": `${clamped}%` } as CSSProperties}
      />
    </div>
  )
}

/** The bar colour of a score in `category` (neutral when unscored or uncategorised). */
export function categoryBarClass(category: Category | null): string {
  return category ? SCORE_BAR_CLASS[CATEGORY_META[category].tone] : "bg-muted-foreground"
}

const SEGMENTS = [0, 1, 2, 3, 4] as const

/**
 * Five segments, one per 20 points (rounded), in the category's colour: a
 * score read at a glance without reading the number. Decorative: the number
 * and the label carry the value.
 */
export function ScoreSegments({
  score,
  category,
  size = "sm",
}: {
  score: number
  category: Category | null
  size?: "sm" | "md"
}) {
  const filled = Math.round(Math.min(100, Math.max(0, score)) / 20)
  const on = categoryBarClass(category)
  return (
    <span aria-hidden="true" data-slot="score-meter" className="inline-flex gap-0.5">
      {SEGMENTS.map((index) => (
        <span
          key={index}
          className={cn(
            "rounded-[2px]",
            size === "sm" ? "h-3 w-[5px]" : "h-3.5 w-1.5",
            index < filled ? on : "bg-border",
          )}
        />
      ))}
    </span>
  )
}

/** Whose category it is, when it is a person's (E7-06): set over the AI's, which stays. */
export type CategoryOwner = { byPerson: boolean; aiCategory: Category | null }

/** "A person's call; the AI said Unlikely match": the marker's words. */
export function personsCallText(aiCategory: Category | null): string {
  return aiCategory ? `A person's call; the AI said ${CATEGORY_META[aiCategory].label}` : "A person's call"
}

/**
 * The category in words, in its colour ("Possible match"). Uncategorised: a
 * dash. A person's category (`owner.byPerson`) is marked with a person icon,
 * and says what the AI said, for screen readers and on hover.
 */
export function MatchLabel({
  category,
  owner,
  className,
}: {
  category: Category | null
  owner?: CategoryOwner
  className?: string
}) {
  if (category === null) return <span className={cn("text-muted-foreground", className)}>—</span>
  const { label, tone } = CATEGORY_META[category]
  if (!owner?.byPerson) return <span className={cn(CATEGORY_TEXT_CLASS[tone], className)}>{label}</span>
  const words = personsCallText(owner.aiCategory)
  return (
    <span
      className={cn("inline-flex items-center gap-1", CATEGORY_TEXT_CLASS[tone], className)}
      data-by-person=""
      title={words}
    >
      {label}
      <UserRoundIcon aria-hidden="true" className="size-3.5 opacity-70" />
      <span className="sr-only"> ({words})</span>
    </span>
  )
}

/**
 * Score: the number and the segment meter, plus the label when `withLabel`
 * (the candidates table, Home's queue). Unscored: a dash, no meter.
 */
export function ScoreCell({
  score,
  category,
  withLabel = false,
  owner,
  size = "sm",
}: {
  score: number | null
  category: Category | null
  withLabel?: boolean
  owner?: CategoryOwner
  size?: "sm" | "md"
}) {
  if (score === null) {
    return (
      <span className="text-muted-foreground" aria-label="Not scored">
        —
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-2 whitespace-nowrap">
      <span className={cn("w-6 text-right font-semibold", size === "md" && "text-section")}>{formatScore(score)}</span>
      <ScoreSegments score={score} category={category} size={size} />
      {withLabel && <MatchLabel category={category} owner={owner} className="text-dense" />}
    </span>
  )
}

/** The review panel's and profile's focal score: the big number and its label. */
export function ScoreHeadline({
  score,
  category,
  owner,
}: {
  score: number | null
  category: Category | null
  owner?: CategoryOwner
}) {
  if (score === null) return null
  return (
    <p className="flex items-baseline gap-2.5">
      <span className="text-score font-semibold tracking-tight">{formatScore(score)}</span>
      <MatchLabel category={category} owner={owner} className="font-semibold" />
    </p>
  )
}
