import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query"

import type { Schema } from "@/lib/api/client"
import { queryKeys, type ResumeListParams } from "@/lib/api/query-keys"

import { postUpload, type UploadResult } from "./upload-request"
import { uploadProgress } from "./upload-progress"

/*
 * The upload of resumes to a campaign (`uploadResumes`), shared by the Uploads
 * tab's dropzone and Home's campaign cards (drop PDFs on a card). Both send
 * through the same mutation key and scope, so a drop on Home shows up in the
 * campaign's Uploads tab like one made there, and batches never overlap.
 */

type Resume = Schema<"Resume">
type ResumePage = Schema<"ResumePage">

/** What one upload request sends: up to `MAX_FILES_PER_BATCH` files and `MAX_UPLOAD_REQUEST_MB` (`toBatches`). */
export type UploadBatchInput = { batchId: string; files: File[] }

/** The mutation key of a campaign's upload batches (a mutation key, so not in `queryKeys`). */
export function uploadMutationKey(campaignId: string) {
  return ["uploads", campaignId] as const
}

let batchSequence = 0
/** A new batch id (the key of a batch's progress, and of its rows in the Uploads tab). */
export function nextUploadBatchId(): string {
  batchSequence += 1
  return `batch-${batchSequence}`
}

/** Finished batches stay listed this long after the Uploads tab stops showing them. */
const UPLOAD_GC_MS = 30 * 60_000

/** After an upload, refetch what it changed. */
function invalidateAfterUpload(queryClient: QueryClient, campaignId: string): void {
  void queryClient.invalidateQueries({ queryKey: queryKeys.resumes.campaignLists(campaignId) })
  void queryClient.invalidateQueries({ queryKey: queryKeys.campaigns.detail(campaignId) })
  void queryClient.invalidateQueries({ queryKey: queryKeys.campaigns.lists() })
  void queryClient.invalidateQueries({ queryKey: queryKeys.home.all })
}

/**
 * Put newly accepted resumes at the top of the cached first pages, so they show
 * at once (the refetch that follows replaces the page). A resume the page
 * already holds (its first event arrived before the upload's response) is kept
 * as it is: the cached copy is the newer one.
 */
export function addAcceptedResumes(queryClient: QueryClient, campaignId: string, accepted: readonly Resume[]): void {
  if (accepted.length === 0) return
  for (const [key, page] of queryClient.getQueriesData<ResumePage>({
    queryKey: queryKeys.resumes.campaignLists(campaignId),
  })) {
    const params = (key[3] ?? {}) as ResumeListParams
    if (!page || (params.page ?? 1) !== 1 || params.status?.length) continue
    const known = new Set(page.items.map((resume) => resume.id))
    const fresh = accepted.filter((resume) => !known.has(resume.id))
    queryClient.setQueryData<ResumePage>(key, {
      ...page,
      items: [...fresh, ...page.items].slice(0, page.page_size),
      total: page.total + fresh.length,
    })
  }
}

/**
 * Upload a batch of resumes (`uploadResumes`). Every batch of a campaign runs
 * in one mutation `scope`, so batches are sent one at a time, in order; the
 * ones waiting are `isPaused`, shown as Queued. The batches live in the
 * mutation cache, so they keep going (and keep their result) when the screen
 * that started them is unmounted. Errors are not toasted globally: the Uploads
 * tab shows them on the batch's rows, Home in its own toast.
 */
export function useUploadResumes(campaignId: string) {
  const queryClient = useQueryClient()
  return useMutation<UploadResult, Error, UploadBatchInput>({
    mutationKey: uploadMutationKey(campaignId),
    scope: { id: `uploads:${campaignId}` },
    gcTime: UPLOAD_GC_MS,
    meta: { errorToast: false },
    mutationFn: ({ batchId, files }) =>
      postUpload(campaignId, files, {
        onProgress: (fraction) => uploadProgress.set(batchId, fraction),
      }).finally(() => uploadProgress.delete(batchId)),
    onSuccess: (result) => addAcceptedResumes(queryClient, campaignId, result.accepted),
    // Not awaited: the next batch need not wait for the refetch.
    onSettled: () => invalidateAfterUpload(queryClient, campaignId),
  })
}
