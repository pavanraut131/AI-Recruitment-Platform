import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useMutationState,
  useQuery,
  useQueryClient,
  type Mutation,
} from "@tanstack/react-query"
import { useCallback } from "react"
import { toast } from "sonner"

import { api, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys, type ResumeListParams } from "@/lib/api/query-keys"
import { uploadMutationKey, type UploadBatchInput } from "@/lib/uploads/mutation"
import type { UploadResult } from "@/lib/uploads/upload-request"

export type Resume = Schema<"Resume">
export type ResumePage = Schema<"ResumePage">
export type RetryResult = Schema<"RetryResult">

/** Resumes per page of the Uploads list. */
export const RESUME_PAGE_SIZE = 50

/** One page of the campaign's resumes, newest upload first. */
export function resumesListOptions(campaignId: string, params: ResumeListParams) {
  return queryOptions({
    queryKey: queryKeys.resumes.list(campaignId, params),
    queryFn: ({ signal }) =>
      api
        .GET("/campaigns/{campaign_id}/resumes", {
          params: { path: { campaign_id: campaignId }, query: params },
          signal,
        })
        .then(unwrap),
  })
}

/** A page of the Uploads list. Kept live by the workspace's `useCampaignEvents` (cache patches). */
export function useCampaignResumes(campaignId: string, page: number) {
  return useQuery({
    ...resumesListOptions(campaignId, { page, page_size: RESUME_PAGE_SIZE }),
    // Keep the current rows on screen while the next page loads.
    placeholderData: keepPreviousData,
  })
}

/** The campaign's resume counts (all pages): `failed` includes quota-exceeded ones. */
export function useResumeCounts(campaignId: string) {
  return useQuery({
    queryKey: queryKeys.campaigns.detail(campaignId),
    queryFn: ({ signal }) =>
      api.GET("/campaigns/{campaign_id}", { params: { path: { campaign_id: campaignId } }, signal }).then(unwrap),
    select: (campaign) => campaign.counts,
  })
}

/* ── Uploads ────────────────────────────────────────────────────────────── */

// The upload mutation itself is shared with Home (`@/lib/uploads/mutation`).
export { addAcceptedResumes, uploadMutationKey, useUploadResumes, type UploadBatchInput } from "@/lib/uploads/mutation"

/** One upload batch as the Uploads tab shows it. */
export type UploadBatch = {
  mutationId: number
  batchId: string
  files: File[]
  /** `queued`: waiting for an earlier batch; `uploading`: being sent. */
  phase: "queued" | "uploading" | "done" | "error"
  result: UploadResult | undefined
  error: Error | null
}

function toBatch(mutation: Mutation<unknown, Error, unknown>): UploadBatch {
  const { status, isPaused, variables, data, error } = mutation.state
  const input = variables as UploadBatchInput
  return {
    mutationId: mutation.mutationId,
    batchId: input.batchId,
    files: input.files,
    phase:
      status === "success" ? "done" : status === "error" ? "error" : status === "pending" && !isPaused ? "uploading" : "queued",
    result: data as UploadResult | undefined,
    error,
  }
}

/** The campaign's upload batches in the mutation cache, oldest first. */
export function useUploadBatches(campaignId: string): UploadBatch[] {
  return useMutationState({
    filters: { mutationKey: uploadMutationKey(campaignId) },
    select: (mutation) => toBatch(mutation as Mutation<unknown, Error, unknown>),
  })
}

/** Forget finished batches (the list's "Clear"), or the given ones. */
export function useForgetBatches(campaignId: string) {
  const queryClient = useQueryClient()
  return useCallback(
    (mutationIds?: readonly number[]) => {
      const cache = queryClient.getMutationCache()
      for (const mutation of cache.findAll({ mutationKey: uploadMutationKey(campaignId) })) {
        const settled = mutation.state.status === "success" || mutation.state.status === "error"
        if (mutationIds ? mutationIds.includes(mutation.mutationId) : settled) cache.remove(mutation)
      }
    },
    [campaignId, queryClient],
  )
}

/* ── Retry ──────────────────────────────────────────────────────────────── */

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`
}

/**
 * "Retry failed" (`retryFailedResumes`): the campaign's failed and quota-limited
 * resumes are queued again, each from the step it stopped at. The server sends
 * no event for that, so the retried rows are set to Queued here, then the
 * lists and counts are refetched.
 */
export function useRetryFailed(campaignId: string) {
  const queryClient = useQueryClient()
  const listsKey = queryKeys.resumes.campaignLists(campaignId)
  return useMutation<RetryResult, Error, void>({
    mutationFn: () =>
      api
        .POST("/campaigns/{campaign_id}/resumes/retry-failed", { params: { path: { campaign_id: campaignId } } })
        .then(unwrap),
    onSuccess: ({ retried }) => {
      const ids = new Set(retried)
      queryClient.setQueriesData<ResumePage>({ queryKey: listsKey }, (page) =>
        page
          ? {
              ...page,
              items: page.items.map((resume) =>
                ids.has(resume.id)
                  ? { ...resume, status: "pending", error_message: null, retry_count: 0 }
                  : resume,
              ),
            }
          : page,
      )
      if (retried.length === 0) toast.info("Nothing to retry", { description: "No resume has failed." })
      else toast.success(`Retrying ${plural(retried.length, "resume")}`)
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: listsKey })
      void queryClient.invalidateQueries({ queryKey: queryKeys.campaigns.detail(campaignId) })
    },
  })
}
