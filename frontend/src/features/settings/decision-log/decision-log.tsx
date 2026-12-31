"use client"

import { ArrowLeftIcon, ScrollTextIcon, TriangleAlertIcon } from "lucide-react"
import Link from "next/link"
import { parseAsInteger, parseAsString, parseAsStringLiteral, useQueryStates } from "nuqs"
import { useMemo } from "react"

import { RequirementList } from "@/components/application/assessment"
import { RequirePermission } from "@/components/auth/no-access"
import { EmptyState, ErrorState } from "@/components/data-states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Skeleton } from "@/components/ui/skeleton"
import type { DecisionLogParams } from "@/lib/api/query-keys"
import { displayName } from "@/lib/applications"
import { applicationHref } from "@/lib/routes"

import { Pager } from "../pager"
import { DECISION_LOG_PAGE_SIZE, TIMELINE_PAGE_SIZE, useDecisionLog, useLogCampaigns } from "../queries"
import { SettingsSection } from "../section"
import {
  actorName,
  describe,
  details,
  formatWhen,
  KIND_LABELS,
  KINDS,
  looksRubberStamped,
  RUBBER_STAMP_MIN_DECISIONS,
  shareText,
  sinceDaysAgo,
  subject,
  type DecisionLog,
  type DecisionLogEntry,
} from "./describe"

/*
 * Settings → Decision log (E7-07, spec EPIC-07 §4.5), for owners and admins
 * (`audit:read`): every score and every person's action, newest first, with
 * how often people went against the AI's ranking (§9.4). A candidate's entries
 * open as their timeline, oldest first. Read-only for everyone: the page sends
 * nothing but GETs.
 */

const PERIODS = { "7": "Last 7 days", "30": "Last 30 days", "90": "Last 90 days" } as const
type Period = keyof typeof PERIODS
const ALL = "all"

/** `?campaign=&kind=&days=&page=`, and `?application=` for a timeline. Defaults stay out of the URL. */
export const decisionLogSearchParams = {
  campaign: parseAsString.withDefault(""),
  kind: parseAsStringLiteral(KINDS),
  days: parseAsStringLiteral(Object.keys(PERIODS) as Period[]),
  page: parseAsInteger.withDefault(1),
  application: parseAsString,
}

export function DecisionLogSettings() {
  return (
    <RequirePermission
      permission="audit:read"
      what="read the decision log"
      who="Owners and admins can."
      back={{ href: "/settings/profile", label: "Go to your profile" }}
    >
      <DecisionLogScreen />
    </RequirePermission>
  )
}

function DecisionLogScreen() {
  const [params, setParams] = useQueryStates(decisionLogSearchParams)
  if (params.application) {
    return <Timeline applicationId={params.application} onBack={() => void setParams({ application: null })} />
  }
  return <Log />
}

/* ── The log ─────────────────────────────────────────────── */

function Log() {
  const [{ campaign, kind, days, page }, setParams] = useQueryStates(decisionLogSearchParams)
  const campaigns = useLogCampaigns()
  const apiParams = useMemo<DecisionLogParams>(
    () => ({
      ...(campaign && { campaign_id: campaign }),
      ...(kind && { kind: [kind] }),
      ...(days && { since: sinceDaysAgo(Number(days)) }),
      page: Math.max(1, page),
      page_size: DECISION_LOG_PAGE_SIZE,
    }),
    [campaign, kind, days, page],
  )
  const log = useDecisionLog(apiParams)
  const campaignTitle = campaigns.data?.items.find((c) => c.id === campaign)?.title
  const filtered = Boolean(campaign || kind || days)

  return (
    <>
      <SettingsSection
        id="decision-log-summary-heading"
        title="Decisions against the AI"
        description={
          <>
            A decision is marking someone not a fit, or moving them to a phone screen or later. It goes against the AI
            when a strong match is marked not a fit, or an unlikely or low match is moved on. Some disagreement is a
            good sign: people are reading the evidence, not just the ranking.
          </>
        }
      >
        {log.data ? (
          <Summary disagreement={log.data.disagreement} scope={campaign ? (campaignTitle ?? "this campaign") : null} />
        ) : log.isError ? null : (
          <Skeleton className="h-16 w-full max-w-2xl" />
        )}
      </SettingsSection>

      <SettingsSection
        id="decision-log-heading"
        title="Every score and action"
        description="Newest first. Nobody can change or delete these records, owners included."
      >
        <div className="flex flex-wrap items-end gap-3" role="group" aria-label="Filter the log">
          <Filter
            id="decision-log-campaign"
            label="Campaign"
            value={campaign || ALL}
            onChange={(value) => void setParams({ campaign: value === ALL ? null : value, page: null })}
            options={[
              { value: ALL, label: "Every campaign" },
              ...(campaigns.data?.items ?? []).map((c) => ({ value: c.id, label: c.title })),
            ]}
            className="w-60"
          />
          <Filter
            id="decision-log-kind"
            label="What"
            value={kind ?? ALL}
            onChange={(value) =>
              void setParams({ kind: value === ALL ? null : (value as (typeof KINDS)[number]), page: null })
            }
            options={[{ value: ALL, label: "Everything" }, ...KINDS.map((k) => ({ value: k, label: KIND_LABELS[k] }))]}
            className="w-48"
          />
          <Filter
            id="decision-log-days"
            label="When"
            value={days ?? ALL}
            onChange={(value) => void setParams({ days: value === ALL ? null : (value as Period), page: null })}
            options={[
              { value: ALL, label: "Any time" },
              ...(Object.keys(PERIODS) as Period[]).map((p) => ({ value: p, label: PERIODS[p] })),
            ]}
            className="w-40"
          />
        </div>
        {log.isPending ? (
          <EntriesSkeleton />
        ) : log.isError ? (
          <ErrorState error={log.error} onRetry={() => void log.refetch()} retrying={log.isFetching} />
        ) : log.data.items.length === 0 ? (
          <EmptyState
            icon={ScrollTextIcon}
            title={filtered ? "Nothing matches these filters" : "Nothing recorded yet"}
            description={
              filtered
                ? "Try another campaign or period."
                : "Scores and people's decisions on candidates appear here as they happen."
            }
            className="py-10"
          />
        ) : (
          <>
            <EntryList
              entries={log.data.items}
              label="Decision log"
              onOpen={(entry) => void setParams({ application: entry.application.id })}
            />
            <Pager
              label="Decision log pages"
              page={page}
              pageSize={DECISION_LOG_PAGE_SIZE}
              total={log.data.total}
              shown={log.data.items.length}
              noun="entry"
              onPage={(next) => void setParams({ page: next === 1 ? null : next })}
            />
          </>
        )}
      </SettingsSection>
    </>
  )
}

function Filter({
  id,
  label,
  value,
  onChange,
  options,
  className,
}: {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string }[]
  className?: string
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <span id={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </span>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger size="sm" className={className} aria-labelledby={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  )
}

/* ── The summary ─────────────────────────────────────────── */

function Summary({ disagreement, scope }: { disagreement: DecisionLog["disagreement"]; scope: string | null }) {
  const { current, previous } = disagreement
  const now = shareText(current)
  const before = shareText(previous)
  return (
    <div className="flex max-w-2xl flex-col gap-3" data-slot="disagreement">
      <dl className="grid gap-x-10 gap-y-3 sm:grid-cols-2">
        <div className="flex flex-col gap-0.5">
          <dt className="text-dense text-muted-foreground">Last 30 days{scope ? `, ${scope}` : ""}</dt>
          <dd className="text-section font-semibold tabular-nums">{now ?? "No decisions"}</dd>
        </div>
        <div className="flex flex-col gap-0.5">
          <dt className="text-dense text-muted-foreground">The 30 days before</dt>
          <dd className="text-section font-semibold text-ink-2 tabular-nums">{before ?? "No decisions"}</dd>
        </div>
      </dl>
      {looksRubberStamped(current) && (
        <p className="flex gap-2 rounded-lg border px-3.5 py-3 text-dense" role="note">
          <TriangleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-category-moderate" />
          <span>
            <span className="font-semibold">Nobody has gone against the AI in 30 days</span>{" "}
            <span className="text-ink-2">
              ({current.decisions} decisions, at least {RUBBER_STAMP_MIN_DECISIONS} make this worth a look). That can
              mean the ranking is being approved without reading the evidence.
            </span>
          </span>
        </p>
      )}
    </div>
  )
}

/* ── Entries ─────────────────────────────────────────────── */

function EntryList({
  entries,
  label,
  onOpen,
}: {
  entries: DecisionLogEntry[]
  label: string
  /** Opens the entry's candidate's timeline; leave out inside a timeline. */
  onOpen?: (entry: DecisionLogEntry) => void
}) {
  return (
    <ol aria-label={label} className="flex flex-col divide-y border-y">
      {entries.map((entry) => (
        <Entry key={entry.id} entry={entry} onOpen={onOpen} />
      ))}
    </ol>
  )
}

function Entry({ entry, onOpen }: { entry: DecisionLogEntry; onOpen?: (entry: DecisionLogEntry) => void }) {
  const assessment = entry.assessment
  return (
    <li className="flex flex-col gap-1.5 py-3 sm:flex-row sm:gap-6" data-kind={entry.kind} data-entry={entry.id}>
      <time dateTime={entry.occurred_at} className="w-36 shrink-0 text-dense text-muted-foreground tabular-nums">
        {formatWhen(entry.occurred_at)}
      </time>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>
            <span className="font-semibold">{actorName(entry)}</span> <span>{describe(entry)}</span>
          </span>
          {entry.against_ai && (
            <Badge variant="outline" className="font-normal">
              Against the AI
            </Badge>
          )}
        </p>
        {onOpen && (
          <p className="text-dense">
            <Button variant="link" className="h-auto p-0 text-dense" onClick={() => onOpen(entry)}>
              {subject(entry)}
            </Button>
          </p>
        )}
        {details(entry).map((line) => (
          <p key={line} className="text-dense text-ink-2">
            {line}
          </p>
        ))}
        {entry.note && (
          <blockquote className="border-l-2 pl-3 text-dense text-ink-2">
            <q>{entry.note}</q>
          </blockquote>
        )}
        {assessment && assessment.requirements.length > 0 && (
          <details className="group text-dense">
            <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
              Verdicts and evidence
            </summary>
            <div className="flex flex-col gap-3 pt-2">
              {assessment.requirements.some((r) => r.must_have) && (
                <RequirementList requirements={assessment.requirements.filter((r) => r.must_have)} label="Must-haves" />
              )}
              {assessment.requirements.some((r) => !r.must_have) && (
                <RequirementList
                  requirements={assessment.requirements.filter((r) => !r.must_have)}
                  label="Nice-to-haves"
                />
              )}
            </div>
          </details>
        )}
      </div>
    </li>
  )
}

function EntriesSkeleton() {
  return (
    <div className="border-y" aria-busy="true" aria-label="Loading">
      {Array.from({ length: 4 }, (_, index) => (
        <div key={index} className="flex gap-6 border-b py-3 last:border-b-0">
          <Skeleton className="h-4 w-32" />
          <div className="flex flex-1 flex-col gap-1.5">
            <Skeleton className="h-4 w-80" />
            <Skeleton className="h-3 w-52" />
          </div>
        </div>
      ))}
    </div>
  )
}

/* ── A candidate's timeline ──────────────────────────────── */

function Timeline({ applicationId, onBack }: { applicationId: string; onBack: () => void }) {
  const log = useDecisionLog({ application_id: applicationId, oldest_first: true, page_size: TIMELINE_PAGE_SIZE })
  const first = log.data?.items[0]
  const name = first ? displayName(first.application.person.name) : null

  return (
    <SettingsSection
      id="decision-log-timeline-heading"
      title={name ? `Timeline: ${name}` : "Timeline"}
      description={
        first ? (
          <>
            Everything recorded on this application to {first.application.campaign.title}, oldest first.{" "}
            <Link
              href={applicationHref(first.application.campaign.id, first.application.id)}
              className="underline underline-offset-4"
            >
              Open it in the campaign
            </Link>
          </>
        ) : (
          "Everything recorded on this application, oldest first."
        )
      }
      action={
        <Button variant="outline" size="sm" onClick={onBack}>
          <ArrowLeftIcon data-icon="inline-start" />
          Back to the log
        </Button>
      }
    >
      {log.isPending ? (
        <EntriesSkeleton />
      ) : log.isError ? (
        <ErrorState error={log.error} onRetry={() => void log.refetch()} retrying={log.isFetching} />
      ) : log.data.items.length === 0 ? (
        <EmptyState
          icon={ScrollTextIcon}
          title="Nothing recorded for this application"
          description="It may have been deleted, or nothing has happened to it yet."
          className="py-10"
        />
      ) : (
        <>
          <EntryList entries={log.data.items} label="Timeline" />
          {log.data.total > log.data.items.length && (
            <p className="text-dense text-muted-foreground">
              Showing the first {log.data.items.length} of {log.data.total} entries.
            </p>
          )}
        </>
      )}
    </SettingsSection>
  )
}
