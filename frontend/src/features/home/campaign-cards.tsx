"use client"

import { LoaderCircleIcon, UploadIcon } from "lucide-react"
import Link from "next/link"
import { useCallback, useEffect, useState, type CSSProperties } from "react"
import { useDropzone, type FileRejection } from "react-dropzone"

import { Button } from "@/components/ui/button"
import type { Schema } from "@/lib/api/client"
import { campaignHref } from "@/lib/routes"
import { PDF_ACCEPT } from "@/lib/uploads/limits"
import { checkFile } from "@/lib/uploads/validate"
import { cn } from "@/lib/utils"

import { QUIET_DAYS, type Campaign } from "./model"
import { SectionHeading } from "./parts"
import { campaignLegend, campaignStack, campaignSubline, lastProcessedPhrase, plural } from "./summary"
import { useHomeUpload } from "./use-home-upload"

/** Opens a campaign card's file chooser (Home's "Upload resumes" actions use the card's). */
export type OpenPicker = () => void

/**
 * Whether files are being dragged over the window, and how many: while they
 * are, every campaign card shows that it takes a drop (spec §4, H2). Counts
 * enter and leave events, since each child element fires its own.
 */
function useFileDrag(): { dragging: boolean; count: number } {
  const [state, setState] = useState({ dragging: false, count: 0 })
  useEffect(() => {
    let depth = 0
    const hasFiles = (event: DragEvent) => Array.from(event.dataTransfer?.types ?? []).includes("Files")
    const reset = () => {
      depth = 0
      setState({ dragging: false, count: 0 })
    }
    const onEnter = (event: DragEvent) => {
      if (!hasFiles(event)) return
      depth += 1
      setState({ dragging: true, count: event.dataTransfer?.items.length ?? 0 })
    }
    const onLeave = (event: DragEvent) => {
      if (!hasFiles(event)) return
      depth = Math.max(0, depth - 1)
      if (depth === 0) reset()
    }
    window.addEventListener("dragenter", onEnter)
    window.addEventListener("dragleave", onLeave)
    window.addEventListener("drop", reset)
    window.addEventListener("dragend", reset)
    return () => {
      window.removeEventListener("dragenter", onEnter)
      window.removeEventListener("dragleave", onLeave)
      window.removeEventListener("drop", reset)
      window.removeEventListener("dragend", reset)
    }
  }, [])
  return state
}

/**
 * The open campaigns (side column): each a card with its client, applicants
 * and its pipeline as a stacked bar (chart greens: new grey, in progress
 * mid-green, offer and hired accent; the track is not a fit), its legend in
 * words. Every card takes PDFs dropped from the desktop, and has an Upload
 * button (on hover with a mouse, always on touch). Under the list: uploads
 * in progress, or when the last one finished.
 */
export function OpenCampaigns({
  campaigns,
  anyCampaign,
  processing,
  canUpload,
  now,
  registerPicker,
}: {
  campaigns: readonly Campaign[]
  /** Whether any campaign exists, closed or archived included. */
  anyCampaign: boolean
  processing: Schema<"HomeProcessing">
  canUpload: boolean
  now: Date
  registerPicker: (campaignId: string, open: OpenPicker | null) => void
}) {
  const drag = useFileDrag()
  return (
    <section aria-labelledby="home-campaigns" className="flex min-w-0 flex-col">
      <SectionHeading
        id="home-campaigns"
        title="Open campaigns"
        action={
          anyCampaign && (
            <Link href="/campaigns" className="text-link text-dense">
              All campaigns
            </Link>
          )
        }
      />
      {campaigns.length === 0 ? (
        <p className="rounded-[10px] border border-dashed border-input bg-canvas p-4 text-ink-2">
          {anyCampaign ? (
            <>
              No open campaigns. Closed and archived ones are on the{" "}
              <Link href="/campaigns" className="text-link">
                Campaigns
              </Link>{" "}
              page.
            </>
          ) : (
            "No campaigns yet. Once you create one, it shows here with its pipeline, and you can drop resumes on it."
          )}
        </p>
      ) : (
        <>
          <ul className="-mx-3 flex flex-col gap-1">
            {campaigns.map((campaign) => (
              <CampaignCard
                key={campaign.id}
                campaign={campaign}
                canUpload={canUpload}
                now={now}
                dragCount={drag.dragging ? drag.count : null}
                registerPicker={registerPicker}
              />
            ))}
          </ul>
          <ProcessingLine processing={processing} canUpload={canUpload} now={now} />
        </>
      )}
    </section>
  )
}

const STACK_CLASS = { fresh: "bg-chart-4", progress: "bg-chart-2", closing: "bg-chart-1" } as const

function CampaignCard({
  campaign,
  canUpload,
  now,
  dragCount,
  registerPicker,
}: {
  campaign: Campaign
  canUpload: boolean
  now: Date
  /** Files being dragged over the window (`null`: none). */
  dragCount: number | null
  registerPicker: (campaignId: string, open: OpenPicker | null) => void
}) {
  const { counts } = campaign
  const { send } = useHomeUpload(campaign)
  const onDrop = useCallback(
    (accepted: File[], rejections: FileRejection[]) =>
      send(
        accepted,
        rejections.map(({ file, errors }) => ({ file, reason: checkFile(file) ?? errors[0]?.message ?? "Not accepted" })),
      ),
    [send],
  )
  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    onDrop,
    disabled: !canUpload,
    multiple: true,
    noClick: true,
    noKeyboard: true,
    // The server's own checks and wording, as in the Uploads tab's dropzone.
    validator: (file) => {
      const reason = checkFile(file)
      return reason ? { code: "hireflow-check", message: reason } : null
    },
  })
  useEffect(() => {
    if (!canUpload) return
    registerPicker(campaign.id, open)
    return () => registerPicker(campaign.id, null)
  }, [campaign.id, canUpload, open, registerPicker])

  const stack = campaignStack(counts.by_stage)
  const legend = campaignLegend(counts.by_stage)
  const dragging = canUpload && dragCount !== null
  const over = dragging && isDragActive
  const share = (count: number) => `${stack.total > 0 ? (count / stack.total) * 100 : 0}%`

  return (
    <li data-campaign={campaign.id}>
      <div
        {...getRootProps({
          className: cn(
            "group/card relative flex flex-col gap-1.5 rounded-[10px] border border-transparent p-3 transition-colors focus-within:bg-accent hover:bg-accent",
            dragging && "border-dashed border-input",
            over && "border-[1.5px] border-primary",
          ),
        })}
        data-drop-over={over || undefined}
      >
        <input {...getInputProps({ accept: PDF_ACCEPT })} aria-label={`PDF resumes for ${campaign.title}`} />
        <div className="flex min-w-0 items-baseline gap-2.5">
          <Link
            href={campaignHref(campaign.id)}
            className="min-w-0 truncate font-semibold outline-none after:absolute after:inset-0 after:rounded-[10px] focus-visible:underline"
            title={campaign.title}
          >
            {campaign.title}
          </Link>
          <span
            className={cn(
              "ml-auto shrink-0 text-xs text-muted-foreground",
              canUpload && "desk:group-hover/card:invisible desk:group-focus-within/card:invisible",
            )}
          >
            {plural(counts.applications, "applicant")}
          </span>
        </div>
        <p className="truncate text-dense text-muted-foreground">
          {campaignSubline(campaign, now, QUIET_DAYS)}
          {counts.failed > 0 && <span className="text-destructive"> · {counts.failed} couldn&apos;t be read</span>}
        </p>
        {stack.total > 0 && (
          <>
            {/* Decorative: the legend below says the numbers. */}
            <span aria-hidden="true" className="mt-0.5 flex h-1.5 gap-0.5 overflow-hidden rounded-full bg-border">
              {(["fresh", "progress", "closing"] as const)
                .filter((key) => stack[key] > 0)
                .map((key) => (
                  <span
                    key={key}
                    data-segment={key}
                    className={cn("h-full w-(--share)", STACK_CLASS[key])}
                    style={{ "--share": share(stack[key]) } as CSSProperties}
                  />
                ))}
            </span>
            {legend.length > 0 && (
              <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-ink-2">
                {legend.map(({ key, label }) => (
                  <span key={key} className="inline-flex items-center gap-1.5">
                    <span aria-hidden="true" className={cn("size-2 rounded-[2px]", STACK_CLASS[key])} />
                    {label}
                  </span>
                ))}
              </p>
            )}
          </>
        )}
        {counts.in_progress > 0 ? (
          <p className="flex items-center gap-2 text-xs text-ink-2">
            <LoaderCircleIcon className="size-3.5 animate-spin text-primary motion-reduce:animate-none" aria-hidden="true" />
            Reading and scoring {plural(counts.in_progress, "resume")}
          </p>
        ) : (
          stack.total === 0 && (
            <p className="text-dense text-muted-foreground">
              {canUpload ? "No resumes yet. Drop them here or upload them." : "No resumes yet."}
            </p>
          )
        )}
        {canUpload && !dragging && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={open}
            aria-label={`Upload resumes to ${campaign.title}`}
            className="relative z-10 self-start bg-background desk:absolute desk:top-2 desk:right-2 desk:opacity-0 desk:group-focus-within/card:opacity-100 desk:group-hover/card:opacity-100"
          >
            <UploadIcon aria-hidden="true" />
            Upload
          </Button>
        )}
        {over && (
          <div
            aria-hidden="true"
            className="absolute inset-0 z-20 flex items-center justify-center gap-2 rounded-[10px] bg-primary-soft p-3 text-center font-semibold text-primary"
          >
            <UploadIcon className="size-4 shrink-0" />
            Drop to upload {dragCount ? `${plural(dragCount, "resume")} ` : ""}to {campaign.title}
          </div>
        )}
      </div>
    </li>
  )
}

/** Under the cards: uploads in progress, or when the last one finished; and that cards take drops. */
function ProcessingLine({
  processing,
  canUpload,
  now,
}: {
  processing: Schema<"HomeProcessing">
  canUpload: boolean
  now: Date
}) {
  const { total, last_processed_at: last } = processing
  return (
    <div aria-label="Processing" role="group" className="mt-2.5 flex flex-col gap-1 text-dense text-muted-foreground">
      {total > 0 ? (
        <p className="flex items-center gap-2">
          <LoaderCircleIcon className="size-3.5 shrink-0 animate-spin text-primary motion-reduce:animate-none" aria-hidden="true" />
          {plural(total, "resume")} {total === 1 ? "is" : "are"} being read and scored.
        </p>
      ) : (
        last && (
          <p className="flex items-center gap-2">
            <span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-primary" />
            All uploads processed, last one {lastProcessedPhrase(last, now)}.
          </p>
        )
      )}
      {canUpload && (
        <p className="flex items-center gap-2">
          <UploadIcon className="size-3.5 shrink-0" aria-hidden="true" />
          Drag resumes onto a campaign to upload them.
        </p>
      )}
    </div>
  )
}
