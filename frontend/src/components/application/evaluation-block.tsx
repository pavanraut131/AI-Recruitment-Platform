import type { ReactNode } from "react"

import { cn } from "@/lib/utils"

/** A titled block inside the panel or a profile section: a small grey heading, no box. */
export function EvaluationBlock({
  title,
  children,
  className,
  action,
}: {
  title: string
  children: ReactNode
  className?: string
  action?: ReactNode
}) {
  return (
    <section aria-label={title} className={cn("flex flex-col gap-2", className)}>
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-dense font-semibold text-muted-foreground">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  )
}
