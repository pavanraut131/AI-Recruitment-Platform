"use client"

import { useQueryClient } from "@tanstack/react-query"
import { CheckIcon, CircleAlertIcon, LoaderCircleIcon } from "lucide-react"
import { useCallback, useId, useState, type ReactNode, type Ref } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { errorMessage } from "@/lib/api/client"
import {
  CATEGORY_META,
  NOT_A_FIT_STAGE,
  NOTES_MAX_LENGTH,
  STAGE_LABELS,
  UNREVIEWED_LABEL,
  type Category,
  type Stage,
} from "@/lib/applications"
import { usePermissions } from "@/lib/auth/permissions"
import {
  saveApplicationNotes,
  useUpdateApplicationCategory,
  useUpdateApplicationStage,
  type ApplicationRef,
} from "@/lib/query/applications"
import { useAutosave, type AutosaveStatus } from "@/lib/use-autosave"
import { cn } from "@/lib/utils"

import { CategorySelect } from "./category-select"
import { NotAFitDialog } from "./not-a-fit"
import { StageSelect } from "./stage-select"

/*
 * The recruiter's controls on one application, shared by the review panel and
 * the Person profile: the stage (saved at once, optimistically) and the notes
 * (autosaved). Both keep every cached copy of the application in step
 * (`@/lib/query/applications`). A role without `application:review`
 * (viewers, EPIC-02 §5.2) gets both read-only.
 */

/** Whether the signed-in role may change stages and notes. */
export function useCanReview(): boolean {
  return usePermissions().can("application:review")
}

/** The stage selector, saving each change with `updateApplication`; the stage as text for a viewer. */
export function ApplicationStageSelect(props: {
  target: ApplicationRef
  stage: Stage | null
  /** Who "Not a fit" is for, in its form's title. */
  name?: string
  triggerRef?: Ref<HTMLButtonElement>
  id?: string
  className?: string
  "aria-describedby"?: string
}) {
  const canReview = useCanReview()
  if (!canReview) {
    return (
      <span id={props.id} className={cn("text-dense font-medium", props.className)}>
        {props.stage ? STAGE_LABELS[props.stage] : UNREVIEWED_LABEL}
      </span>
    )
  }
  return <EditableStageSelect {...props} />
}

function EditableStageSelect({
  target,
  stage,
  name = "this candidate",
  triggerRef,
  id,
  className,
  "aria-describedby": ariaDescribedBy,
}: {
  target: ApplicationRef
  stage: Stage | null
  name?: string
  triggerRef?: Ref<HTMLButtonElement>
  id?: string
  className?: string
  "aria-describedby"?: string
}) {
  const update = useUpdateApplicationStage()
  const [asking, setAsking] = useState(false)
  return (
    <>
      <StageSelect
        ref={triggerRef}
        id={id}
        className={className}
        aria-describedby={ariaDescribedBy}
        value={stage}
        onValueChange={(next) => {
          if (next === stage) return
          // "Not a fit" needs a reason first (E7-06).
          if (next === NOT_A_FIT_STAGE) setAsking(true)
          else update.mutate({ ...target, stage: next })
        }}
      />
      <NotAFitDialog
        open={asking}
        onOpenChange={setAsking}
        campaignId={target.campaignId}
        subject={name}
        onConfirm={(rejection) => {
          setAsking(false)
          update.mutate({ ...target, stage: NOT_A_FIT_STAGE, rejection })
        }}
      />
    </>
  )
}

/**
 * The category: a person's over the AI's, saved at once (optimistically), with
 * what the AI said kept next to it. Text for a viewer.
 */
export function ApplicationCategorySelect({
  target,
  category,
  aiCategory,
  id,
  "aria-describedby": ariaDescribedBy,
}: {
  target: ApplicationRef
  /** The effective category. */
  category: Category | null
  aiCategory: Category | null
  id?: string
  "aria-describedby"?: string
}) {
  const canReview = useCanReview()
  const update = useUpdateApplicationCategory()
  if (!canReview) {
    return (
      <span id={id} className="text-dense font-medium" aria-describedby={ariaDescribedBy}>
        {category ? CATEGORY_META[category].label : "No category"}
      </span>
    )
  }
  return (
    <CategorySelect
      id={id}
      value={category}
      aiCategory={aiCategory}
      onValueChange={(next) => update.mutate({ ...target, category: next, aiCategory })}
    />
  )
}

function NotesStatus({
  id,
  status,
  error,
  onRetry,
}: {
  id: string
  status: AutosaveStatus
  error: unknown
  onRetry: () => void
}) {
  let content: ReactNode
  switch (status) {
    case "pending":
    case "saving":
      content = (
        <>
          <LoaderCircleIcon className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />
          Saving…
        </>
      )
      break
    case "saved":
      content = (
        <>
          <CheckIcon className="size-3.5 text-category-strong" aria-hidden="true" />
          Saved
        </>
      )
      break
    case "error": {
      const { title, description } = errorMessage(error)
      content = (
        <>
          <CircleAlertIcon className="size-3.5 shrink-0" aria-hidden="true" />
          <span className="truncate" title={description}>
            Not saved: {description ?? title}
          </span>
        </>
      )
      break
    }
    case "idle":
      content = "Saves as you type"
      break
  }
  return (
    <div className="flex min-h-7 items-center justify-between gap-2 text-xs">
      <p
        id={id}
        role="status"
        data-status={status}
        className={cn(
          "flex min-w-0 items-center gap-1.5 text-muted-foreground",
          status === "error" && "text-destructive",
        )}
      >
        {content}
      </p>
      {status === "error" && (
        <Button type="button" variant="outline" size="xs" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  )
}

/**
 * The application's notes, autosaved after a pause in typing (`useAutosave`):
 * "Saving…", "Saved", or the problem with a Retry. Leaving the field saves at
 * once; unmounting (closing the panel, switching application) saves what is
 * pending. Key it by the application id. A viewer reads them.
 */
export function ApplicationNotes(props: {
  target: ApplicationRef
  notes: string | null
  label?: string
  className?: string
}) {
  const canReview = useCanReview()
  if (!canReview) return <ReadOnlyNotes notes={props.notes} label={props.label} className={props.className} />
  return <EditableNotes {...props} />
}

function ReadOnlyNotes({ notes, label = "Notes", className }: { notes: string | null; label?: string; className?: string }) {
  const labelId = useId()
  return (
    <div className={cn("flex flex-col gap-1.5", className)} role="group" aria-labelledby={labelId}>
      <p id={labelId} className="text-dense font-semibold text-muted-foreground">
        {label}
      </p>
      {notes?.trim() ? (
        <p className="rounded-md bg-canvas px-3 py-2 text-sm whitespace-pre-wrap">{notes}</p>
      ) : (
        <p className="text-dense text-muted-foreground">No notes.</p>
      )}
    </div>
  )
}

function EditableNotes({
  target,
  notes,
  label = "Notes",
  className,
}: {
  target: ApplicationRef
  notes: string | null
  label?: string
  className?: string
}) {
  const queryClient = useQueryClient()
  const fieldId = useId()
  const statusId = useId()
  const { applicationId, campaignId, personId } = target
  const save = useCallback(
    (text: string) => saveApplicationNotes(queryClient, { applicationId, campaignId, personId }, text),
    [queryClient, applicationId, campaignId, personId],
  )
  const onUnmountedError = useCallback((error: unknown) => {
    const { title, description } = errorMessage(error)
    toast.error("Notes not saved", {
      description: `${description ?? title}. Your text is kept: open the candidate again to retry.`,
    })
  }, [])
  const { draft, onChange, flush, status, error } = useAutosave({
    key: `application:${applicationId}:notes`,
    value: notes ?? "",
    save,
    onUnmountedError,
  })

  return (
    <div className={cn("flex flex-col gap-1.5", className)}>
      <label htmlFor={fieldId} className="text-dense font-semibold text-muted-foreground">
        {label}
      </label>
      <Textarea
        id={fieldId}
        value={draft}
        onChange={(event) => onChange(event.target.value)}
        onBlur={() => void flush()}
        aria-describedby={statusId}
        aria-invalid={status === "error" || undefined}
        maxLength={NOTES_MAX_LENGTH}
        placeholder="Calls, impressions, next steps"
        className="min-h-24 bg-canvas text-sm dark:bg-canvas"
      />
      <NotesStatus id={statusId} status={status} error={error} onRetry={() => void flush()} />
    </div>
  )
}
