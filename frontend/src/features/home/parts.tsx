"use client"

import { formatDistanceToNowStrict } from "date-fns"
import {
  BriefcaseIcon,
  CircleAlertIcon,
  CirclePauseIcon,
  ClockIcon,
  EyeIcon,
  FlagIcon,
  HourglassIcon,
  UploadIcon,
  UserSearchIcon,
  type LucideIcon,
} from "lucide-react"
import Link from "next/link"
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

import type { ActionItem, ActionKind, Campaign } from "./model"

/** A Home section's heading row: the 15px title, a quiet hint, and an action at the end. */
export function SectionHeading({
  id,
  title,
  hint,
  children,
  action,
  focusable = false,
}: {
  id: string
  title: string
  hint?: ReactNode
  /** Beside the hint (the queue's "N new" pill). */
  children?: ReactNode
  action?: ReactNode
  /** Focus lands here when the last row of a list goes (tabIndex -1). */
  focusable?: boolean
}) {
  return (
    <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h2 id={id} tabIndex={focusable ? -1 : undefined} className="text-section font-semibold">
        {title}
      </h2>
      {hint && <span className="text-dense text-muted-foreground">{hint}</span>}
      {children}
      {action && <span className="ml-auto">{action}</span>}
    </div>
  )
}

/** "12 minutes ago", with the exact time on hover. */
export function RelativeTime({ iso }: { iso: string }) {
  const date = new Date(iso)
  return (
    <time dateTime={iso} title={date.toLocaleString("en-GB")}>
      {formatDistanceToNowStrict(date, { addSuffix: true })}
    </time>
  )
}

const ACTION_ICONS: Record<ActionKind, LucideIcon> = {
  failed: CircleAlertIcon,
  flagged: FlagIcon,
  pool: UserSearchIcon,
  offer: HourglassIcon,
  stuck: ClockIcon,
  quiet: CirclePauseIcon,
  unlikely: EyeIcon,
  upload: UploadIcon,
  "no-open": BriefcaseIcon,
}

/**
 * Needs attention and the next-best actions: one line each (what, then where
 * or who), and one button that does it. The first of the next-best actions is
 * tinted, the one to do first.
 */
export function ActionList({
  items,
  emphasiseFirst = false,
  onUpload,
  className,
}: {
  items: readonly ActionItem[]
  emphasiseFirst?: boolean
  onUpload: (campaign: Campaign) => void
  className?: string
}) {
  return (
    <ul className={cn("border-t", className)}>
      {items.map((item, index) => {
        const Icon = ACTION_ICONS[item.kind]
        const tinted = emphasiseFirst && index === 0
        const buttonClass = cn(tinted && "border-transparent bg-primary-soft text-primary hover:bg-primary-soft hover:text-primary hover:shadow-[inset_0_0_0_1px_var(--primary)]")
        return (
          <li
            key={item.key}
            data-kind={item.kind}
            className="grid grid-cols-[20px_minmax(0,1fr)] items-center gap-x-3 gap-y-2 border-b px-1 py-3 sm:grid-cols-[20px_minmax(0,1fr)_auto] sm:px-2"
          >
            <Icon
              aria-hidden="true"
              className={cn(
                "size-4 self-start mt-0.5",
                item.kind === "failed" ? "text-destructive" : "text-muted-foreground",
              )}
            />
            <div className="min-w-0">
              <p className="font-medium">{item.title}</p>
              {item.detail && <p className="text-dense text-muted-foreground">{item.detail}</p>}
            </div>
            <div className="col-start-2 sm:col-start-3">
              {"href" in item.action ? (
                <Button asChild variant="outline" size="sm" className={buttonClass}>
                  <Link href={item.action.href}>{item.action.label}</Link>
                </Button>
              ) : (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className={buttonClass}
                  onClick={() => "upload" in item.action && onUpload(item.action.upload)}
                  aria-label={`${item.action.label} to ${item.action.upload.title}`}
                >
                  {item.action.label}
                </Button>
              )}
            </div>
          </li>
        )
      })}
    </ul>
  )
}
