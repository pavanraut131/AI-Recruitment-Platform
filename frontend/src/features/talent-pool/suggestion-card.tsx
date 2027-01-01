import Link from "next/link"
import { useId } from "react"
import { CheckIcon, ChevronDownIcon, CircleDashedIcon, CopyIcon, MinusIcon, XIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { applicationHref, personHref } from "@/lib/routes"
import { cn } from "@/lib/utils"

import {
  VERDICT_LABELS,
  mustHaveSummary,
  orderedVerdicts,
  type AgentDecision,
  type AgentSuggestion,
  type Verdict,
  type VerdictKind,
} from "./model"

/*
 * One suggestion (EPIC-06-08 §4.2 step 3, §10.3): the person, "3 of 4
 * must-haves with evidence", every requirement with its verdict (a missing
 * must-have as visible as a met one), the quotes behind them, their "why
 * you" line for the message, and Approve or Skip. No bulk approve exists, on
 * purpose: each person is a decision.
 */

export type SuggestionCardProps = {
  suggestion: AgentSuggestion
  campaignId: string
  /** The user may decide (`talent:source`) and the run is waiting for decisions on this card. */
  decidable: boolean
  /** The user may decide and copy messages (`talent:source`), whatever the run's state. */
  canSource: boolean
  /** A decision on this card is being saved. */
  saving: boolean
  decision: AgentDecision | undefined
  /** Who made `decision`: "you", a colleague's name, or `null` when the role can't read the team. */
  decidedBy: string | null
  line: string
  onLineChange: (line: string) => void
  evidenceOpen: boolean
  onToggleEvidence: () => void
  onDecide: (decision: "approve" | "skip") => void
  onCopy: (() => void) | null
}

export function SuggestionCard(props: SuggestionCardProps) {
  const { suggestion, evidenceOpen, onToggleEvidence } = props
  const nameId = useId()
  const lineId = useId()
  const { mustHaves, niceToHaves } = orderedVerdicts(suggestion.verdicts)
  const quotes = suggestion.verdicts.reduce((count, verdict) => count + verdict.evidence.length, 0)
  const person = suggestion.person

  return (
    <article aria-labelledby={nameId} className="flex flex-col gap-4 border-t py-5">
      <header className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <div className="flex min-w-0 flex-col gap-0.5">
          <h3 id={nameId} className="text-section font-semibold">
            {person?.identity_hidden ? (
              // Blind review (E7-08): a label, and no way to the Person's page, which isn't blind.
              <span>{person.name}</span>
            ) : person ? (
              <Link
                href={personHref(person.id)}
                className="rounded-sm hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                {person.name ?? "Unnamed person"}
              </Link>
            ) : (
              <span className="text-muted-foreground">Removed from the talent pool</span>
            )}
          </h3>
          {person?.latest_role && <p className="text-dense text-ink-2">{person.latest_role}</p>}
        </div>
        <p className="text-dense font-medium text-foreground">{mustHaveSummary(suggestion)}</p>
      </header>

      <VerdictList title="Must-haves" verdicts={mustHaves} showEvidence={evidenceOpen} />
      {niceToHaves.length > 0 && (
        <VerdictList title="Nice to have" verdicts={niceToHaves} showEvidence={evidenceOpen} />
      )}

      {quotes > 0 && (
        <div>
          <Button
            variant="ghost"
            size="sm"
            className="-ml-2 text-ink-2"
            aria-expanded={evidenceOpen}
            onClick={onToggleEvidence}
          >
            <ChevronDownIcon data-icon="inline-start" className={cn(evidenceOpen && "rotate-180")} />
            {evidenceOpen ? "Hide evidence" : `Show evidence (${quotes} ${quotes === 1 ? "quote" : "quotes"})`}
          </Button>
        </div>
      )}

      <WhyLine lineId={lineId} {...props} />
      <CardFooter {...props} />
    </article>
  )
}

const VERDICT_STYLE: Record<VerdictKind, { icon: typeof CheckIcon; className: string }> = {
  met: { icon: CheckIcon, className: "text-category-strong-foreground" },
  partial: {
    icon: CircleDashedIcon,
    className: "text-category-moderate-foreground",
  },
  missing: { icon: XIcon, className: "text-destructive" },
  unverified: { icon: MinusIcon, className: "text-muted-foreground" },
}

function VerdictList({ title, verdicts, showEvidence }: { title: string; verdicts: Verdict[]; showEvidence: boolean }) {
  return (
    <section className="flex flex-col gap-2">
      <h4 className="text-xs font-medium text-muted-foreground">{title}</h4>
      <ul className="flex flex-col gap-2">
        {verdicts.map((verdict) => {
          const { icon: Icon, className } = VERDICT_STYLE[verdict.verdict]
          return (
            <li key={verdict.requirement_id} className="flex flex-col gap-1.5">
              <div className="grid grid-cols-[7.5rem_1fr] items-baseline gap-3">
                <span className={cn("inline-flex items-center gap-1.5 text-dense font-semibold", className)}>
                  <Icon aria-hidden="true" className="size-3.5 flex-none translate-y-px" strokeWidth={2.6} />
                  {VERDICT_LABELS[verdict.verdict]}
                </span>
                <span className="font-medium text-foreground">{verdict.requirement}</span>
              </div>
              {showEvidence && verdict.evidence.length > 0 && (
                <ul className="ml-[calc(7.5rem+0.75rem)] flex flex-col gap-2">
                  {verdict.evidence.map((quote, index) => (
                    <li
                      key={`${quote.chunk_id}-${index}`}
                      className="flex flex-col gap-0.5 border-l-2 border-input pl-3"
                    >
                      <blockquote className="text-ink-2 break-words">“{quote.quote}”</blockquote>
                      <span className="text-xs text-muted-foreground">
                        {quote.label} · {quote.verbatim ? "quoted from the resume" : "from the extracted profile"}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

/** The person's "why you" line, for their copy of the message; editable until the card is decided. */
function WhyLine({ lineId, suggestion, decidable, line, onLineChange }: SuggestionCardProps & { lineId: string }) {
  if (!decidable) {
    if (!line) return null
    return (
      <div className="flex flex-col gap-1">
        <span className="text-xs font-medium text-muted-foreground">Why them, in the message</span>
        <p className="text-ink-2 whitespace-pre-line">{line}</p>
      </div>
    )
  }
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={lineId} className="text-xs font-medium text-muted-foreground">
        Why them, in the message
      </label>
      <Textarea
        id={lineId}
        value={line}
        onChange={(event) => onLineChange(event.target.value)}
        rows={2}
        maxLength={500}
        placeholder={suggestion.outreach_line ? undefined : "A line on why they fit (optional)"}
        className="min-h-0 resize-y"
      />
    </div>
  )
}

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
  })
}

function CardFooter({
  suggestion,
  campaignId,
  decidable,
  saving,
  decision,
  decidedBy,
  onDecide,
  onCopy,
}: SuggestionCardProps) {
  const who = decidedBy && decision ? ` by ${decidedBy} · ${shortDate(decision.decided_at)}` : ""
  const name = suggestion.person?.name ?? "this person"
  let status: React.ReactNode = null
  switch (suggestion.status) {
    case "approved":
      status = <>Approved{who}. Adding to Sourced…</>
      break
    case "skipped":
      status = <>Skipped{who}</>
      break
    case "applied":
      status = (
        <>
          <span className="font-medium text-category-strong-foreground">Added to Sourced</span>
          {who}
          {suggestion.application_id && (
            <>
              {" · "}
              <Link
                href={applicationHref(campaignId, suggestion.application_id)}
                className="rounded-sm text-primary underline underline-offset-4 hover:decoration-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                Open in Candidates
              </Link>
            </>
          )}
        </>
      )
      break
    case "already_in_campaign":
      status = "Already in this campaign"
      break
    case "failed":
      status = "Couldn't be added: their resume is no longer available"
      break
    case "cancelled":
      status = "Not decided before the search ended"
      break
    case "pending":
      status = null
  }

  return (
    <footer className="flex flex-wrap items-center justify-between gap-3">
      <p role="status" className="text-dense text-ink-2">
        {status}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        {onCopy && (
          <Button variant="ghost" onClick={onCopy} className="text-ink-2">
            <CopyIcon data-icon="inline-start" />
            Copy for {suggestion.person?.name?.split(/\s+/)[0] ?? "them"}
          </Button>
        )}
        {decidable && suggestion.status !== "skipped" && (
          <Button variant="outline" onClick={() => onDecide("skip")} disabled={saving} aria-label={`Skip ${name}`}>
            Skip
          </Button>
        )}
        {decidable && suggestion.status !== "approved" && (
          <Button onClick={() => onDecide("approve")} disabled={saving} aria-label={`Approve ${name}`}>
            Approve
          </Button>
        )}
      </div>
    </footer>
  )
}
