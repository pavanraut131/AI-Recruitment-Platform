"use client"

import { ChevronRightIcon } from "lucide-react"
import Link from "next/link"
import { useState, type CSSProperties } from "react"

import { cn } from "@/lib/utils"

import { PIPELINE, PIPELINE_LABELS, stageBreakdown, stageHref, type Campaign, type PipelineKey, type StageCounts } from "./model"
import { SectionHeading } from "./parts"

/**
 * Pipeline: New → Hired across the open campaigns, each a count with a thin
 * bar (its share of the largest stage); "N not a fit" apart at the end. A
 * stage opens the campaigns with someone in it, each leading to that
 * campaign's Candidates tab filtered to the stage. Six across; 3 × 2 on a
 * phone.
 */
export function Pipeline({
  totals,
  campaigns,
  hint,
  queueTotal,
}: {
  totals: StageCounts
  campaigns: readonly Campaign[]
  hint: string
  /** How many of the new ones are in Ready for review. */
  queueTotal: number
}) {
  const [open, setOpen] = useState<PipelineKey | null>(null)
  const max = Math.max(1, ...PIPELINE.map(({ key }) => totals[key]))
  const toggle = (key: PipelineKey) => setOpen((current) => (current === key ? null : key))
  const rows = open ? stageBreakdown(campaigns, open) : []

  return (
    <section aria-labelledby="home-pipeline" className="flex min-w-0 flex-col">
      <SectionHeading
        id="home-pipeline"
        title="Pipeline"
        hint={hint}
        action={
          <button
            type="button"
            className="text-link text-dense"
            aria-expanded={open === "rejected_manual"}
            aria-controls={open === "rejected_manual" ? "home-pipeline-detail" : undefined}
            onClick={() => toggle("rejected_manual")}
          >
            {totals.rejected_manual.toLocaleString("en-GB")} not a fit
          </button>
        }
      />
      <ol className="grid grid-cols-3 border-y sm:grid-cols-6">
        {PIPELINE.map(({ key, label }, index) => {
          const count = totals[key]
          const expanded = open === key
          return (
            <li
              key={key}
              className={cn(
                "relative min-w-0 border-l first:border-l-0",
                index === 3 && "max-sm:border-l-0",
                index >= 3 && "max-sm:border-t",
                // The chevron between stages, on wide screens.
                index > 0 &&
                  "sm:before:absolute sm:before:top-[22px] sm:before:-left-[5px] sm:before:z-10 sm:before:size-2 sm:before:rotate-45 sm:before:border-t sm:before:border-r sm:before:border-input sm:before:bg-background",
              )}
            >
              <button
                type="button"
                aria-expanded={expanded}
                aria-controls={expanded ? "home-pipeline-detail" : undefined}
                onClick={() => toggle(key)}
                className={cn(
                  "flex w-full flex-col items-start gap-0.5 px-4 py-3 text-left transition-colors hover:bg-accent",
                  expanded && "bg-row-active shadow-[inset_0_-2px_0_var(--primary)] hover:bg-row-active",
                )}
              >
                <span className="text-[22px] leading-tight font-semibold tracking-tight">{count.toLocaleString("en-GB")}</span>
                <span className="max-w-full truncate text-dense text-muted-foreground">{label}</span>
                <span aria-hidden="true" className="mt-1.5 block h-[3px] w-full overflow-hidden rounded-full bg-border">
                  <span
                    className={cn("block h-full w-(--share) rounded-full", key === "unreviewed" ? "bg-chart-4" : "bg-chart-2")}
                    style={{ "--share": `${(count / max) * 100}%` } as CSSProperties}
                  />
                </span>
              </button>
            </li>
          )
        })}
      </ol>
      {open && (
        <div id="home-pipeline-detail" role="region" aria-label={`${PIPELINE_LABELS[open]} by campaign`} className="pt-1">
          {rows.length === 0 ? (
            <p className="px-2 py-2.5 text-dense text-muted-foreground">
              Nobody is in {PIPELINE_LABELS[open]} right now.
            </p>
          ) : (
            <ul>
              {rows.map(({ campaign, count }) => (
                <li key={campaign.id}>
                  <Link
                    href={stageHref(campaign.id, open)}
                    className="grid grid-cols-[minmax(0,1fr)_auto_16px] items-center gap-3 border-b px-2 py-2.5 transition-colors hover:bg-accent"
                  >
                    <span className="min-w-0 truncate">
                      {campaign.title} <span className="text-dense text-muted-foreground">· {campaign.client.name}</span>
                    </span>
                    <span className="font-semibold">
                      {count.toLocaleString("en-GB")}
                      <span className="sr-only"> in {PIPELINE_LABELS[open]}</span>
                    </span>
                    <ChevronRightIcon aria-hidden="true" className="size-4 text-muted-foreground" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {open === "unreviewed" && queueTotal > 0 && (
            <p className="px-2 pt-2 text-dense text-muted-foreground">
              {queueTotal === 1
                ? "1 of them is a strong or possible match"
                : `${queueTotal.toLocaleString("en-GB")} of them are strong or possible matches`}
              , listed in Ready for review.
            </p>
          )}
        </div>
      )}
    </section>
  )
}
