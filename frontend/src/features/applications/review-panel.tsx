"use client"

import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { EyeIcon, EyeOffIcon, Loader2Icon, SearchXIcon } from "lucide-react"
import Link from "next/link"
import { useId, useRef, useState, type ReactNode, type RefObject } from "react"
import { toast } from "sonner"

import {
  AssessmentView,
  IntegrityFlags,
  OlderScoreNotice,
  type ApplicationDetail,
} from "@/components/application/assessment"
import { EvaluationBlock, MustHaveChips, Recommendation, ScoreBreakdown } from "@/components/application/evaluation"
import { ResumePdf } from "@/components/application/resume-pdf"
import { NotAFitDialog } from "@/components/application/not-a-fit"
import {
  ApplicationCategorySelect,
  ApplicationNotes,
  ApplicationStageSelect,
  useCanReview,
} from "@/components/application/review-controls"
import { ScoreCell, ScoreHeadline } from "@/components/application/score"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { errorMessage, isApiProblem, type Schema } from "@/lib/api/client"
import { NOT_A_FIT_STAGE, categoryOwner, formatDate, nextStep, stageLabel } from "@/lib/applications"
import { useFocusShortcut } from "@/lib/keyboard"
import {
  applicationQueryOptions,
  useRevealIdentity,
  useUpdateApplicationStage,
  type ApplicationRef,
  type StageChange,
} from "@/lib/query/applications"
import { personQueryOptions } from "@/lib/query/people"
import { workEntries, workLine } from "@/lib/profile"
import { applicationHref, personHref } from "@/lib/routes"

import { personName, type Application } from "./model"

type Person = Schema<"Person">

export type ReviewPanelProps = {
  open: boolean
  application: Application | undefined
  loading: boolean
  /** Loading the application failed (`undefined`: no error). A 404 reads as "not in this campaign". */
  error?: unknown
  onRetry?: () => void
  onClose: () => void
  /** The campaign's required skills, as written (the must-have chips). */
  requiredSkills?: readonly string[]
}

const NO_SKILLS: readonly string[] = []

/** The panel's two views: the review (the evaluation and the decision), and the resume as uploaded. */
type PanelView = "review" | "resume"

/**
 * The review panel (spec §5.2, docs/design/source/Candidates.dc.html): a
 * non-modal right sheet beside the table. Who the candidate is and how to
 * reach them, then the decision (move to the next stage, or "Not a fit"),
 * then the evidence: the resume's integrity flags, the score with each
 * requirement's verdict and quote (E7-05, EPIC-07 §4.2; an older score keeps
 * its breakdown, with Rescore), recent experience, notes and the Person's
 * other applications.
 *
 * The row gives the header at once; the evidence comes from the application's
 * detail (`GET /applications/{id}`), loaded here.
 *
 * Non-modal, so the table stays usable beside it: J/K keep moving the active
 * row (and the panel follows), and clicking another row switches the panel
 * instead of closing it. Esc or the close button closes it. Focus stays on the
 * table when it opens, so the keyboard flow is not interrupted; S moves it to
 * the stage selector.
 *
 * The notes keep their draft inside the notes field, so typing re-renders the
 * field only, never the table (EPIC-01 §8).
 *
 * A second tab, Resume, shows the original PDF (`ResumePdf`): the file the
 * evaluation was read from (`resume_id`). The chosen tab stays while J/K move
 * through the candidates, so the recruiter can page through their resumes.
 *
 * Blind review (E7-08): while `person.identity_hidden`, the candidate is a
 * label ("Candidate 4F2A") with no email, PDF or link to their Person, whose
 * profile is not loaded either; "Show identity" reveals them to this user.
 */
export function ReviewPanel({
  open,
  application,
  loading,
  error,
  onRetry,
  onClose,
  requiredSkills = NO_SKILLS,
}: ReviewPanelProps) {
  const stageTrigger = useRef<HTMLButtonElement>(null)
  // S focuses the stage selector while the panel shows an application (spec §5.1).
  const canReview = useCanReview()
  const [view, setView] = useState<PanelView>("review")
  useFocusShortcut("s", stageTrigger, open && application !== undefined && canReview && view === "review")

  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()} modal={false}>
      <SheetContent
        side="right"
        className="gap-0 bg-background data-[side=right]:w-full data-[side=right]:sm:max-w-[440px]"
        data-panel="review"
        onOpenAutoFocus={(event) => event.preventDefault()}
        onCloseAutoFocus={(event) => event.preventDefault()}
        onInteractOutside={(event) => {
          // Clicking a row switches the panel; it should not close it first.
          if ((event.target as Element | null)?.closest?.("[data-slot='candidates-table']")) event.preventDefault()
        }}
      >
        {application ? (
          <ReviewContent
            application={application}
            requiredSkills={requiredSkills}
            stageTrigger={stageTrigger}
            view={view}
            onViewChange={setView}
          />
        ) : (
          <PanelState loading={loading} error={error} onRetry={onRetry} />
        )}
      </SheetContent>
    </Sheet>
  )
}

function PanelState({ loading, error, onRetry }: { loading: boolean; error: unknown; onRetry?: () => void }) {
  if (loading) {
    return (
      <SheetHeader className="gap-2 px-7 pt-7" aria-busy="true">
        <SheetTitle className="sr-only">Loading candidate</SheetTitle>
        <Skeleton className="h-6 w-44" />
        <Skeleton className="h-4 w-56" />
        <div className="mt-4 flex gap-2">
          <Skeleton className="h-9 w-40" />
          <Skeleton className="h-9 w-24" />
        </div>
        <Skeleton className="mt-6 h-9 w-36" />
        <Skeleton className="h-16 w-full" />
      </SheetHeader>
    )
  }
  const missing = error === undefined || (isApiProblem(error) && (error.status === 404 || error.status === 422))
  if (missing) {
    return (
      <SheetHeader className="items-center gap-2 px-7 py-14 text-center">
        <SearchXIcon className="size-5 text-muted-foreground" aria-hidden="true" />
        <SheetTitle className="text-section font-semibold">Candidate not found</SheetTitle>
        <SheetDescription className="text-ink-2">
          They are not in this campaign any more, or the link is wrong. Pick someone from the table.
        </SheetDescription>
      </SheetHeader>
    )
  }
  const { title, description } = errorMessage(error)
  return (
    <SheetHeader className="items-center gap-2 px-7 py-14 text-center" role="alert">
      <SheetTitle className="text-section font-semibold">Could not load the candidate: {title}</SheetTitle>
      {description && <SheetDescription className="text-ink-2">{description}</SheetDescription>}
      {onRetry && (
        <Button variant="outline" onClick={onRetry} className="mt-2">
          Retry
        </Button>
      )}
    </SheetHeader>
  )
}

function ReviewContent({
  application,
  requiredSkills,
  stageTrigger,
  view,
  onViewChange,
}: {
  application: Application
  requiredSkills: readonly string[]
  stageTrigger: RefObject<HTMLButtonElement | null>
  view: PanelView
  onViewChange: (view: PanelView) => void
}) {
  const stageId = useId()
  const categoryId = useId()
  const stageHintId = useId()
  const canReview = useCanReview()
  const target = { applicationId: application.id, campaignId: application.campaign_id, personId: application.person.id }
  const email = application.person.email
  const hidden = application.person.identity_hidden
  // The Person (profile and other applications): the current role, recent experience, "Also applied to".
  // Not while blind review hides who it is: their profile is the Person's page, which isn't blind.
  const person = useQuery({ ...personQueryOptions(application.person.id), enabled: !hidden })
  // The evidence: the score's verdicts and the resume's integrity check.
  const detail = useQuery(applicationQueryOptions(application.id))
  const latest = person.data && !hidden ? workEntries(person.data.profile.work_experience)[0] : undefined
  const currentRole = latest ? workLine(latest) : hidden ? application.person.current_role : null

  return (
    <>
      <SheetHeader className="gap-0.5 px-7 pt-7 pr-14 pb-0">
        <SheetTitle className="text-xl font-semibold tracking-tight">{personName(application)}</SheetTitle>
        <SheetDescription asChild>
          <div className="flex flex-col gap-0.5 text-sm">
            {currentRole && <span className="text-ink-2">{currentRole}</span>}
            {hidden ? (
              <span className="text-dense">Blind review: who this is stays hidden</span>
            ) : email ? (
              <a href={`mailto:${email}`} className="text-link w-fit text-dense font-normal">
                {email}
              </a>
            ) : (
              <span className="text-dense">No email on the resume</span>
            )}
          </div>
        </SheetDescription>
      </SheetHeader>

      <Tabs
        value={view}
        onValueChange={(next) => onViewChange(next as PanelView)}
        className="min-h-0 flex-1 gap-0"
      >
        <TabsList
          variant="line"
          aria-label="Candidate"
          className="mt-4 h-auto! w-full shrink-0 justify-start gap-5 rounded-none border-b px-7 py-0"
        >
          {(
            [
              ["review", "Review"],
              ["resume", "Resume"],
            ] as const
          ).map(([value, label]) => (
            <TabsTrigger
              key={value}
              value={value}
              className="h-auto flex-none rounded-none px-0 py-2 text-dense text-muted-foreground after:bottom-[-1px]! data-active:font-semibold data-active:text-foreground"
            >
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        {/* Mounted while the Resume tab shows, so a notes draft and the stage selector stay as they were. */}
        <TabsContent
          value="review"
          forceMount
          className="flex min-h-0 flex-col gap-6 overflow-y-auto px-7 pt-5 pb-7 data-[state=inactive]:hidden"
        >
          {hidden && <BlindNotice target={target} />}

          <Decision application={application} target={target} />

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <label htmlFor={stageId} className="text-dense font-semibold text-muted-foreground">
              Stage
            </label>
            <ApplicationStageSelect
              id={stageId}
              target={target}
              stage={application.pipeline_stage}
              name={personName(application)}
              triggerRef={stageTrigger}
              aria-describedby={canReview ? stageHintId : undefined}
            />
            {canReview && (
              <span id={stageHintId} className="text-xs text-muted-foreground">
                <Kbd>S</Kbd>
                <span className="sr-only"> focuses the stage</span>
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <label htmlFor={categoryId} className="text-dense font-semibold text-muted-foreground">
              Category
            </label>
            <ApplicationCategorySelect
              id={categoryId}
              target={target}
              category={application.category}
              aiCategory={application.ai_category}
            />
          </div>

          <IntegrityFlags integrity={detail.data?.integrity} target={target} canReview={canReview} />

          <Evidence application={application} detail={detail} target={target} requiredSkills={requiredSkills} />

          {!hidden && <RecentExperience person={person} />}

          {/* Keyed: switching candidates saves the previous notes and starts from the next one's. */}
          <ApplicationNotes key={application.id} target={target} notes={application.notes} />

          {!hidden && <AlsoAppliedTo person={person} applicationId={application.id} />}
        </TabsContent>
        <TabsContent value="resume" className="flex min-h-0 flex-col px-7 pt-4 pb-5">
          {hidden ? (
            <p className="py-6 text-center text-dense text-muted-foreground">
              The resume file stays hidden in blind review: its name, contact details and links say who it is. The
              evaluation on the Review tab was read from it.
            </p>
          ) : (
            <ResumePdf resumeId={application.resume_id} candidateName={personName(application)} />
          )}
        </TabsContent>
      </Tabs>

      <p className="mt-auto flex flex-wrap items-center gap-1.5 border-t px-7 py-3 text-xs text-muted-foreground">
        <Kbd>J</Kbd>
        <Kbd>K</Kbd> next and previous ·{" "}
        {canReview && view === "review" && (
          <>
            <Kbd>S</Kbd> stage ·{" "}
          </>
        )}
        <Kbd>Esc</Kbd> close
      </p>
    </>
  )
}

/**
 * Blind review's notice (E7-08): why there is no name, and "Show identity"
 * for those who review (`application:review`), recorded once per person.
 */
function BlindNotice({ target }: { target: ApplicationRef }) {
  const canReview = useCanReview()
  const reveal = useRevealIdentity(target)
  return (
    <div role="note" aria-label="Blind review" className="flex flex-col gap-2 rounded-lg bg-muted px-4 py-3 text-dense">
      <p className="flex items-start gap-2">
        <EyeOffIcon aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span>
          This campaign uses blind review. Judge the evidence first; the name, email, links and resume file stay hidden
          until you choose to see them.
        </span>
      </p>
      {canReview && (
        <div className="flex flex-wrap items-center gap-2 pl-6">
          <Button variant="outline" size="sm" onClick={() => reveal.mutate()} disabled={reveal.isPending}>
            {reveal.isPending ? (
              <Loader2Icon data-icon="inline-start" className="animate-spin motion-reduce:animate-none" />
            ) : (
              <EyeIcon data-icon="inline-start" />
            )}
            Show identity
          </Button>
          <span className="text-xs text-muted-foreground">Only to you. The decision log records it.</span>
        </div>
      )}
    </div>
  )
}

/**
 * The decision: move to the next stage in the pipeline (named after it), or
 * "Not a fit". Both save at once (optimistically, like the stage selector) and
 * say so in a toast with Undo.
 */
function Decision({ application, target }: { application: Application; target: ApplicationRef }) {
  const canReview = useCanReview()
  const update = useUpdateApplicationStage()
  const current = application.pipeline_stage
  const next = nextStep(current)
  const name = personName(application)
  const [asking, setAsking] = useState(false)

  // Undo puts the stage back, except into "Not a fit", which needs its reason again.
  const undo = (): StageChange | null => (current === NOT_A_FIT_STAGE ? null : { ...target, stage: current })
  const move = (change: StageChange, message: string) => {
    const back = undo()
    update.mutate(change, {
      onSuccess: () =>
        toast.success(message, back ? { action: { label: "Undo", onClick: () => update.mutate(back) } } : undefined),
    })
  }

  const profileLink = application.person.identity_hidden ? null : (
    <Button asChild variant="link" className="px-1.5">
      <Link href={personHref(application.person.id, application.id)}>Open full profile</Link>
    </Button>
  )
  // A viewer (no `application:review`) decides nothing here.
  if (!canReview) return <div className="flex flex-wrap items-center gap-2">{profileLink}</div>

  return (
    <div className="flex flex-wrap items-center gap-2">
      {next && (
        <Button
          onClick={() => move({ ...target, stage: next.stage }, `${name} moved to ${stageLabel(next.stage)}`)}
          disabled={update.isPending}
        >
          {next.label}
        </Button>
      )}
      {current === NOT_A_FIT_STAGE ? (
        <span className="text-dense text-muted-foreground">Marked not a fit. Change the stage below to bring them back.</span>
      ) : (
        <Button variant="outline" onClick={() => setAsking(true)} disabled={update.isPending}>
          Not a fit
        </Button>
      )}
      {profileLink}
      <NotAFitDialog
        open={asking}
        onOpenChange={setAsking}
        campaignId={target.campaignId}
        subject={name}
        onConfirm={(rejection) => {
          setAsking(false)
          move({ ...target, stage: NOT_A_FIT_STAGE, rejection }, `${name} marked not a fit`)
        }}
      />
    </div>
  )
}

/**
 * The score: from verdicts with their quotes, or an older score's breakdown
 * with "Older score: no evidence" and Rescore. While the detail loads, a
 * skeleton; when it fails, the row's score with a retry.
 */
function Evidence({
  application,
  detail,
  target,
  requiredSkills,
}: {
  application: Application
  detail: UseQueryResult<ApplicationDetail, Error>
  target: ApplicationRef
  requiredSkills: readonly string[]
}) {
  const canReview = useCanReview()
  // The detail is fresher than the row (a rescore lands there first).
  const scored = detail.data ?? application
  if (scored.score === null) {
    return (
      <p className="text-ink-2">
        Not scored yet. The resume is still being read, or it could not be scored: check the Uploads tab.
      </p>
    )
  }
  if (detail.isPending) {
    return (
      <div className="flex flex-col gap-2.5" aria-busy="true" aria-label="Loading the evidence">
        <ScoreHeadline score={application.score} category={application.category} owner={categoryOwner(application)} />
        <Skeleton className="h-4 w-3/4" />
        <Skeleton className="h-24 w-full" />
      </div>
    )
  }
  if (detail.isError) {
    return (
      <div className="flex flex-col gap-2.5">
        <ScoreHeadline score={application.score} category={application.category} owner={categoryOwner(application)} />
        <div className="flex items-center justify-between gap-2 text-dense text-muted-foreground" role="alert">
          <span>Could not load the evidence for this score.</span>
          <Button variant="outline" size="xs" onClick={() => void detail.refetch()} disabled={detail.isFetching}>
            Retry
          </Button>
        </div>
      </div>
    )
  }
  const data = detail.data
  if (data.assessment) {
    return <AssessmentView assessment={data.assessment} target={target} canReview={canReview} summary={data.summary} />
  }
  return (
    <>
      <OlderScoreNotice target={target} canReview={canReview} />
      <section aria-label="Score" className="flex flex-col gap-2.5">
        <ScoreHeadline score={data.score} category={data.category} owner={categoryOwner(data)} />
        <Recommendation application={data} />
      </section>
      <EvaluationBlock title="Must-haves">
        <MustHaveChips required={requiredSkills} skills={data.skills} />
      </EvaluationBlock>
      <EvaluationBlock title="How the score adds up">
        <ScoreBreakdown application={data} />
      </EvaluationBlock>
    </>
  )
}

type PersonQuery = UseQueryResult<Person, Error>

/** The two latest roles from the Person's extracted profile (their most recent resume). */
function RecentExperience({ person }: { person: PersonQuery }) {
  if (person.isPending) {
    return (
      <EvaluationBlock title="Recent experience">
        <div className="flex flex-col gap-2" aria-busy="true">
          <Skeleton className="h-4 w-3/4" />
          <Skeleton className="h-3 w-1/2" />
        </div>
      </EvaluationBlock>
    )
  }
  // A failed load is reported once, under "Also applied to".
  if (person.isError) return null
  const entries = workEntries(person.data.profile.work_experience).slice(0, 2)
  return (
    <EvaluationBlock title="Recent experience">
      {entries.length === 0 ? (
        <p className="text-dense text-muted-foreground">No work history found on the resume.</p>
      ) : (
        <ul className="flex flex-col gap-2.5">
          {entries.map((entry, index) => (
            <li key={index} className="flex flex-col gap-0.5">
              <span className="font-medium">{workLine(entry)}</span>
              {(entry.duration || entry.description) && (
                <span className="line-clamp-2 text-dense text-muted-foreground">
                  {[entry.duration, entry.description].filter(Boolean).join(" · ")}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </EvaluationBlock>
  )
}

/** The Person's other applications, each linking to its campaign with its panel open. */
function AlsoAppliedTo({ person, applicationId }: { person: PersonQuery; applicationId: string }) {
  let body: ReactNode
  if (person.isPending) {
    body = (
      <div className="flex flex-col gap-2" aria-busy="true">
        <Skeleton className="h-4 w-3/4" />
        <Skeleton className="h-4 w-1/2" />
      </div>
    )
  } else if (person.isError) {
    body = (
      <div className="flex items-center justify-between gap-2 text-dense text-muted-foreground" role="alert">
        <span>Could not load their other applications.</span>
        <Button variant="outline" size="xs" onClick={() => void person.refetch()} disabled={person.isFetching}>
          Retry
        </Button>
      </div>
    )
  } else {
    const others = person.data.applications.filter((item) => item.id !== applicationId)
    body =
      others.length === 0 ? (
        <p className="text-dense text-muted-foreground">No other applications.</p>
      ) : (
        <ul className="flex flex-col border-t text-sm">
          {others.map((item) => (
            <li key={item.id} className="flex items-center gap-3 border-b py-2.5">
              <div className="flex min-w-0 flex-1 flex-col">
                <Link
                  href={applicationHref(item.campaign.id, item.id)}
                  className="truncate font-medium hover:underline focus-visible:underline"
                >
                  {item.campaign.title}
                </Link>
                <span className="text-xs text-muted-foreground">
                  {stageLabel(item.pipeline_stage)} · applied {formatDate(item.created_at)}
                  {item.campaign.status !== "active" && ` · campaign ${item.campaign.status}`}
                </span>
              </div>
              <ScoreCell score={item.score} category={item.category} />
            </li>
          ))}
        </ul>
      )
  }

  return <EvaluationBlock title="Also applied to">{body}</EvaluationBlock>
}
