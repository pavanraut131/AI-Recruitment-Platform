"use client"

import * as React from "react"
import { formatDistanceToNowStrict } from "date-fns"
import { CircleAlertIcon, Loader2Icon, RotateCwIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { usePermissions } from "@/lib/auth/permissions"

import { useCampaignBrief, useRetryCampaignBrief, type JudgedRequirements } from "../api"

type Requirement = JudgedRequirements["must_haves"][number]

/**
 * "What candidates are judged on" (spec EPIC-07 §4.1): the campaign's brief as
 * the AI read it from the role, description and required skills. Requirements
 * no resume is judged on (the right to work) are listed under "Check
 * yourself"; requirements that select on a protected attribute under "Not
 * used". While a new version is being read the card says so and checks again;
 * when reading failed, a recruiter can retry.
 */
export function JudgedRequirementsCard({ campaignId }: { campaignId: string }) {
  const { can } = usePermissions()
  const brief = useCampaignBrief(campaignId)
  const retry = useRetryCampaignBrief(campaignId)
  const data = brief.data
  const canWrite = can("campaign:write")

  return (
    <section aria-labelledby="judged-requirements-heading" className="flex flex-col gap-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="judged-requirements-heading" className="text-section font-semibold">
          What candidates are judged on
        </h2>
        {data?.version != null && data.updated_at && (
          <span className="text-dense text-muted-foreground">
            Version {data.version} · updated{" "}
            <time dateTime={data.updated_at} title={new Date(data.updated_at).toLocaleString("en-GB")}>
              {formatDistanceToNowStrict(new Date(data.updated_at), { addSuffix: true })}
            </time>
          </span>
        )}
      </div>

      {brief.isPending ? (
        <p className="text-ink-2">Loading the requirements…</p>
      ) : brief.isError ? (
        <p className="text-ink-2">The requirements couldn’t be loaded. Reload the page to try again.</p>
      ) : (
        <>
          <BriefStatusNote brief={data!} canWrite={canWrite} retry={retry} />
          {data!.version != null && <RequirementRows brief={data!} />}
          {canWrite && data!.version != null && (
            <p className="text-dense text-muted-foreground">
              To change them, edit the role, description or required skills below.
            </p>
          )}
        </>
      )}
    </section>
  )
}

function BriefStatusNote({
  brief,
  canWrite,
  retry,
}: {
  brief: JudgedRequirements
  canWrite: boolean
  retry: ReturnType<typeof useRetryCampaignBrief>
}) {
  const retryButton = canWrite && (
    <Button size="sm" variant="outline" onClick={() => retry.mutate()} disabled={retry.isPending}>
      {retry.isPending ? (
        <Loader2Icon data-icon="inline-start" className="animate-spin motion-reduce:animate-none" />
      ) : (
        <RotateCwIcon data-icon="inline-start" />
      )}
      {brief.status === "failed" ? "Retry" : "Read the requirements"}
    </Button>
  )

  if (brief.status === "reading") {
    return (
      <p role="status" className="flex items-center gap-2 text-ink-2">
        <Loader2Icon aria-hidden className="size-4 animate-spin motion-reduce:animate-none" />
        {brief.version == null
          ? "Reading the requirements…"
          : "Reading the new requirements… Until then, candidates are judged on the version below."}
      </p>
    )
  }
  if (brief.status === "failed") {
    return (
      <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-md bg-destructive/10 p-3">
        <p className="flex items-start gap-2 text-destructive">
          <CircleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
          <span>
            Couldn’t read the requirements.{" "}
            {brief.fallback
              ? "Until they are read, candidates are judged on the required skills alone."
              : "Until they are read, candidates are judged on the version below."}
          </span>
        </p>
        {retryButton}
      </div>
    )
  }
  if (brief.version == null || !brief.current) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-ink-2">
          {brief.version == null
            ? "The requirements haven’t been read yet."
            : "These were read from earlier requirements."}
        </p>
        {retryButton}
      </div>
    )
  }
  return null
}

function RequirementRows({ brief }: { brief: JudgedRequirements }) {
  const judged = (items: Requirement[]) => items.filter((r) => r.judged).map((r) => r.text)
  const checkYourself = [...brief.must_haves, ...brief.nice_to_haves].filter((r) => !r.judged).map((r) => r.text)
  const mustHaves = judged(brief.must_haves)
  const niceToHaves = judged(brief.nice_to_haves)

  const rows: { label: string; value: React.ReactNode }[] = [
    { label: "Must-haves", value: mustHaves.length > 0 ? mustHaves.join(" · ") : <None /> },
    ...(niceToHaves.length > 0 ? [{ label: "Nice-to-haves", value: niceToHaves.join(" · ") }] : []),
    ...(brief.min_years != null ? [{ label: "Experience", value: `${brief.min_years}+ years` }] : []),
    ...(checkYourself.length > 0 ? [{ label: "Check yourself", value: checkYourself.join(" · ") }] : []),
    ...(brief.set_aside.length > 0
      ? [
          {
            label: "Not used",
            value: (
              <ul className="flex flex-col gap-0.5">
                {brief.set_aside.map((item) => (
                  <li key={item.text}>
                    “{item.text}” ({item.attribute.replaceAll("_", " ")} is a protected attribute)
                  </li>
                ))}
              </ul>
            ),
          },
        ]
      : []),
  ]

  return (
    <dl aria-label="Requirements" className="flex flex-col">
      {rows.map(({ label, value }) => (
        <div key={label} className="grid gap-1 border-t py-2 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-4">
          <dt className="text-dense font-semibold text-muted-foreground">{label}</dt>
          <dd className="min-w-0 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function None() {
  return <span className="text-muted-foreground">None</span>
}
