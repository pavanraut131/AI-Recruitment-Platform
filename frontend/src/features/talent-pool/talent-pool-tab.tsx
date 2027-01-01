"use client"

import Link from "next/link"
import { useState } from "react"
import { toast } from "sonner"
import { Loader2Icon, SearchIcon, SquareIcon } from "lucide-react"
import { useQuery } from "@tanstack/react-query"

import { ErrorState } from "@/components/data-states"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Textarea } from "@/components/ui/textarea"
import type { AgentRunEvent } from "@/lib/api/campaign-events"
import { errorMessage } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"
import { usePermissions } from "@/lib/auth/permissions"
import { useSignedInUser } from "@/lib/auth/session"
import { candidatesHref } from "@/lib/routes"

import { useCancelRun, useDecide, useLatestRun, useRunDetail, useStartRun, useTeamNames } from "./api"
import { BriefSummary } from "./brief-summary"
import { Explainer, ExplainerDisclosure } from "./explainer"
import {
  FIRST_NAME,
  RECRUITER_NAME,
  composeMessage,
  decisionCounts,
  failureTitle,
  firstName,
  isDecidable,
  latestDecisions,
  parseBrief,
  parseQueries,
  progressSteps,
  tabState,
  type AgentRun,
  type AgentRunDetail,
  type AgentSuggestion,
  type TabState,
} from "./model"
import { RunProgress } from "./run-progress"
import { SuggestionCard } from "./suggestion-card"

/**
 * The campaign's Talent pool tab (EPIC-06-08 §4.2–4.3, E8-06): a recruiter
 * runs the rediscovery agent, watches it, reads the evidence and decides,
 * one person at a time. It shows the campaign's newest run in every state
 * (never run, queued, running, waiting for quota, suggestions to decide,
 * completed, no matches, failed, stopped, expired).
 *
 * Who sees what: the workspace shows the tab when the agency has
 * `talent_rediscovery`; a role without `talent:source` (a viewer) reads the
 * runs and their suggestions with no button. Progress arrives on the
 * campaign's event stream, and a moving run is polled as well.
 */
export function TalentPoolTab({ campaignId }: { campaignId: string }) {
  const latest = useLatestRun(campaignId)

  if (latest.isPending) return <TabSkeleton />
  if (latest.isError) {
    return <ErrorState error={latest.error} onRetry={() => void latest.refetch()} retrying={latest.isFetching} />
  }
  if (latest.data === null) return <NeverRun campaignId={campaignId} />
  return <RunView campaignId={campaignId} run={latest.data} />
}

/* ── Starting ─────────────────────────────────────────────── */

function useStart(campaignId: string) {
  const start = useStartRun(campaignId)
  // One key per attempt: a repeated request (the network's, or a double click) starts one run.
  const [key, setKey] = useState(() => crypto.randomUUID())
  return {
    pending: start.isPending,
    error: start.error,
    run: () => start.mutate(key, { onSettled: () => setKey(crypto.randomUUID()) }),
  }
}

function StartButton({ campaignId, label }: { campaignId: string; label: string }) {
  const start = useStart(campaignId)
  return (
    <div className="flex flex-col items-start gap-2">
      <Button onClick={start.run} disabled={start.pending}>
        {start.pending ? (
          <Loader2Icon data-icon="inline-start" className="animate-spin motion-reduce:animate-none" />
        ) : (
          <SearchIcon data-icon="inline-start" />
        )}
        {start.pending ? "Starting…" : label}
      </Button>
      {start.error && <StartError error={start.error} />}
    </div>
  )
}

function StartError({ error }: { error: unknown }) {
  const { title, description } = errorMessage(error)
  return (
    <p role="alert" className="text-dense text-destructive">
      {title}
      {description ? `. ${description}` : ""}
    </p>
  )
}

function NeverRun({ campaignId }: { campaignId: string }) {
  const { can } = usePermissions()
  return (
    <section aria-labelledby="talent-pool-title" className="flex max-w-3xl flex-col gap-5 pt-1">
      <div className="flex flex-col gap-1">
        <h2 id="talent-pool-title" className="text-section font-semibold">
          Find candidates in your talent pool
        </h2>
        <p className="text-ink-2">
          {can("talent:source")
            ? "People who applied to your earlier campaigns may fit this one. The search suggests them, and you decide."
            : "No one has searched the talent pool for this campaign yet."}
        </p>
      </div>
      <Explainer />
      {can("talent:source") && <StartButton campaignId={campaignId} label="Find candidates in your talent pool" />}
    </section>
  )
}

/* ── A run ────────────────────────────────────────────────── */

const HEADINGS: Record<Exclude<TabState, "never_run">, string> = {
  queued: "Waiting to start",
  running: "Searching your talent pool",
  waiting_quota: "Paused for the AI provider's limit",
  deciding: "Suggestions from your talent pool",
  completed: "Search finished",
  no_matches: "No one in your talent pool matches",
  failed: "The search stopped",
  cancelled: "Search stopped",
  expired: "Search expired",
}

function time(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  })
}

function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
  })
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`
}

function RunView({ campaignId, run }: { campaignId: string; run: AgentRun }) {
  const { can } = usePermissions()
  const detail = useRunDetail(run.id)
  const progress = useQuery<AgentRunEvent | null>({
    queryKey: queryKeys.agentRuns.progress(run.id),
    queryFn: () => null,
    enabled: false,
    initialData: null,
  }).data
  // The detail, once loaded, is the fresher copy of the run (events patch both).
  const current: AgentRun = detail.data ?? run
  const state = tabState(current) as Exclude<TabState, "never_run">
  const canSource = can("talent:source")
  const brief = detail.data ? parseBrief(detail.data.brief) : null
  const moving = state === "queued" || state === "running" || state === "waiting_quota"

  return (
    <section aria-labelledby="talent-pool-title" className="flex max-w-4xl flex-col gap-6 pt-1">
      <header className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h2 id="talent-pool-title" className="text-section font-semibold">
            {HEADINGS[state]}
          </h2>
          <p role="status" className="text-ink-2">
            <RunSentence state={state} run={current} detail={detail.data} />
          </p>
        </div>
        {canSource && (
          <div className="flex flex-wrap items-center gap-2">
            {(moving || state === "deciding") && (
              <StopButton campaignId={campaignId} run={current} detail={detail.data} />
            )}
            {(state === "completed" || state === "no_matches" || state === "cancelled" || state === "expired") && (
              <StartButton campaignId={campaignId} label="Search again" />
            )}
          </div>
        )}
      </header>

      {state === "failed" && <Failed campaignId={campaignId} run={current} canSource={canSource} />}

      {moving && (
        <RunProgress steps={progressSteps(current, progress)} rounds={parseQueries(detail.data?.queries ?? null)} />
      )}

      {brief && <BriefSummary brief={brief} />}

      {detail.isError && (
        <ErrorState error={detail.error} onRetry={() => void detail.refetch()} retrying={detail.isFetching} />
      )}

      {detail.data && detail.data.suggestions.length > 0 && (
        <Suggestions campaignId={campaignId} run={detail.data} canSource={canSource} />
      )}

      <ExplainerDisclosure />
    </section>
  )
}

function RunSentence({
  state,
  run,
  detail,
}: {
  state: Exclude<TabState, "never_run">
  run: AgentRun
  detail: AgentRunDetail | undefined
}) {
  const counts = detail ? decisionCounts(detail.suggestions) : null
  switch (state) {
    case "queued":
      return "It starts in a moment. Your agency runs up to 2 searches at a time."
    case "running":
      return run.cancel_requested_at
        ? "Stopping…"
        : "This takes a minute or two. You can leave this page; it carries on."
    case "waiting_quota":
      return run.retry_at
        ? `The AI provider's limit was reached. It carries on at ${time(run.retry_at)}.`
        : "The AI provider's limit was reached. It carries on shortly."
    case "deciding": {
      if (!counts) return `${plural(run.suggestion_count, "suggestion")}, best first.`
      const parts = [
        counts.added > 0 && `${counts.added} added`,
        counts.adding > 0 && `${counts.adding} being added`,
        counts.skipped > 0 && `${counts.skipped} skipped`,
        counts.pending > 0 && `${counts.pending} to decide`,
      ].filter(Boolean)
      const expiry =
        run.expires_at && counts.pending > 0 ? ` Undecided suggestions expire on ${day(run.expires_at)}.` : ""
      return `${plural(counts.total, "suggestion")}, best first: ${parts.join(", ")}.${expiry}`
    }
    case "completed":
      return <Finished campaignId={run.campaign_id} counts={counts} />
    case "no_matches":
      return "It found no one with evidence for the must-haves. Check that the brief's must-haves are what you need, or search again later as your pool grows."
    case "failed":
      return run.finished_at ? `Stopped on ${day(run.finished_at)}.` : "Stopped."
    case "cancelled":
      return counts && counts.added > 0
        ? `${plural(counts.added, "person was", "people were")} added before it stopped; they stay in Sourced.`
        : "It was stopped before anyone was added."
    case "expired":
      return "No one decided within 14 days, so its suggestions were dropped."
  }
}

function Finished({ campaignId, counts }: { campaignId: string; counts: ReturnType<typeof decisionCounts> | null }) {
  if (!counts) return "Every suggestion was decided."
  return (
    <>
      {counts.added > 0 ? `${plural(counts.added, "person", "people")} added to Sourced` : "No one was added"}
      {counts.skipped > 0 && `, ${counts.skipped} skipped`}.{" "}
      {counts.added > 0 && (
        <Link
          href={candidatesHref(campaignId, { stage: "sourced" })}
          className="rounded-sm font-medium text-primary underline underline-offset-4 hover:decoration-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          See them in Candidates
        </Link>
      )}
    </>
  )
}

function Failed({ campaignId, run, canSource }: { campaignId: string; run: AgentRun; canSource: boolean }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 rounded-xl bg-canvas p-5">
      <p className="font-medium text-foreground">{failureTitle(run.error_code)}</p>
      {run.error_detail && <p className="text-ink-2">{run.error_detail}</p>}
      {canSource && <StartButton campaignId={campaignId} label="Try again" />}
    </div>
  )
}

function StopButton({
  campaignId,
  run,
  detail,
}: {
  campaignId: string
  run: AgentRun
  detail: AgentRunDetail | undefined
}) {
  const cancel = useCancelRun(campaignId, run.id)
  const [open, setOpen] = useState(false)
  // Before the detail loads, assume every suggestion is undecided: ask rather than drop them silently.
  const pending = detail ? decisionCounts(detail.suggestions).pending : run.suggestion_count
  const stopping = cancel.isPending || run.cancel_requested_at !== null

  const button = (onClick?: () => void) => (
    <Button variant="outline" onClick={onClick} disabled={stopping}>
      {stopping ? (
        <Loader2Icon data-icon="inline-start" className="animate-spin motion-reduce:animate-none" />
      ) : (
        <SquareIcon data-icon="inline-start" />
      )}
      {stopping ? "Stopping…" : "Stop search"}
    </Button>
  )

  // While it searches, stopping loses nothing decided: no confirmation.
  if (run.status !== "awaiting_approval" || pending === 0) return button(() => cancel.mutate())

  return (
    <AlertDialog open={open} onOpenChange={(next) => !cancel.isPending && setOpen(next)}>
      <AlertDialogTrigger asChild>{button()}</AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Stop this search?</AlertDialogTitle>
          <AlertDialogDescription>
            The {plural(pending, "suggestion")} you haven&apos;t decided {pending === 1 ? "is" : "are"} dropped. People
            already added stay in Sourced.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Keep deciding</AlertDialogCancel>
          <AlertDialogAction onClick={() => cancel.mutate(undefined, { onSettled: () => setOpen(false) })}>
            Stop search
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

/* ── Suggestions and the message ──────────────────────────── */

function Suggestions({ campaignId, run, canSource }: { campaignId: string; run: AgentRunDetail; canSource: boolean }) {
  const me = useSignedInUser()
  const { can } = usePermissions()
  const names = useTeamNames(can("team:read")).data
  const decide = useDecide(campaignId, run.id)
  const decisions = latestDecisions(run.decisions)
  const [template, setTemplate] = useState<string | null>(null)
  const [lines, setLines] = useState<Record<string, string>>({})
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set())
  const recruiterName = me?.user.display_name ?? ""
  const message = template ?? run.outreach_template ?? ""

  const lineOf = (suggestion: AgentSuggestion) =>
    lines[suggestion.id] ?? decisions.get(suggestion.id)?.message ?? suggestion.outreach_line ?? ""

  const decidedBy = (suggestion: AgentSuggestion): string | null => {
    const decision = decisions.get(suggestion.id)
    if (!decision) return null
    if (decision.decided_by_user_id === me?.user.id) return "you"
    return names?.get(decision.decided_by_user_id) ?? null
  }

  const copy = async (suggestion: AgentSuggestion) => {
    const first = firstName(suggestion.person?.name)
    const text = composeMessage(message, {
      firstName: first,
      recruiterName,
      line: lineOf(suggestion),
    })
    try {
      await navigator.clipboard.writeText(text)
      toast.success(`Message for ${first ?? "them"} copied`)
    } catch {
      toast.error("Couldn't copy the message", {
        description: "Select the text and copy it yourself.",
      })
    }
  }

  return (
    <div className="flex flex-col gap-6">
      {run.outreach_template !== null && canSource && (
        <section aria-labelledby="talent-message" className="flex flex-col gap-2 border-t pt-4">
          <h3 id="talent-message" className="text-section font-semibold">
            Message
          </h3>
          <label htmlFor="talent-message-text" className="text-dense text-ink-2">
            A first message to adapt. &ldquo;Copy for&rdquo; on a person fills in {FIRST_NAME}, {RECRUITER_NAME} and
            their line. Edits here aren&apos;t saved: copy before you leave.
          </label>
          <Textarea
            id="talent-message-text"
            value={message}
            onChange={(event) => setTemplate(event.target.value)}
            rows={6}
            className="resize-y"
          />
        </section>
      )}

      <section aria-labelledby="talent-suggestions">
        <h3 id="talent-suggestions" className="sr-only">
          Suggested people, best first
        </h3>
        <ol aria-labelledby="talent-suggestions" className="flex flex-col">
          {run.suggestions.map((suggestion) => (
            <li key={suggestion.id}>
              <SuggestionCard
                suggestion={suggestion}
                campaignId={campaignId}
                canSource={canSource}
                decidable={canSource && isDecidable(run, suggestion)}
                saving={decide.isPending && decide.variables?.suggestion_id === suggestion.id}
                decision={decisions.get(suggestion.id)}
                decidedBy={decidedBy(suggestion)}
                line={lineOf(suggestion)}
                onLineChange={(line) => setLines((all) => ({ ...all, [suggestion.id]: line }))}
                evidenceOpen={opened.has(suggestion.id)}
                onToggleEvidence={() =>
                  setOpened((all) => {
                    const next = new Set(all)
                    if (next.has(suggestion.id)) next.delete(suggestion.id)
                    else next.add(suggestion.id)
                    return next
                  })
                }
                onDecide={(decision) =>
                  decide.mutate({
                    suggestion_id: suggestion.id,
                    decision,
                    evidence_opened: opened.has(suggestion.id),
                    message: decision === "approve" ? lineOf(suggestion).trim() || null : null,
                  })
                }
                onCopy={
                  // Blind review (E7-08): no message for someone you can't see yet.
                  canSource && message && suggestion.person && !suggestion.person.identity_hidden
                    ? () => void copy(suggestion)
                    : null
                }
              />
            </li>
          ))}
        </ol>
      </section>
    </div>
  )
}

/* ── Loading ──────────────────────────────────────────────── */

function TabSkeleton() {
  return (
    <div aria-busy="true" className="flex max-w-4xl flex-col gap-4 pt-1">
      <span className="sr-only">Loading the talent pool search</span>
      <Skeleton className="h-5 w-64" />
      <Skeleton className="h-4 w-96 max-w-full" />
      <Skeleton className="h-32 w-full" />
    </div>
  )
}
