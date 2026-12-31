"use client"

import { CheckIcon, ChevronDownIcon } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { ScoreCell } from "@/components/application/score"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Kbd } from "@/components/ui/kbd"
import { NotAFitDialog } from "@/components/application/not-a-fit"
import {
  CATEGORY_META,
  NOT_A_FIT_STAGE,
  STAGE_LABELS,
  displayName,
  type MoveStage,
  type Rejection,
  type Stage,
} from "@/lib/applications"
import { hasModifier, isLetterShortcut } from "@/lib/keyboard"
import { useUpdateApplicationStage, type StageChange } from "@/lib/query/applications"
import { applicationHref } from "@/lib/routes"
import { useRowShortcuts } from "@/lib/use-row-shortcuts"
import { cn } from "@/lib/utils"

import {
  QUEUE_VISIBLE,
  orderReviewItems,
  possibleDividerIndex,
  queueBaseline,
  splitArrivals,
  type ActionItem,
  type Campaign,
  type QueueBaseline,
  type ReviewItem,
} from "./model"
import { ActionList, RelativeTime, SectionHeading } from "./parts"
import { plural } from "./summary"

/** "Shortlist" moves to Screened (owner, 2026-12-11); the menu offers every stage, "Not a fit" last. */
export const SHORTLIST_STAGE: Stage = "screened"
const MOVE_STAGES: readonly Stage[] = ["screened", "phone_call", "technical", "offer", "hired"]
const HEADING_ID = "home-ready"
/** How long a slotted-in row stays tinted with its "New" tag. */
const FRESH_MS = 6_000

function ref(item: ReviewItem) {
  return { applicationId: item.id, campaignId: item.campaign.id, personId: item.person.id }
}

function rowDomId(applicationId: string): string {
  return `home-review-${applicationId}`
}

function initials(name: string | null): string {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean)
  if (words.length === 0) return "?"
  return (words[0][0] + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase()
}

function stageMessage(name: string, stage: Stage): string {
  if (stage === SHORTLIST_STAGE) return `${name} is shortlisted (Screened)`
  if (stage === NOT_A_FIT_STAGE) return `${name} is marked not a fit`
  return `${name} moved to ${STAGE_LABELS[stage]}`
}

/** Focus a row's name link (the row's one tab stop besides its actions). */
function focusRow(applicationId: string): boolean {
  const link = document.getElementById(rowDomId(applicationId))?.querySelector<HTMLElement>("[data-row-link]")
  link?.focus()
  return link !== undefined && link !== null
}

/**
 * Ready for review, Home's focal point (spec §4, H2): every unreviewed strong,
 * then possible, match across the open campaigns (`Home.ready_for_review`),
 * the first six and "See all". From a row: Shortlist (to Screened), Not a fit
 * and Move stage, each with a toast and Undo. Keys as in the workspace: J / K
 * move the active row, S opens Move stage, Enter opens the review.
 *
 * Live updates never move rows under the pointer: a match scored after Home
 * loaded waits behind an "N new" pill (announced politely); revealing it slots
 * it in, tinted for a few seconds with a "New" tag, and focuses it.
 *
 * With nothing to review, the queue's place lists `nextBest`, the ranked
 * actions; `null` (no applications at all yet) says what will show up here.
 */
export function ReadyForReview({
  items,
  total,
  loadedAt,
  canReview,
  nextBest,
  onUpload,
}: {
  items: readonly ReviewItem[]
  total: number
  /** When Home's data first loaded (ms): matches scored after it are new arrivals. */
  loadedAt: number
  canReview: boolean
  nextBest: readonly ActionItem[] | null
  onUpload: (campaign: Campaign) => void
}) {
  const router = useRouter()
  const update = useUpdateApplicationStage()
  const [baseline, setBaseline] = useState<QueueBaseline>(() => queueBaseline(items, new Date(loadedAt)))
  // Rows acted on (they leave at once; back on Undo or a failed request), and rows brought back by Undo.
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set())
  const [restored, setRestored] = useState<ReadonlyMap<string, ReviewItem>>(() => new Map())
  const [fresh, setFresh] = useState<ReadonlySet<string>>(() => new Set())
  const [expanded, setExpanded] = useState(false)
  const [activeId, setActiveId] = useState<string | null>(null)
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const pendingFocus = useRef<string | null>(null)
  const freshTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  const { shown, arrivals } = useMemo(() => {
    const split = splitArrivals(items, baseline)
    const ids = new Set(items.map((item) => item.id))
    const back = [...restored.values()].filter((item) => !ids.has(item.id))
    return { shown: orderReviewItems([...split.shown, ...back]).filter((item) => !hidden.has(item.id)), arrivals: split.arrivals }
  }, [items, baseline, restored, hidden])
  const visible = expanded ? shown : shown.slice(0, QUEUE_VISIBLE)
  const visibleIds = useMemo(() => visible.map((item) => item.id), [visible])
  const waiting = Math.max(shown.length, total - items.filter((item) => hidden.has(item.id)).length)
  const divider = possibleDividerIndex(visible)

  useEffect(() => () => clearTimeout(freshTimer.current), [])

  // After a row leaves or arrives, focus goes where the person was working.
  useEffect(() => {
    const target = pendingFocus.current
    if (target === null) return
    pendingFocus.current = null
    if (target === HEADING_ID) document.getElementById(HEADING_ID)?.focus()
    else focusRow(target)
  })

  useRowShortcuts({
    ids: visibleIds,
    activeId,
    enabled: visibleIds.length > 0,
    onMove: (applicationId) => {
      setActiveId(applicationId)
      focusRow(applicationId)
    },
  })

  // S opens the active row's Move stage menu; Enter opens its review when nothing has focus.
  const latest = useRef({ activeId, visibleIds, canReview, visible })
  useEffect(() => {
    latest.current = { activeId, visibleIds, canReview, visible }
  })
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const { activeId: active, visibleIds: ids, canReview: may, visible: rows } = latest.current
      if (active === null || !ids.includes(active)) return
      if (may && isLetterShortcut(event, "s")) {
        event.preventDefault()
        setMenuFor(active)
        return
      }
      if (event.key === "Enter" && !event.defaultPrevented && !hasModifier(event) && event.target === document.body) {
        const row = rows.find((item) => item.id === active)
        if (!row) return
        event.preventDefault()
        router.push(applicationHref(row.campaign.id, row.id))
      }
    }
    document.addEventListener("keydown", onKeyDown)
    return () => document.removeEventListener("keydown", onKeyDown)
  }, [router])

  // A menu opened with S focuses its first item, so the arrows and Enter work at once.
  useEffect(() => {
    if (menuFor === null) return
    const frame = requestAnimationFrame(() => {
      document.querySelector<HTMLElement>(`[data-home-menu="${menuFor}"] [role="menuitem"]`)?.focus()
    })
    return () => cancelAnimationFrame(frame)
  }, [menuFor])

  // "Not a fit" asks for its reason first (E7-06); the row stays until it is given.
  const [rejecting, setRejecting] = useState<ReviewItem | null>(null)

  const act = (item: ReviewItem, stage: Stage, rejection?: Rejection) => {
    if (stage === NOT_A_FIT_STAGE && rejection === undefined) {
      setMenuFor(null)
      setRejecting(item)
      return
    }
    const change: StageChange =
      stage === NOT_A_FIT_STAGE && rejection ? { ...ref(item), stage, rejection } : { ...ref(item), stage: stage as MoveStage }
    const index = visible.findIndex((row) => row.id === item.id)
    const rowHadFocus =
      menuFor === item.id || (document.getElementById(rowDomId(item.id))?.contains(document.activeElement) ?? false)
    const rest = visible.filter((row) => row.id !== item.id)
    const next = rest[Math.min(Math.max(index, 0), rest.length - 1)] ?? null
    setMenuFor(null)
    setHidden((previous) => new Set(previous).add(item.id))
    setRestored((previous) => without(previous, item.id))
    setActiveId(next?.id ?? null)
    if (rowHadFocus) pendingFocus.current = next ? next.id : HEADING_ID

    const name = displayName(item.person.name)
    update.mutateAsync(change).then(
      () =>
        toast.success(stageMessage(name, stage), {
          action: { label: "Undo", onClick: () => undo(item) },
        }),
      // The global handler toasts the problem; the row comes back.
      () => setHidden((previous) => withoutId(previous, item.id)),
    )
  }

  const undo = (item: ReviewItem) => {
    setHidden((previous) => withoutId(previous, item.id))
    setRestored((previous) => new Map(previous).set(item.id, item))
    setActiveId(item.id)
    pendingFocus.current = item.id
    const name = displayName(item.person.name)
    update
      .mutateAsync({ applicationId: item.id, campaignId: item.campaign.id, personId: item.person.id, stage: null })
      .then(
        () => toast.success(`${name} is back in Ready for review`),
        () => setHidden((previous) => new Set(previous).add(item.id)),
      )
      .finally(() => setRestored((previous) => without(previous, item.id)))
  }

  const reveal = () => {
    const ids = arrivals.map((item) => item.id)
    setBaseline((previous) => ({ ...previous, known: new Set([...previous.known, ...ids]) }))
    setFresh(new Set(ids))
    clearTimeout(freshTimer.current)
    freshTimer.current = setTimeout(() => setFresh(new Set()), FRESH_MS)
    const order = orderReviewItems([...shown, ...arrivals])
    if (order.some((item, index) => ids.includes(item.id) && index >= QUEUE_VISIBLE)) setExpanded(true)
    if (ids[0]) {
      setActiveId(ids[0])
      pendingFocus.current = ids[0]
    }
  }

  const arrivalWords = arrivals.length === 1 ? "match" : "matches"
  // Read by screen readers when it changes (a polite live region).
  const announcement =
    arrivals.length === 0
      ? ""
      : arrivals.length === 1
        ? `New ${CATEGORY_META[arrivals[0].category ?? "strong_match"].short} match: ${displayName(arrivals[0].person.name)}, ${arrivals[0].campaign.title}. Show it with the 1 new button by Ready for review.`
        : `${arrivals.length} new matches. Show them with the ${arrivals.length} new button by Ready for review.`

  return (
    <section aria-labelledby={HEADING_ID} className="flex min-w-0 flex-col">
      <SectionHeading
        id={HEADING_ID}
        title="Ready for review"
        focusable
        hint={
          shown.length > 0
            ? "Strong, then possible, best first"
            : nextBest !== null && arrivals.length === 0
              ? "Nobody is waiting"
              : undefined
        }
        action={
          shown.length > QUEUE_VISIBLE && (
            <button type="button" className="text-link text-dense" onClick={() => setExpanded((value) => !value)}>
              {expanded ? "Show fewer" : `See all ${waiting.toLocaleString("en-GB")}`}
            </button>
          )
        }
      >
        {arrivals.length > 0 && (
          <button
            type="button"
            onClick={reveal}
            aria-label={`${arrivals.length} new ${arrivalWords}, show`}
            className="inline-flex h-6 items-center gap-1.5 self-center rounded-full bg-primary-soft px-2.5 text-xs font-semibold text-primary hover:shadow-[inset_0_0_0_1px_var(--primary)]"
          >
            <span aria-hidden="true" className="size-1.5 rounded-full bg-primary" />
            {arrivals.length} new
          </button>
        )}
      </SectionHeading>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </p>

      {visible.length > 0 ? (
        <>
          <ul aria-labelledby={HEADING_ID} className="border-t">
            {visible.map((item, index) => (
              <QueueRow
                key={item.id}
                item={item}
                divider={index === divider}
                active={item.id === activeId}
                fresh={fresh.has(item.id)}
                canReview={canReview}
                menuOpen={menuFor === item.id}
                onMenuOpenChange={(open) => setMenuFor(open ? item.id : null)}
                onFocusRow={() => {
                  if (activeId !== item.id) setActiveId(item.id)
                }}
                onMove={(stage) => act(item, stage)}
              />
            ))}
          </ul>
          <p className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-dense text-muted-foreground">
            <span>
              Showing {visible.length.toLocaleString("en-GB")} of {waiting.toLocaleString("en-GB")}
              {expanded && waiting > shown.length && ". The rest wait in each campaign's Candidates tab"}
            </span>
            <span className="hidden items-center gap-1 desk:inline-flex">
              <Kbd>J</Kbd> <Kbd>K</Kbd> to move,{canReview && (
                <>
                  {" "}
                  <Kbd>S</Kbd> to change stage,
                </>
              )}{" "}
              <Kbd>Enter</Kbd> to review
            </span>
          </p>
        </>
      ) : nextBest === null ? (
        <p className="border-t py-4 text-ink-2">Strong and possible matches show up here, best first, as resumes are scored.</p>
      ) : (
        <div>
          <p className="flex items-center gap-2.5 border-t pt-3.5 pb-3 text-ink-2">
            <span className="grid size-[22px] shrink-0 place-items-center rounded-full bg-primary-soft text-primary">
              <CheckIcon className="size-3.5" aria-hidden="true" />
            </span>
            {arrivals.length > 0
              ? `${plural(arrivals.length, "new match", "new matches")} just arrived. Show ${arrivals.length === 1 ? "it" : "them"} with the button above. Meanwhile:`
              : "Every strong and possible match has had a first look. Here is what is next."}
          </p>
          <ActionList items={nextBest} emphasiseFirst onUpload={onUpload} />
        </div>
      )}
      <NotAFitDialog
        open={rejecting !== null}
        onOpenChange={(open) => !open && setRejecting(null)}
        campaignId={rejecting?.campaign.id ?? ""}
        subject={displayName(rejecting?.person.name)}
        onConfirm={(rejection) => {
          const item = rejecting
          setRejecting(null)
          if (item) act(item, NOT_A_FIT_STAGE, rejection)
        }}
      />
    </section>
  )
}

function without<T>(map: ReadonlyMap<string, T>, id: string): ReadonlyMap<string, T> {
  if (!map.has(id)) return map
  const next = new Map(map)
  next.delete(id)
  return next
}

function withoutId(set: ReadonlySet<string>, id: string): ReadonlySet<string> {
  if (!set.has(id)) return set
  const next = new Set(set)
  next.delete(id)
  return next
}

function QueueRow({
  item,
  divider,
  active,
  fresh,
  canReview,
  menuOpen,
  onMenuOpenChange,
  onFocusRow,
  onMove,
}: {
  item: ReviewItem
  /** The first possible match after strong ones: the "Possible matches" divider goes above it. */
  divider: boolean
  active: boolean
  fresh: boolean
  canReview: boolean
  menuOpen: boolean
  onMenuOpenChange: (open: boolean) => void
  onFocusRow: () => void
  onMove: (stage: Stage) => void
}) {
  const name = displayName(item.person.name)
  const acting = useRef(false)
  return (
    <>
      {divider && (
        <li aria-hidden="true" className="border-b px-2 pt-2.5 pb-1.5 text-xs text-muted-foreground">
          Possible matches
        </li>
      )}
      <li
        id={rowDomId(item.id)}
        data-active={active || undefined}
        data-fresh={fresh || undefined}
        data-menu-open={menuOpen || undefined}
        onFocus={onFocusRow}
        className={cn(
          "group/row relative grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 border-b px-1 py-3 transition-colors",
          "desk:grid-cols-[36px_minmax(0,1fr)_76px_minmax(0,262px)] desk:px-2 desk:py-2.5",
          "focus-within:bg-accent hover:bg-accent",
          "data-active:bg-row-active data-active:shadow-[inset_2px_0_0_var(--primary)]",
          // A row just slotted in keeps its tint while active.
          "data-fresh:bg-primary-soft!",
        )}
      >
        <span
          aria-hidden="true"
          className="hidden size-9 place-items-center rounded-full bg-muted text-dense font-semibold text-ink-2 desk:col-start-1 desk:row-start-1 desk:grid"
        >
          {initials(item.person.name)}
        </span>
        <div className="col-start-1 row-start-1 flex min-w-0 flex-col gap-px desk:col-start-2">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 desk:flex-nowrap">
            <Link
              href={applicationHref(item.campaign.id, item.id)}
              data-row-link=""
              className="font-semibold whitespace-nowrap after:absolute after:inset-0 focus-visible:underline"
            >
              {name}
            </Link>
            {fresh && (
              <span className="shrink-0 rounded-full bg-primary px-1.5 text-[11px] leading-[18px] font-semibold text-primary-foreground">
                New
              </span>
            )}
            {item.person.current_role && (
              <span
                className="min-w-0 basis-full truncate text-dense text-muted-foreground desk:basis-auto"
                title={item.person.current_role}
              >
                {item.person.current_role}
              </span>
            )}
          </div>
          {item.summary && (
            <p className="line-clamp-2 text-dense text-ink-2 desk:line-clamp-none desk:truncate" title={item.summary}>
              {item.summary}
            </p>
          )}
        </div>
        <span className="col-start-2 row-start-1 self-start pt-0.5 desk:col-start-3 desk:self-center desk:pt-0">
          <ScoreCell score={item.score} category={item.category} size="md" />
          {item.category && <span className="sr-only">{CATEGORY_META[item.category].label}</span>}
        </span>
        <div
          className={cn(
            "col-span-2 row-start-2 min-w-0 text-xs text-muted-foreground transition-opacity",
            "desk:col-span-1 desk:col-start-4 desk:row-start-1 desk:flex desk:flex-col desk:text-dense",
            canReview &&
              "desk:group-focus-within/row:opacity-0 desk:group-hover/row:opacity-0 desk:group-data-active/row:opacity-0 desk:group-data-menu-open/row:opacity-0",
          )}
        >
          <span className="desk:truncate desk:text-ink-2">
            {item.campaign.title}
            <span className="desk:hidden"> · </span>
          </span>
          <span className="desk:truncate desk:text-xs">
            {item.client.name} · scored <RelativeTime iso={item.created_at} />
          </span>
        </div>
        {canReview && (
          <div
            role="group"
            aria-label={name}
            className={cn(
              "relative z-10 col-span-2 row-start-3 mt-1 flex items-center gap-1 transition-opacity",
              "desk:col-span-1 desk:col-start-4 desk:row-start-1 desk:mt-0 desk:justify-end",
              "desk:pointer-events-none desk:opacity-0",
              "desk:group-hover/row:pointer-events-auto desk:group-hover/row:opacity-100",
              "desk:group-focus-within/row:pointer-events-auto desk:group-focus-within/row:opacity-100",
              "desk:group-data-active/row:pointer-events-auto desk:group-data-active/row:opacity-100",
              "desk:group-data-menu-open/row:pointer-events-auto desk:group-data-menu-open/row:opacity-100",
            )}
          >
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="bg-primary-soft px-2 text-primary hover:bg-primary-soft hover:text-primary hover:shadow-[inset_0_0_0_1px_var(--primary)]"
              onClick={() => onMove(SHORTLIST_STAGE)}
            >
              <CheckIcon aria-hidden="true" />
              Shortlist
            </Button>
            <Button type="button" size="sm" variant="ghost" className="px-2" onClick={() => onMove(NOT_A_FIT_STAGE)}>
              Not a fit
            </Button>
            <DropdownMenu open={menuOpen} onOpenChange={onMenuOpenChange}>
              <DropdownMenuTrigger asChild>
                <Button type="button" size="sm" variant="ghost" className="px-2" aria-keyshortcuts="S">
                  Move stage
                  <ChevronDownIcon aria-hidden="true" className="opacity-60" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                className="w-48"
                data-home-menu={item.id}
                onCloseAutoFocus={(event) => {
                  // The row has gone: focus moves to the next row instead of the trigger.
                  if (acting.current) event.preventDefault()
                  acting.current = false
                }}
              >
                {MOVE_STAGES.map((stage) => (
                  <DropdownMenuItem
                    key={stage}
                    onSelect={() => {
                      acting.current = true
                      onMove(stage)
                    }}
                  >
                    {STAGE_LABELS[stage]}
                    {stage === SHORTLIST_STAGE && <DropdownMenuShortcut>Shortlist</DropdownMenuShortcut>}
                  </DropdownMenuItem>
                ))}
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  variant="destructive"
                  onSelect={() => {
                    acting.current = true
                    onMove(NOT_A_FIT_STAGE)
                  }}
                >
                  Not a fit
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
      </li>
    </>
  )
}
