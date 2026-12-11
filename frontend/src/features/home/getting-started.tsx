"use client"

import { CheckIcon } from "lucide-react"
import Link from "next/link"
import { useCallback, useSyncExternalStore } from "react"

import { Button } from "@/components/ui/button"
import type { Permission } from "@/lib/auth/permissions"
import { campaignHref } from "@/lib/routes"
import { cn } from "@/lib/utils"

import { STEP_ORDER, nextStep, stepsDone, type Onboarding, type StepKey } from "./model"
import { SectionHeading } from "./parts"

type Step = {
  title: string
  description: string
  action: string
  /** Who may take the step (EPIC-02 §5.2); others read who does it. */
  permission: Permission
  whoDoesIt: string
}

const STEPS: Record<StepKey, Step> = {
  client: {
    title: "Add a client",
    description: "The company you recruit for, so campaigns group by it.",
    action: "Add a client",
    permission: "client:manage",
    whoDoesIt: "An owner adds clients.",
  },
  campaign: {
    title: "Create a campaign",
    description: "One opening: paste the job description and choose its must-haves.",
    action: "Create campaign",
    permission: "campaign:write",
    whoDoesIt: "Recruiters, admins and owners create campaigns.",
  },
  resume: {
    title: "Upload resumes",
    description: "Drop PDFs on the campaign. Each one is read, scored against its must-haves and ranked.",
    action: "Upload resumes",
    permission: "resume:upload",
    whoDoesIt: "Recruiters, admins and owners upload them.",
  },
  teammate: {
    title: "Invite a teammate",
    description: "Recruiters review and move candidates; viewers can only look.",
    action: "Invite a teammate",
    permission: "team:manage",
    whoDoesIt: "Owners and admins invite teammates.",
  },
}

/** Where each step's button leads; uploading goes to the latest open campaign's Uploads tab. */
function stepHref(key: StepKey, uploadCampaignId: string | null): string | null {
  switch (key) {
    case "client":
      return "/settings/clients"
    case "campaign":
      return "/campaigns/new"
    case "resume":
      return uploadCampaignId ? campaignHref(uploadCampaignId, "uploads") : null
    case "teammate":
      return "/settings/team"
  }
}

/* "Hide" for the side block: per user and agency, in this browser (spec: local storage at first). */
const HIDDEN_EVENT = "hireflow:getting-started"

function subscribeHidden(onChange: () => void) {
  window.addEventListener("storage", onChange)
  window.addEventListener(HIDDEN_EVENT, onChange)
  return () => {
    window.removeEventListener("storage", onChange)
    window.removeEventListener(HIDDEN_EVENT, onChange)
  }
}

export function useGettingStartedHidden(storageKey: string): [boolean, () => void] {
  const hidden = useSyncExternalStore(
    subscribeHidden,
    () => {
      try {
        return window.localStorage.getItem(storageKey) === "hidden"
      } catch {
        return false
      }
    },
    () => false,
  )
  const hide = useCallback(() => {
    try {
      window.localStorage.setItem(storageKey, "hidden")
    } catch {
      // Storage refused (private mode): it shows again next time.
    }
    window.dispatchEvent(new Event(HIDDEN_EVENT))
  }, [storageKey])
  return [hidden, hide]
}

function Meter({ onboarding }: { onboarding: Onboarding }) {
  return (
    <div aria-hidden="true" className="mb-1.5 flex gap-[3px]">
      {STEP_ORDER.map((key) => (
        <span key={key} className={cn("h-1 flex-1 rounded-full", onboarding[key] ? "bg-primary" : "bg-border")} />
      ))}
    </div>
  )
}

function StepRow({
  stepKey,
  onboarding,
  primary,
  side,
  can,
  uploadCampaignId,
}: {
  stepKey: StepKey
  onboarding: Onboarding
  primary: boolean
  side: boolean
  can: (permission: Permission) => boolean
  uploadCampaignId: string | null
}) {
  const step = STEPS[stepKey]
  const done = onboarding[stepKey]
  const blocked = stepKey === "resume" && !onboarding.campaign
  const allowed = can(step.permission)
  const href = stepHref(stepKey, uploadCampaignId)
  let right = null
  if (done) right = <span className="text-xs text-muted-foreground">Done</span>
  else if (allowed && (blocked || !href)) {
    right = (
      <Button type="button" variant="outline" size="sm" disabled>
        {step.action}
      </Button>
    )
  } else if (allowed && href) {
    right = (
      <Button asChild size="sm" variant={primary ? "default" : "outline"}>
        <Link href={href}>{step.action}</Link>
      </Button>
    )
  }
  const description = done
    ? step.description
    : blocked
      ? "After you create a campaign."
      : allowed
        ? step.description
        : `${step.description} ${step.whoDoesIt}`
  return (
    <li
      className={cn(
        "grid items-center gap-x-3 gap-y-1.5 border-b py-3 last:border-b-0",
        side ? "grid-cols-[24px_minmax(0,1fr)] py-2.5" : "grid-cols-[24px_minmax(0,1fr)] sm:grid-cols-[24px_minmax(0,1fr)_auto]",
      )}
    >
      <span
        className={cn(
          "grid size-[22px] place-items-center rounded-full border-[1.5px]",
          done ? "border-primary bg-primary text-primary-foreground" : "border-input text-transparent",
        )}
      >
        <CheckIcon className="size-3" aria-hidden="true" />
        <span className="sr-only">{done ? "Done: " : "To do: "}</span>
      </span>
      <div className="min-w-0">
        <p className={cn(done ? "font-medium text-ink-2" : "font-semibold")}>{step.title}</p>
        <p className="text-dense text-muted-foreground">{description}</p>
      </div>
      {right && <div className={cn("col-start-2", !side && "sm:col-start-3")}>{right}</div>}
    </li>
  )
}

/**
 * Getting started: a new agency's four steps (spec §4, H2), each ticked off
 * from real data (`Home.onboarding`). As the focal point (`place="main"`, a
 * tinted well, the one well on the screen) every step is listed and the next
 * one is the primary button; on the side, only what is left, and "Hide".
 */
export function GettingStarted({
  agencyName,
  onboarding,
  place,
  can,
  uploadCampaignId,
  onHide,
}: {
  agencyName: string
  onboarding: Onboarding
  place: "main" | "side"
  can: (permission: Permission) => boolean
  uploadCampaignId: string | null
  onHide?: () => void
}) {
  const done = stepsDone(onboarding)
  const next = nextStep(onboarding)
  const hint = `${done} of ${STEP_ORDER.length} done`
  if (place === "main") {
    return (
      <section aria-labelledby="home-getting-started" className="rounded-xl bg-canvas px-5 py-5 sm:px-6">
        <SectionHeading id="home-getting-started" title={`Get ${agencyName} ready`} hint={hint} />
        <p className="-mt-1 mb-3.5 text-ink-2">
          Four steps to your first ranked shortlist. Each one ticks itself off when it is done.
        </p>
        <Meter onboarding={onboarding} />
        <ol>
          {STEP_ORDER.map((key) => (
            <StepRow
              key={key}
              stepKey={key}
              onboarding={onboarding}
              primary={key === next}
              side={false}
              can={can}
              uploadCampaignId={uploadCampaignId}
            />
          ))}
        </ol>
      </section>
    )
  }
  return (
    <section aria-labelledby="home-getting-started" className="flex min-w-0 flex-col">
      <SectionHeading
        id="home-getting-started"
        title="Getting started"
        hint={hint}
        action={
          onHide && (
            <button type="button" className="text-link text-dense" onClick={onHide} aria-label="Hide getting started">
              Hide
            </button>
          )
        }
      />
      <Meter onboarding={onboarding} />
      <ol>
        {STEP_ORDER.filter((key) => !onboarding[key]).map((key) => (
          <StepRow
            key={key}
            stepKey={key}
            onboarding={onboarding}
            primary={false}
            side
            can={can}
            uploadCampaignId={uploadCampaignId}
          />
        ))}
      </ol>
    </section>
  )
}

/** Whether the role can take any of the steps still open (otherwise Getting started has nothing to offer them). */
export function canTakeAnyStep(onboarding: Onboarding, can: (permission: Permission) => boolean): boolean {
  return STEP_ORDER.some((key) => !onboarding[key] && can(STEPS[key].permission))
}
