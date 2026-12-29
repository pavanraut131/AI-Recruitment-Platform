"use client"

import { BriefcaseIcon, PlusIcon } from "lucide-react"
import Link from "next/link"
import { useCallback, useRef, useSyncExternalStore } from "react"

import { EmptyState, ErrorState } from "@/components/data-states"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import type { Schema } from "@/lib/api/client"
import { useFeature } from "@/lib/auth/features"
import { usePermissions } from "@/lib/auth/permissions"
import { firstName } from "@/lib/auth/roles"
import { useSignedInUser } from "@/lib/auth/session"
import { useClientFilter } from "@/lib/client-filter"
import { clientName, usePickerClients } from "@/lib/query/clients"

import { OpenCampaigns, type OpenPicker } from "./campaign-cards"
import { GettingStarted, canTakeAnyStep, useGettingStartedHidden } from "./getting-started"
import {
  attentionItems,
  listsEveryOpenCampaign,
  nextBestActions,
  onboardingPlace,
  stageTotal,
  statsFromHome,
  sumStages,
  unlikelyWaiting,
  type Campaign,
  type HomeData,
} from "./model"
import { ActionList, SectionHeading } from "./parts"
import { Pipeline } from "./pipeline"
import { useHome, useStatsFollowHome, useWorkspaceStats } from "./queries"
import { ReadyForReview } from "./review-queue"
import { homeFacts, longDate, plural, timeOfDayGreeting, type HomeFact } from "./summary"
import { ThisWeek } from "./this-week"

/*
 * The date follows the reader's clock, which the server does not know: the
 * server renders without it and the client fills it in right after hydration
 * (no mismatch), then keeps it current each minute.
 */
function subscribeToMinutes(onChange: () => void) {
  const timer = setInterval(onChange, 60_000)
  return () => clearInterval(timer)
}
function readClock(): string {
  const now = new Date()
  return longDate(now)
}
function useToday(): string | null {
  return useSyncExternalStore(subscribeToMinutes, readClock, () => null)
}
function readGreeting(): string {
  return timeOfDayGreeting(new Date())
}

/** "Good afternoon, Priya": the signed-in user's first name, by the reader's clock (D3: only with a name). */
function useGreeting(): string | null {
  const timeOfDay = useSyncExternalStore(subscribeToMinutes, readGreeting, () => null)
  const me = useSignedInUser()
  const name = me ? firstName(me.user.display_name) : null
  return timeOfDay && name ? `${timeOfDay}, ${name}` : null
}

/**
 * `/` (Home v2, docs/specs/HOME-v2.md): never empty, and every line leads to
 * an action. The title and the day's numbers as one quiet row, then the focal
 * point, Ready for review (or, for a new agency, Getting started above it);
 * beside a busy queue, what needs attention; the pipeline across the open
 * campaigns. On the side: the open campaigns (drop resumes on one), the week
 * in two sparklines, and what is left of Getting started.
 */
export function Home() {
  const { clientId, setClientId } = useClientFilter({ fromUrl: true })
  const home = useHome(clientId)
  const stats = useWorkspaceStats(clientId)
  useStatsFollowHome(home.data)
  const clients = usePickerClients()
  const today = useToday()
  const greeting = useGreeting()
  const me = useSignedInUser()
  const { can } = usePermissions()
  const canCreate = can("campaign:write")
  const canUpload = can("resume:upload")

  // Each campaign card registers its file chooser, for the "Upload resumes" actions elsewhere on Home.
  const pickers = useRef(new Map<string, OpenPicker>())
  const registerPicker = useCallback((campaignId: string, open: OpenPicker | null) => {
    if (open) pickers.current.set(campaignId, open)
    else pickers.current.delete(campaignId)
  }, [])
  const onUpload = useCallback((campaign: Campaign) => pickers.current.get(campaign.id)?.(), [])
  const [onboardingHidden, hideOnboarding] = useGettingStartedHidden(
    `hireflow:home:getting-started-hidden:${me?.user.id ?? "anonymous"}:${me?.active_agency?.id ?? "none"}`,
  )

  const chosenClient = clientId ? (clientName(clients.data?.items, clientId) ?? "this client") : null
  const data = home.data
  const counts = stats.data
  const onboardingPlaceNow = data ? onboardingPlace(data.onboarding) : null
  // A new agency's focal point, unless a client is chosen or the role can take none of the steps.
  const onboardingMain =
    data !== undefined && onboardingPlaceNow === "main" && chosenClient === null && canTakeAnyStep(data.onboarding, can)
  const noCampaigns = counts?.campaigns.total === 0
  let facts = data && counts ? homeFacts(data, counts) : null
  if (!facts && onboardingMain) facts = [{ key: "start", count: null, label: "Four steps to your first ranked shortlist" }]

  return (
    <div className="flex w-full flex-col gap-8 px-4 pt-3 pb-14 sm:px-6 lg:px-10 2xl:px-14">
      <header className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="flex min-w-0 flex-col gap-1.5">
          {greeting && <p className="text-dense text-muted-foreground">{greeting}</p>}
          <h1 className="text-title font-semibold tracking-tight">Home</h1>
          {chosenClient && (
            <p className="text-dense text-muted-foreground">
              Only {chosenClient}.{" "}
              <button type="button" className="text-link" onClick={() => setClientId(null)}>
                Show all clients
              </button>
            </p>
          )}
          <div className="min-h-6">
            {facts ? (
              <TodayFacts facts={facts} today={today} />
            ) : (stats.isPending || home.isPending) && !home.isError ? (
              <Skeleton className="mt-1 h-4 w-96 max-w-full" />
            ) : today ? (
              <p className="text-muted-foreground">{today}</p>
            ) : null}
          </div>
        </div>
        {/* A new agency's one primary action is Getting started's next step: the header's steps back. */}
        {canCreate && !onboardingMain && <NewCampaignButton clientId={clientId} />}
      </header>

      {home.isPending || stats.isPending ? (
        <HomeSkeleton />
      ) : home.isError ? (
        <ErrorState error={home.error} onRetry={() => void home.refetch()} retrying={home.isFetching} />
      ) : noCampaigns && chosenClient ? (
        <EmptyState
          icon={BriefcaseIcon}
          title={`No campaigns for ${chosenClient} yet`}
          description={
            canCreate
              ? "Create one for an opening at this client, or show every client's work."
              : "Show every client's work instead."
          }
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Button variant="outline" onClick={() => setClientId(null)}>
                Show all clients
              </Button>
              {canCreate && <NewCampaignButton clientId={clientId} />}
            </div>
          }
        />
      ) : noCampaigns && !onboardingMain ? (
        <EmptyState
          icon={BriefcaseIcon}
          title="No campaigns yet"
          description="Campaigns your agency creates show up here, with their strong and possible matches."
        />
      ) : (
        <HomeBody
          home={home.data}
          // Without the workspace counts (a failed /stats), Home works from its own campaigns.
          stats={stats.data ?? statsFromHome(home.data)}
          loadedAt={home.dataUpdatedAt}
          clientId={clientId}
          onboardingMain={onboardingMain}
          onboardingSide={onboardingPlaceNow === "side" && !onboardingHidden && canTakeAnyStep(home.data.onboarding, can)}
          onHideOnboarding={hideOnboarding}
          agencyName={me?.active_agency?.name ?? "your agency"}
          canUpload={canUpload}
          canCreate={canCreate}
          onUpload={onUpload}
          registerPicker={registerPicker}
        />
      )}
    </div>
  )
}

function HomeBody({
  home,
  stats,
  loadedAt,
  clientId,
  onboardingMain,
  onboardingSide,
  onHideOnboarding,
  agencyName,
  canUpload,
  canCreate,
  onUpload,
  registerPicker,
}: {
  home: HomeData
  stats: Schema<"Stats">
  loadedAt: number
  clientId: string | null
  onboardingMain: boolean
  onboardingSide: boolean
  onHideOnboarding: () => void
  agencyName: string
  canUpload: boolean
  canCreate: boolean
  onUpload: (campaign: Campaign) => void
  registerPicker: (campaignId: string, open: OpenPicker | null) => void
}) {
  const { can } = usePermissions()
  const rediscovery = useFeature("talent_rediscovery")
  // "Now" is when the data arrived: day counts ("waited 6 days") follow each refetch.
  const now = new Date(loadedAt)
  const campaigns = home.active_campaigns
  const queue = home.ready_for_review
  const options = { now, canUpload, canSource: rediscovery && can("talent:source") }
  const attention = attentionItems(home, options)
  const nothingYet = stats.applications.total === 0 && attention.length === 0
  const nextBest = nothingYet
    ? null
    : nextBestActions(home, unlikelyWaiting(home, stats), { ...options, canCreateCampaign: canCreate })
  const pipeline = sumStages(campaigns)
  const everyCampaign = listsEveryOpenCampaign(home, stats)
  const pipelineHint = everyCampaign
    ? `Across ${plural(campaigns.length, "open campaign")}`
    : `Across the ${campaigns.length} most recently active campaigns`
  const latestOpen = campaigns[0]?.id ?? null

  return (
    <div className="grid items-start gap-x-12 gap-y-10 xl:grid-cols-[minmax(0,1fr)_minmax(300px,340px)]">
      <div className="flex min-w-0 flex-col gap-10">
        {onboardingMain && (
          <GettingStarted
            agencyName={agencyName}
            onboarding={home.onboarding}
            place="main"
            can={can}
            uploadCampaignId={latestOpen}
          />
        )}
        <ReadyForReview
          key={clientId ?? "all"}
          items={queue.items}
          total={queue.total}
          loadedAt={loadedAt}
          canReview={can("application:review")}
          nextBest={nextBest}
          onUpload={onUpload}
        />
        {queue.total > 0 && attention.length > 0 && (
          <section aria-labelledby="home-attention" className="flex min-w-0 flex-col">
            <SectionHeading
              id="home-attention"
              title="Needs attention"
              hint={`${plural(attention.length, "thing")} to unblock`}
            />
            <ActionList items={attention} onUpload={onUpload} />
          </section>
        )}
        {stageTotal(pipeline) > 0 && (
          <Pipeline totals={pipeline} campaigns={campaigns} hint={pipelineHint} queueTotal={queue.total} />
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-9">
        <OpenCampaigns
          campaigns={campaigns}
          anyCampaign={stats.campaigns.total > 0}
          processing={home.processing}
          canUpload={canUpload}
          now={now}
          registerPicker={registerPicker}
        />
        {home.onboarding.resume && <ThisWeek week={home.week} />}
        {onboardingSide && (
          <GettingStarted
            agencyName={agencyName}
            onboarding={home.onboarding}
            place="side"
            can={can}
            uploadCampaignId={latestOpen}
            onHide={onHideOnboarding}
          />
        )}
      </div>
    </div>
  )
}

/** The day's numbers as one quiet row (bold counts, muted words), then the date. */
function TodayFacts({ facts, today }: { facts: HomeFact[]; today: string | null }) {
  return (
    <ul aria-label="Today" className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-ink-2">
      {facts.map((fact) => (
        <li key={fact.key}>
          {fact.count !== null && (
            <>
              <span className="font-semibold text-foreground tabular-nums">{fact.count.toLocaleString("en-GB")}</span>{" "}
            </>
          )}
          {fact.label}
        </li>
      ))}
      {today && <li className="text-muted-foreground sm:border-l sm:pl-5">{today}</li>}
    </ul>
  )
}

/** To the new-campaign form, with Home's client preselected. */
function NewCampaignButton({ clientId }: { clientId: string | null }) {
  return (
    <Button asChild>
      <Link href={clientId ? `/campaigns/new?client=${encodeURIComponent(clientId)}` : "/campaigns/new"}>
        <PlusIcon data-icon="inline-start" />
        New campaign
      </Link>
    </Button>
  )
}

/** The final layout's shape: queue rows on the left, campaign rows on the right. */
function HomeSkeleton() {
  return (
    <div className="flex flex-wrap items-start gap-x-12 gap-y-10" aria-busy="true" aria-label="Loading home">
      <div className="flex min-w-0 flex-[999_1_520px] flex-col gap-3">
        <Skeleton className="h-5 w-36" />
        <div className="border-t">
          {Array.from({ length: 5 }, (_, index) => (
            <div key={index} className="flex items-center gap-4 border-b px-1 py-3.5">
              <Skeleton className="size-9 rounded-full" />
              <div className="flex flex-1 flex-col gap-1.5">
                <Skeleton className="h-4 w-40" />
                <Skeleton className="h-3 w-28" />
              </div>
              <Skeleton className="hidden h-3 w-32 md:block" />
              <Skeleton className="h-4 w-20" />
            </div>
          ))}
        </div>
      </div>
      <div className="flex min-w-0 flex-[1_1_300px] flex-col gap-3">
        <Skeleton className="h-5 w-32" />
        {Array.from({ length: 4 }, (_, index) => (
          <div key={index} className="flex flex-col gap-2 py-3">
            <Skeleton className="h-4 w-48" />
            <Skeleton className="h-1.5 w-full" />
            <Skeleton className="h-3 w-40" />
          </div>
        ))}
      </div>
    </div>
  )
}
