"use client"

import { useFormContext } from "react-hook-form"

import { BlindReviewCheckbox } from "@/components/blind-review/blind-review-checkbox"
import { FormField, FormItem } from "@/components/ui/form"

import type { CampaignFormInput } from "../schema"

/** The campaign's blind review setting (E7-08), in the create and settings forms. */
export function BlindReviewField({ disabled }: { disabled?: boolean }) {
  const form = useFormContext<CampaignFormInput>()
  return (
    <FormField
      control={form.control}
      name="blind_review"
      render={({ field }) => (
        <FormItem>
          <BlindReviewCheckbox
            label="Blind review"
            checked={field.value}
            onCheckedChange={field.onChange}
            disabled={disabled}
          />
        </FormItem>
      )}
    />
  )
}
