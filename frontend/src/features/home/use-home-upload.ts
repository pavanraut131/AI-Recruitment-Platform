"use client"

import { useRouter } from "next/navigation"
import { useCallback } from "react"
import { toast } from "sonner"

import { problemSentence } from "@/lib/forms"
import { campaignHref } from "@/lib/routes"
import { nextUploadBatchId, useUploadResumes } from "@/lib/uploads/mutation"
import { checkFile, toBatches } from "@/lib/uploads/validate"

import { plural } from "./summary"

/** One file the client checks turned away, with the server's reason. */
export type RejectedFile = { file: File; reason: string }

/**
 * Upload resumes to one campaign from Home (a drop on its card, or its Upload
 * button): the Uploads tab's own mutation and checks (`@/lib/uploads`), so the
 * batches show up in that campaign's Uploads tab too. Home has no list of
 * rows, so it says what happened in toasts: what is uploading (with a link to
 * the Uploads tab), the files turned away and why, and a failed request.
 */
export function useHomeUpload(campaign: { id: string; title: string }) {
  const router = useRouter()
  const upload = useUploadResumes(campaign.id)
  const { mutate } = upload

  const send = useCallback(
    (accepted: readonly File[], rejected: readonly RejectedFile[]) => {
      const uploads = campaignHref(campaign.id, "uploads")
      const openUploads = { label: "Open uploads", onClick: () => router.push(uploads) }
      if (rejected.length > 0) {
        toast.error(`${plural(rejected.length, "file")} not uploaded`, {
          description: rejected.map(({ file, reason }) => `${file.name}: ${reason}`).join(". "),
        })
      }
      if (accepted.length === 0) return
      toast.success(`Uploading ${plural(accepted.length, "resume")} to ${campaign.title}`, {
        description: "Each one is read, scored and ranked. New matches show up in Ready for review.",
        action: openUploads,
      })
      for (const files of toBatches(accepted)) {
        mutate(
          { batchId: nextUploadBatchId(), files },
          {
            onSuccess: (result) => {
              if (result.rejected.length === 0) return
              toast.warning(`${plural(result.rejected.length, "resume")} not accepted`, {
                description: result.rejected.map(({ filename, reason }) => `${filename}: ${reason}`).join(". "),
                action: openUploads,
              })
            },
            onError: (error) =>
              toast.error(`${plural(files.length, "resume")} ${files.length === 1 ? "wasn't" : "weren't"} uploaded`, {
                description: problemSentence(error),
                action: openUploads,
              }),
          },
        )
      }
    },
    [campaign.id, campaign.title, mutate, router],
  )

  /** Every file through the server's own checks (type, size), then into batches. */
  const uploadFiles = useCallback(
    (files: readonly File[]) => {
      const accepted: File[] = []
      const rejected: RejectedFile[] = []
      for (const file of files) {
        const reason = checkFile(file)
        if (reason) rejected.push({ file, reason })
        else accepted.push(file)
      }
      send(accepted, rejected)
    },
    [send],
  )

  return { uploadFiles, send, isUploading: upload.isPending }
}
