"use client"

import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Loader2Icon, RefreshCwIcon } from "lucide-react"
import { useEffect, useState } from "react"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { errorMessage } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"

import { rescorePreviewOptions, useRescoreCampaign, type RescorePreview } from "./queries"

/*
 * "Rescore N" on the Candidates tab (E7-05, EPIC-07 §6.6): for the selected
 * candidates, or every candidate whose score is older (no evidence) or was
 * made against earlier requirements. A confirmation says how many and the
 * model calls first: rescoring spends the agency's AI quota, so nothing is
 * rescored automatically.
 */

/** While rescores run, how often the table and the count are read again, and for how long. */
export const RESCORE_REFRESH_MS = 5_000
export const RESCORE_REFRESH_FOR_MS = 120_000

const ALL: readonly string[] = []

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`
}

/** The confirmation's sentence about the cost, from the preview. */
export function rescoreCost({ count, model_calls }: RescorePreview): string {
  const extra = model_calls - count
  const reread = extra > 0 ? ` ${plural(extra, "resume")} ${extra === 1 ? "is" : "are"} read again first.` : ""
  return `This makes ${plural(model_calls, "model call")} on your agency's AI quota.${reread}`
}

/**
 * The confirmation: how many candidates and model calls (asked of the API when
 * it opens), then the rescore. `ids`: the selection; empty: every older or
 * outdated score.
 */
export function RescoreDialog({
  campaignId,
  ids,
  open,
  onOpenChange,
  onDone,
}: {
  campaignId: string
  ids: readonly string[]
  open: boolean
  onOpenChange: (open: boolean) => void
  onDone?: (count: number) => void
}) {
  const preview = useQuery({ ...rescorePreviewOptions(campaignId, ids), enabled: open })
  const rescore = useRescoreCampaign(campaignId)
  const count = preview.data?.count ?? 0

  let body: string
  if (preview.isPending) body = "Counting the candidates to rescore…"
  else if (preview.isError) body = `Could not count them: ${errorMessage(preview.error).title}`
  else if (count === 0) body = "None of them needs a rescore."
  else body = `${rescoreCost(preview.data)} Their current scores stay in the decision log, and no one changes stage.`

  return (
    <AlertDialog open={open} onOpenChange={(next) => !rescore.isPending && onOpenChange(next)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {preview.data ? `Rescore ${plural(count, "candidate")}?` : "Rescore candidates?"}
          </AlertDialogTitle>
          <AlertDialogDescription>{body}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={rescore.isPending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={rescore.isPending || !preview.data || count === 0}
            onClick={(event) => {
              // Stay open until the request is answered.
              event.preventDefault()
              rescore.mutate(
                { ids: [...ids] },
                {
                  onSuccess: (result) => {
                    onOpenChange(false)
                    onDone?.(result.count)
                  },
                },
              )
            }}
          >
            {rescore.isPending && (
              <Loader2Icon data-icon="inline-start" className="animate-spin motion-reduce:animate-none" />
            )}
            {rescore.isPending ? "Rescoring…" : preview.data && count > 0 ? `Rescore ${count}` : "Rescore"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

/**
 * While rescores just asked for are running: refresh the campaign's table and
 * the outdated count every few seconds for two minutes, so new scores appear.
 */
export function useRescoreRefresh(campaignId: string) {
  const queryClient = useQueryClient()
  const [until, setUntil] = useState<number | null>(null)
  useEffect(() => {
    if (until === null) return
    const timer = setInterval(() => {
      if (Date.now() > until) {
        setUntil(null)
        return
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(campaignId) })
      void queryClient.invalidateQueries({ queryKey: queryKeys.applications.rescores(campaignId) })
    }, RESCORE_REFRESH_MS)
    return () => clearInterval(timer)
  }, [until, queryClient, campaignId])
  return {
    running: until !== null,
    start: () => setUntil(Date.now() + RESCORE_REFRESH_FOR_MS),
  }
}

/**
 * Above the table, for those who may review: how many candidates have an older
 * or outdated score, with "Rescore N". Nothing when none has.
 */
export function OutdatedScores({
  campaignId,
  running,
  onRescored,
}: {
  campaignId: string
  /** Rescores asked for are still arriving. */
  running: boolean
  onRescored: () => void
}) {
  const preview = useQuery(rescorePreviewOptions(campaignId))
  const [open, setOpen] = useState(false)
  const count = preview.data?.count ?? 0
  if (count === 0) return null
  return (
    <div
      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3.5 py-2.5 text-dense"
      data-slot="outdated-scores"
    >
      <p className="text-ink-2" aria-live="polite">
        {running
          ? `Rescoring. ${plural(count, "candidate")} still ${count === 1 ? "has" : "have"} an older or outdated score.`
          : `${plural(count, "candidate")} ${count === 1 ? "has" : "have"} an older score, or one made against earlier requirements.`}
      </p>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)} disabled={running}>
        <RefreshCwIcon aria-hidden="true" />
        Rescore {count}
      </Button>
      <RescoreDialog campaignId={campaignId} ids={ALL} open={open} onOpenChange={setOpen} onDone={onRescored} />
    </div>
  )
}
