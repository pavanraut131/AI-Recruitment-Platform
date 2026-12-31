"use client"

import { useQuery } from "@tanstack/react-query"
import { useId, useState, type FormEvent } from "react"

import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import { Textarea } from "@/components/ui/textarea"
import { REJECTION_NOTE_MAX_LENGTH, REJECTION_REASONS, type Rejection, type RejectionReason } from "@/lib/applications"
import { campaignBriefQuery } from "@/lib/query/campaign-brief"

/*
 * "Not a fit" needs a person and a reason (E7-06, spec EPIC-07 §4.4, §9.3):
 * every way of marking a candidate not a fit opens this form first: the
 * review panel's button, the stage select, Home's queue and the bulk bar.
 * The reason, the must-haves named and the note go in the decision log.
 */

const REASONS = Object.entries(REJECTION_REASONS) as [RejectionReason, string][]

/** The form's answer as the API takes it: the note trimmed, left out when empty. */
export function rejectionOf(reason: RejectionReason, mustHaves: readonly string[], note: string): Rejection {
  const trimmed = note.trim()
  return {
    reason,
    must_haves: reason === "missing_must_have" ? [...mustHaves] : [],
    ...(trimmed ? { note: trimmed } : {}),
  }
}

/**
 * The "Not a fit" form, in a dialog. `subject` names who it is for ("Asha
 * Verma", "3 candidates"). `onConfirm` gets the rejection; the caller moves the
 * application(s) and closes the dialog.
 */
export function NotAFitDialog({
  open,
  onOpenChange,
  campaignId,
  subject,
  confirmLabel = "Mark not a fit",
  onConfirm,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  campaignId: string
  subject: string
  confirmLabel?: string
  onConfirm: (rejection: Rejection) => void
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Not a fit: {subject}</DialogTitle>
          <DialogDescription>Why? The reason goes in the decision log with your name.</DialogDescription>
        </DialogHeader>
        {/* Mounted while open only, so each opening starts empty. */}
        {open && (
          <NotAFitForm
            campaignId={campaignId}
            confirmLabel={confirmLabel}
            onCancel={() => onOpenChange(false)}
            onConfirm={onConfirm}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}

function NotAFitForm({
  campaignId,
  confirmLabel,
  onCancel,
  onConfirm,
}: {
  campaignId: string
  confirmLabel: string
  onCancel: () => void
  onConfirm: (rejection: Rejection) => void
}) {
  const id = useId()
  const [reason, setReason] = useState<RejectionReason | null>(null)
  const [mustHaves, setMustHaves] = useState<string[]>([])
  const [note, setNote] = useState("")
  const [tried, setTried] = useState(false)
  const brief = useQuery({ ...campaignBriefQuery(campaignId), enabled: reason === "missing_must_have" })

  const noteRequired = reason === "other"
  const reasonError = tried && reason === null ? "Choose a reason." : null
  const noteError = tried && noteRequired && note.trim() === "" ? 'Add a note for "Other".' : null

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setTried(true)
    if (reason === null || (noteRequired && note.trim() === "")) return
    onConfirm(rejectionOf(reason, mustHaves, note))
  }

  const musts = brief.data?.must_haves ?? []
  return (
    <form className="flex flex-col gap-4" onSubmit={submit} noValidate>
      <fieldset className="flex flex-col gap-2" aria-describedby={reasonError ? `${id}-reason-error` : undefined}>
        <legend className="mb-2 text-dense font-semibold">Reason</legend>
        <RadioGroup
          value={reason ?? ""}
          onValueChange={(value) => setReason(value as RejectionReason)}
          aria-label="Reason"
          aria-invalid={reasonError ? true : undefined}
          className="gap-2.5"
        >
          {REASONS.map(([value, label]) => (
            <div key={value} className="flex items-center gap-2.5">
              <RadioGroupItem id={`${id}-${value}`} value={value} />
              <Label htmlFor={`${id}-${value}`} className="font-normal">
                {label}
              </Label>
            </div>
          ))}
        </RadioGroup>
        {reasonError && (
          <p id={`${id}-reason-error`} className="text-xs text-destructive">
            {reasonError}
          </p>
        )}
      </fieldset>

      {reason === "missing_must_have" && (
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-2 text-dense font-semibold">Which must-haves? (optional)</legend>
          {brief.isPending ? (
            <p className="text-xs text-muted-foreground">Loading the must-haves…</p>
          ) : musts.length === 0 ? (
            <p className="text-xs text-muted-foreground">This campaign has no must-haves to name.</p>
          ) : (
            musts.map((must) => (
              <div key={must.id} className="flex items-center gap-2.5">
                <Checkbox
                  id={`${id}-must-${must.id}`}
                  checked={mustHaves.includes(must.id)}
                  onCheckedChange={(checked) =>
                    setMustHaves((previous) =>
                      checked === true ? [...previous, must.id] : previous.filter((value) => value !== must.id),
                    )
                  }
                />
                <Label htmlFor={`${id}-must-${must.id}`} className="font-normal">
                  {must.text}
                </Label>
              </div>
            ))
          )}
        </fieldset>
      )}

      <div className="flex flex-col gap-2">
        <Label htmlFor={`${id}-note`} className="text-dense">
          {noteRequired ? "Note (required)" : "Note (optional)"}
        </Label>
        <Textarea
          id={`${id}-note`}
          value={note}
          onChange={(event) => setNote(event.target.value)}
          maxLength={REJECTION_NOTE_MAX_LENGTH}
          rows={2}
          aria-invalid={noteError ? true : undefined}
          aria-describedby={noteError ? `${id}-note-error` : undefined}
        />
        {noteError && (
          <p id={`${id}-note-error`} className="text-xs text-destructive">
            {noteError}
          </p>
        )}
      </div>

      <DialogFooter>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" variant="destructive">
          {confirmLabel}
        </Button>
      </DialogFooter>
    </form>
  )
}
