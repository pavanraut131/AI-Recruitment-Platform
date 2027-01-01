"use client"

import { useId } from "react"

import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"

/** What blind review hides, in one sentence (spec EPIC-07 §4.6). */
export const BLIND_REVIEW_HIDES =
  "Reviewers see “Candidate 4F2A” instead of a name, and no email, phone, links or resume file, until they choose to see who it is."

/**
 * A labelled checkbox for blind review (E7-08): the agency's default for new
 * campaigns in Settings → Agency, and a campaign's own setting.
 */
export function BlindReviewCheckbox({
  label,
  description = BLIND_REVIEW_HIDES,
  checked,
  onCheckedChange,
  disabled,
}: {
  label: string
  description?: string
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  disabled?: boolean
}) {
  const id = useId()
  return (
    <div className="flex items-start gap-2.5">
      <Checkbox
        id={id}
        checked={checked}
        onCheckedChange={(value) => onCheckedChange(value === true)}
        disabled={disabled}
        aria-describedby={`${id}-description`}
        className="mt-0.5"
      />
      <div className="flex flex-col gap-1">
        <Label htmlFor={id}>{label}</Label>
        <p id={`${id}-description`} className="text-dense text-muted-foreground">
          {description}
        </p>
      </div>
    </div>
  )
}
