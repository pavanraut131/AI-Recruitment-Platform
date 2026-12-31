"use client"

import {
  CheckIcon,
  ChevronRightIcon,
  CircleHelpIcon,
  ContrastIcon,
  FlagIcon,
  RefreshCwIcon,
  XIcon,
  type LucideIcon,
} from "lucide-react"
import { useId, useState, type ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import type { Schema } from "@/lib/api/client"
import { useDismissFlags, useRescoreApplication, type ApplicationRef } from "@/lib/query/applications"
import { cn } from "@/lib/utils"

import { EvaluationBlock } from "./evaluation-block"
import { ScoreHeadline } from "./score"

/*
 * A score from verified verdicts and the resume's integrity flags (E7-05,
 * spec EPIC-07 §4.2, §7.3). The review panel and the Person profile's
 * Evaluation render the same pieces.
 *
 * - Each judged requirement shows its verdict: met and partly met with the
 *   quote cut from the resume and where it is; missing; or "no evidence" when
 *   the model claimed it but none of its quotes is in the resume.
 * - An unlikely or low match leads with what's missing ("Why it scored low").
 * - A score made against an earlier version of the campaign's requirements,
 *   or before scores had evidence, says so, with Rescore.
 * - A flag sits above the score, for a person to look at: it never changes the
 *   score or the stage. Dismissing it keeps it, collapsed.
 */

export type ApplicationDetail = Schema<"ApplicationDetail">
export type Assessment = Schema<"Assessment">
export type AssessedRequirement = Schema<"AssessedRequirement">
export type Verdict = Schema<"AssessedVerdict">
export type Integrity = Schema<"Integrity">
type IntegrityFlag = Schema<"IntegrityFlag">

export const VERDICT_META: Record<Verdict, { label: string; icon: LucideIcon; iconClass: string; empty?: string }> = {
  met: { label: "Met", icon: CheckIcon, iconClass: "text-category-strong" },
  partial: { label: "Partly met", icon: ContrastIcon, iconClass: "text-category-moderate" },
  missing: { label: "Missing", icon: XIcon, iconClass: "text-destructive", empty: "No mention found." },
  unverified: {
    label: "No evidence",
    icon: CircleHelpIcon,
    iconClass: "text-muted-foreground",
    empty: "No evidence: the model's quote wasn't in the resume.",
  },
}

/** A must-have counts as shown when it is met or partly met (with a quote from the resume). */
function hasEvidence(requirement: AssessedRequirement): boolean {
  return requirement.verdict === "met" || requirement.verdict === "partial"
}

/** The must-haves that hold a weak or low score down: missing first, then without evidence. */
export function lowReasons(assessment: Assessment): AssessedRequirement[] {
  const musts = assessment.requirements.filter((r) => r.must_have)
  return [...musts.filter((r) => r.verdict === "missing"), ...musts.filter((r) => r.verdict === "unverified")]
}

/** "6 years (3+ asked)", "Not stated (3+ asked)", "6 years", "Not stated". */
export function experienceLine(years: number | null, minYears: number | null): string {
  const rounded = years === null ? null : Math.round(years * 10) / 10
  const stated = rounded === null ? "Not stated" : `${rounded} ${rounded === 1 ? "year" : "years"}`
  return minYears ? `${stated} (${minYears}+ asked)` : stated
}

function RescoreButton({ onRescore, busy }: { onRescore: () => void; busy: boolean }) {
  return (
    <Button variant="outline" size="sm" onClick={onRescore} disabled={busy} className="w-fit">
      <RefreshCwIcon aria-hidden="true" className={cn(busy && "animate-spin motion-reduce:animate-none")} />
      {busy ? "Rescoring…" : "Rescore"}
    </Button>
  )
}

/** A note above a score that needs a rescore: why, and the action for those who may review. */
function RescoreNotice({
  title,
  children,
  target,
  assessmentId,
  canReview,
}: {
  title: string
  children: ReactNode
  target: ApplicationRef
  assessmentId: string | null
  canReview: boolean
}) {
  const { rescore, requesting, waiting } = useRescoreApplication(target, assessmentId)
  return (
    <div className="flex flex-col gap-2 rounded-lg border px-3.5 py-3" data-slot="rescore-notice">
      <p className="text-dense">
        <span className="font-semibold">{title}.</span> <span className="text-ink-2">{children}</span>
      </p>
      {canReview && <RescoreButton onRescore={rescore} busy={requesting || waiting} />}
    </div>
  )
}

/** One requirement's verdict: the mark, the requirement, then its quotes or why there are none. */
function RequirementRow({ requirement }: { requirement: AssessedRequirement }) {
  const meta = VERDICT_META[requirement.verdict]
  const Icon = meta.icon
  return (
    <li className="flex gap-2.5 py-2" data-verdict={requirement.verdict}>
      <Icon className={cn("mt-0.5 size-4 shrink-0", meta.iconClass)} strokeWidth={2.4} aria-hidden="true" />
      <div className="flex min-w-0 flex-col gap-1">
        <p className="font-medium">
          {requirement.text}
          <span className="sr-only">: {meta.label.toLowerCase()}</span>
        </p>
        {requirement.evidence.length > 0 ? (
          // Quotes as blocks, not a nested list: each requirement is one item of its list.
          <div className="flex flex-col gap-1.5">
            {requirement.evidence.map((evidence, index) => (
              <p key={index} className="flex flex-col text-dense" data-slot="evidence">
                <q className="text-ink-2">{evidence.quote}</q>
                <span className="text-xs text-muted-foreground">{evidence.label}</span>
              </p>
            ))}
          </div>
        ) : (
          <p className="text-dense text-muted-foreground">
            {meta.empty ?? (requirement.verdict === "partial" ? "Partly met." : "Met.")}
          </p>
        )}
      </div>
    </li>
  )
}

/** Requirements with their verdicts and quotes, read-only (the decision log shows them too). */
export function RequirementList({ requirements, label }: { requirements: AssessedRequirement[]; label: string }) {
  return (
    <ul aria-label={label} className="flex flex-col divide-y border-y">
      {requirements.map((requirement) => (
        <RequirementRow key={requirement.id} requirement={requirement} />
      ))}
    </ul>
  )
}

/** "Why it scored low": the missing and unproven must-haves of an unlikely or low match. */
function WhyLow({ assessment }: { assessment: Assessment }) {
  const reasons = lowReasons(assessment)
  return (
    <EvaluationBlock title="Why it scored low">
      {reasons.length === 0 ? (
        <p className="text-dense text-ink-2">
          Every must-have has evidence. The nice-to-haves or the years of experience hold the score down.
        </p>
      ) : (
        <ul className="flex flex-col gap-1 text-dense">
          {reasons.map((requirement) => (
            <li key={requirement.id} className="flex gap-2">
              <span className="font-medium">{requirement.text}</span>
              <span className="text-muted-foreground">
                {requirement.verdict === "missing"
                  ? "not found in the resume"
                  : "claimed without a quote from the resume"}
              </span>
            </li>
          ))}
        </ul>
      )}
    </EvaluationBlock>
  )
}

/**
 * The score block of a score from verdicts (spec §4.2): the score and what it
 * was scored against, a stale note with Rescore, "Why it scored low", the
 * must-haves and nice-to-haves with their evidence, and the experience.
 */
export function AssessmentView({
  assessment,
  target,
  canReview,
  summary,
}: {
  assessment: Assessment
  target: ApplicationRef
  canReview: boolean
  /** The application's summary, under the score. */
  summary?: string | null
}) {
  const musts = assessment.requirements.filter((r) => r.must_have)
  const nices = assessment.requirements.filter((r) => !r.must_have)
  const low = assessment.category === "weak_match" || assessment.category === "low_match"
  const shown = musts.filter(hasEvidence).length
  return (
    <div className="flex flex-col gap-5" data-slot="assessment">
      <section aria-label="Score" className="flex flex-col gap-1.5">
        <ScoreHeadline score={assessment.score} category={assessment.category} />
        <p className="text-xs text-muted-foreground">
          Scored against version {assessment.brief_version} of the requirements · {assessment.model}
        </p>
        {summary?.trim() && <p className="max-w-prose text-ink-2">{summary.trim()}</p>}
      </section>
      {assessment.stale && (
        <RescoreNotice
          title="Scored against earlier requirements"
          target={target}
          assessmentId={assessment.id}
          canReview={canReview}
        >
          The campaign&apos;s requirements changed after this score. Rescore to judge it against the current ones.
        </RescoreNotice>
      )}
      {low && <WhyLow assessment={assessment} />}
      <EvaluationBlock title={musts.length ? `Must-haves · ${shown} of ${musts.length} with evidence` : "Must-haves"}>
        {musts.length ? (
          <RequirementList requirements={musts} label="Must-haves" />
        ) : (
          <p className="text-dense text-muted-foreground">No must-haves to judge.</p>
        )}
      </EvaluationBlock>
      {nices.length > 0 && (
        <EvaluationBlock title="Nice-to-haves">
          <RequirementList requirements={nices} label="Nice-to-haves" />
        </EvaluationBlock>
      )}
      <EvaluationBlock title="Experience">
        <p className="text-dense text-ink-2">{experienceLine(assessment.years_of_experience, assessment.min_years)}</p>
      </EvaluationBlock>
    </div>
  )
}

/** Above an older score's breakdown (made before E7-03): it has no evidence; Rescore gives it some. */
export function OlderScoreNotice({ target, canReview }: { target: ApplicationRef; canReview: boolean }) {
  return (
    <RescoreNotice title="Older score: no evidence" target={target} assessmentId={null} canReview={canReview}>
      It was scored before each requirement needed a quote from the resume. Rescore for verdicts with evidence.
    </RescoreNotice>
  )
}

const FLAG_TITLES: Record<IntegrityFlag["kind"], string> = {
  hidden_text: "Hidden text removed",
  instructions: "Instructions aimed at the AI",
}

function FlagList({ flags }: { flags: IntegrityFlag[] }) {
  return (
    <ul className="flex flex-col gap-3">
      {flags.map((flag) => (
        <li key={flag.kind} className="flex flex-col gap-1" data-flag={flag.kind}>
          <p className="text-dense font-semibold">{FLAG_TITLES[flag.kind]}</p>
          <ul className="flex flex-col gap-1.5">
            {flag.excerpts.map((excerpt, index) => (
              <li key={index} className="flex flex-col text-dense">
                <q className="break-words text-ink-2">{excerpt.text}</q>
                <span className="text-xs text-muted-foreground">
                  {[
                    excerpt.page ? `Page ${excerpt.page}` : null,
                    flag.kind === "instructions" ? (excerpt.hidden ? "hidden in the PDF" : "visible in the PDF") : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  )
}

/** Dismiss the flags, with an optional note: a small form opened from the flag. */
function DismissFlags({ target, onDone }: { target: ApplicationRef; onDone: () => void }) {
  const noteId = useId()
  const [note, setNote] = useState("")
  const dismiss = useDismissFlags(target)
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        dismiss.mutate({ note }, { onSuccess: onDone })
      }}
    >
      <Label htmlFor={noteId} className="text-dense">
        Note (optional)
      </Label>
      <Textarea
        id={noteId}
        value={note}
        onChange={(event) => setNote(event.target.value)}
        maxLength={500}
        rows={2}
        placeholder="Why it's fine, for the decision log"
      />
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={dismiss.isPending}>
          {dismiss.isPending ? "Dismissing…" : "Dismiss flags"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onDone} disabled={dismiss.isPending}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

/**
 * The resume's integrity flags, above the score: what was hidden or addressed
 * to the AI, with Dismiss for those who may review. Dismissed flags stay,
 * collapsed. A scanned resume, which couldn't be checked, says so quietly.
 * Nothing shows for a clean or unchecked resume.
 */
export function IntegrityFlags({
  integrity,
  target,
  canReview,
}: {
  integrity: Integrity | null | undefined
  target: ApplicationRef
  canReview: boolean
}) {
  const [dismissing, setDismissing] = useState(false)
  if (!integrity) return null
  if (integrity.flags.length === 0) {
    return integrity.reason === "scanned" ? (
      <p className="text-xs text-muted-foreground">Not checked for hidden text: the resume is a scan, read by OCR.</p>
    ) : null
  }
  if (integrity.dismissed) {
    return (
      <details className="group rounded-lg border px-3.5 py-2.5" data-slot="integrity" data-dismissed="">
        <summary className="flex cursor-pointer list-none items-center gap-2 text-dense text-ink-2 [&::-webkit-details-marker]:hidden">
          <ChevronRightIcon className="size-4 transition-transform group-open:rotate-90" aria-hidden="true" />
          <FlagIcon className="size-4 text-muted-foreground" aria-hidden="true" />
          Integrity flags dismissed
        </summary>
        <div className="mt-2.5">
          <FlagList flags={integrity.flags} />
        </div>
      </details>
    )
  }
  return (
    <section
      aria-label="Integrity"
      data-slot="integrity"
      className="flex flex-col gap-3 rounded-lg border border-category-moderate/50 bg-category-moderate-muted/40 px-3.5 py-3"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex flex-col gap-0.5">
          <h3 className="flex items-center gap-2 text-dense font-semibold">
            <FlagIcon className="size-4 text-category-moderate-foreground" aria-hidden="true" />
            Flagged for a look
          </h3>
          <p className="text-xs text-muted-foreground">A flag doesn&apos;t change the score or the stage.</p>
        </div>
        {canReview && !dismissing && (
          <Button variant="outline" size="sm" className="bg-background" onClick={() => setDismissing(true)}>
            Dismiss
          </Button>
        )}
      </div>
      <FlagList flags={integrity.flags} />
      {dismissing && <DismissFlags target={target} onDone={() => setDismissing(false)} />}
    </section>
  )
}
