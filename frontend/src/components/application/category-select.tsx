"use client"

import type { Ref } from "react"

import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { CATEGORIES, CATEGORY_META, type Category } from "@/lib/applications"
import { cn } from "@/lib/utils"

/** The select's value for "no category" (an unscored application nobody has categorised). */
const NONE = "none"

/**
 * A person's category over the AI's (E7-06, spec EPIC-07 §9.2). The AI's
 * stays, marked "the AI's" in the list; choosing it again goes back to the
 * AI's (`null`). Letters on the closed trigger don't pick an item, as in the
 * stage select.
 */
export function CategorySelect({
  value,
  aiCategory,
  onValueChange,
  ref,
  id,
  className,
}: {
  /** The effective category: a person's, else the AI's. */
  value: Category | null
  aiCategory: Category | null
  /** A person's category, or `null` for the AI's. */
  onValueChange: (category: Category | null) => void
  ref?: Ref<HTMLButtonElement>
  id?: string
  className?: string
}) {
  return (
    <Select
      value={value ?? NONE}
      onValueChange={(next) => {
        const category = next as Category
        onValueChange(category === aiCategory ? null : category)
      }}
    >
      <SelectTrigger
        ref={ref}
        id={id}
        size="sm"
        className={cn("min-w-36", className)}
        onKeyDown={(event) => {
          if (event.key.length === 1 && event.key !== " " && !event.metaKey && !event.ctrlKey && !event.altKey) {
            event.preventDefault()
          }
        }}
      >
        <SelectValue placeholder="No category" />
      </SelectTrigger>
      <SelectContent position="popper" align="start">
        {value === null && (
          <SelectItem value={NONE} disabled>
            No category
          </SelectItem>
        )}
        {CATEGORIES.map((category) => (
          <SelectItem key={category} value={category}>
            {CATEGORY_META[category].label}
            {category === aiCategory && <span className="text-muted-foreground"> · the AI&apos;s</span>}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
