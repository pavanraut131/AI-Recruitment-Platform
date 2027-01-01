import { queryOptions, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { toast } from "sonner"

import { api, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"
import type { Application, Category, Rejection, Stage } from "@/lib/applications"

/*
 * One application: its query and its edits (stage, notes, a rescore, dismissing
 * its flags), shared by the review panel (`features/applications`) and the
 * Person profile (`features/people`). An edit keeps every cached copy of the
 * application in step (ADR 0007): its detail, the campaign's table pages and
 * the Person's applications.
 */

type ApplicationPage = Schema<"ApplicationPage">
type ApplicationDetail = Schema<"ApplicationDetail">
type Integrity = Schema<"Integrity">
type Person = Schema<"Person">

export function applicationQueryOptions(applicationId: string) {
  return queryOptions({
    queryKey: queryKeys.applications.detail(applicationId),
    queryFn: ({ signal }) =>
      api
        .GET("/applications/{application_id}", { params: { path: { application_id: applicationId } }, signal })
        .then(unwrap),
  })
}

/** Where an application is cached besides its own detail. */
export type ApplicationRef = {
  applicationId: string
  campaignId: string
  /** The Person, to update their profile's list of applications (when known). */
  personId?: string
}

type Snapshot = [readonly unknown[], unknown][]

/** Apply `patch` to every cached copy of the application; returns the previous data, to roll back. */
function patchCachedApplication(
  queryClient: QueryClient,
  { applicationId, campaignId, personId }: ApplicationRef,
  patch: Partial<Application>,
): Snapshot {
  const snapshot: Snapshot = []
  const remember = (key: readonly unknown[]) => snapshot.push([key, queryClient.getQueryData(key)])

  const detailKey = queryKeys.applications.detail(applicationId)
  remember(detailKey)
  queryClient.setQueryData<Application>(detailKey, (application) => (application ? { ...application, ...patch } : application))

  for (const [key] of queryClient.getQueriesData<ApplicationPage>({
    queryKey: queryKeys.applications.campaignLists(campaignId),
  })) {
    remember(key)
    queryClient.setQueryData<ApplicationPage>(key, (page) => {
      if (!page?.items.some((item) => item.id === applicationId)) return page
      // Only the edited item is a new object: the table's memoised rows re-render that row only.
      return { ...page, items: page.items.map((item) => (item.id === applicationId ? { ...item, ...patch } : item)) }
    })
  }

  if (personId) {
    const personKey = queryKeys.people.detail(personId)
    remember(personKey)
    const { pipeline_stage, updated_at } = patch
    queryClient.setQueryData<Person>(personKey, (person) =>
      person
        ? {
            ...person,
            applications: person.applications.map((item) =>
              item.id === applicationId
                ? {
                    ...item,
                    ...(pipeline_stage !== undefined && { pipeline_stage }),
                    ...(updated_at !== undefined && { updated_at }),
                  }
                : item,
            ),
          }
        : person,
    )
  }
  return snapshot
}

function restore(queryClient: QueryClient, snapshot: Snapshot) {
  for (const [key, data] of snapshot) queryClient.setQueryData(key, data)
}

/**
 * Copy the server's answer into the caches (fields the server set, like
 * `updated_at`). The answer is an `Application`, without the detail's
 * assessment and integrity, so it is merged into a cached detail, never
 * stored as one: an uncached detail is fetched when shown.
 */
function storeApplication(queryClient: QueryClient, ref: ApplicationRef, application: Application) {
  patchCachedApplication(queryClient, ref, application)
}

function patchApplication(applicationId: string, body: Schema<"ApplicationUpdate">) {
  return api
    .PATCH("/applications/{application_id}", { params: { path: { application_id: applicationId } }, body })
    .then(unwrap)
}

/** A stage move; "Not a fit" (`rejected_manual`) carries its reason, which the API requires. */
export type StageChange = ApplicationRef &
  ({ stage: Exclude<Stage, "rejected_manual"> | null; rejection?: never } | { stage: "rejected_manual"; rejection: Rejection })

/**
 * Move one application to a stage (or back to unreviewed, `null`),
 * optimistically: the panel, the table row and the Person's applications show
 * the new stage at once and are restored if the request fails (the global
 * mutation handler toasts the problem). Counts by stage are refreshed after.
 */
export function useUpdateApplicationStage() {
  const queryClient = useQueryClient()
  return useMutation<Application, Error, StageChange, { snapshot: Snapshot }>({
    mutationFn: ({ applicationId, stage, rejection }) =>
      patchApplication(applicationId, rejection ? { pipeline_stage: stage, rejection } : { pipeline_stage: stage }),
    onMutate: async (change) => {
      const { applicationId, campaignId, personId, stage } = change
      // A refetch in flight would overwrite the optimistic stage with the old one.
      await Promise.all([
        queryClient.cancelQueries({ queryKey: queryKeys.applications.detail(applicationId) }),
        queryClient.cancelQueries({ queryKey: queryKeys.applications.campaignLists(campaignId) }),
        personId ? queryClient.cancelQueries({ queryKey: queryKeys.people.detail(personId) }) : undefined,
      ])
      return { snapshot: patchCachedApplication(queryClient, change, { pipeline_stage: stage }) }
    },
    onError: (_error, _change, context) => {
      if (context) restore(queryClient, context.snapshot)
    },
    onSuccess: (application, change) => storeApplication(queryClient, change, application),
    onSettled: (_data, _error, { applicationId, campaignId, personId }) =>
      Promise.all([
        // The table's stage filter may now include or exclude the row.
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.detail(applicationId) }),
        // Counts by stage: the campaign's stats (below its detail key), Home and workspace stats.
        queryClient.invalidateQueries({ queryKey: queryKeys.campaigns.detail(campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.home.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.stats.all }),
        personId ? queryClient.invalidateQueries({ queryKey: queryKeys.people.detail(personId) }) : undefined,
      ]),
  })
}

export type CategoryChange = ApplicationRef & {
  /** A person's category; `null` goes back to the AI's. */
  category: Category | null
  /** The AI's, shown at once when a person's is cleared. */
  aiCategory: Category | null
}

/**
 * Set a person's category over the AI's, or clear it (E7-06, spec EPIC-07
 * §9.2). The AI's stays: the API keeps it as `ai_category`. Optimistic like a
 * stage move; the table (its category filter), Home and Insights' counts are
 * refreshed after.
 */
export function useUpdateApplicationCategory() {
  const queryClient = useQueryClient()
  return useMutation<Application, Error, CategoryChange, { snapshot: Snapshot }>({
    mutationFn: ({ applicationId, category }) => patchApplication(applicationId, { category }),
    onMutate: async (change) => {
      const { applicationId, campaignId, personId, category, aiCategory } = change
      await Promise.all([
        queryClient.cancelQueries({ queryKey: queryKeys.applications.detail(applicationId) }),
        queryClient.cancelQueries({ queryKey: queryKeys.applications.campaignLists(campaignId) }),
        personId ? queryClient.cancelQueries({ queryKey: queryKeys.people.detail(personId) }) : undefined,
      ])
      const fields = { category: category ?? aiCategory, reviewer_category: category }
      return { snapshot: patchCachedApplication(queryClient, change, fields) }
    },
    onError: (_error, _change, context) => {
      if (context) restore(queryClient, context.snapshot)
    },
    onSuccess: (application, change) => storeApplication(queryClient, change, application),
    onSettled: (_data, _error, { applicationId, campaignId, personId }) =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.detail(applicationId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.campaigns.detail(campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.home.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.stats.all }),
        personId ? queryClient.invalidateQueries({ queryKey: queryKeys.people.detail(personId) }) : undefined,
      ]),
  })
}

/**
 * Save an application's notes (empty → `null`) and store the result in the
 * caches. A plain function rather than a mutation hook: the notes editor also
 * calls it while unmounting (closing the panel, switching candidates), when a
 * hook's callbacks would no longer run. Failures throw an `ApiProblem`; the
 * editor shows them.
 */
export async function saveApplicationNotes(queryClient: QueryClient, ref: ApplicationRef, notes: string): Promise<void> {
  const application = await patchApplication(ref.applicationId, { notes: notes.trim() === "" ? null : notes })
  storeApplication(queryClient, ref, application)
}

/** How often a rescored application is read again while its new score is on the way, and for how long. */
export const RESCORE_POLL_MS = 3_000
export const RESCORE_WAIT_MS = 90_000

/**
 * Rescore one application (E7-05, spec EPIC-07 §6.6): one model call on the AI
 * queue. The score arrives later, so after the request the detail is read
 * again every few seconds until its assessment changes (or a minute and a half
 * has passed: the task may wait for quota). Then the table, Home and the
 * Person's applications are refreshed once.
 *
 * `assessmentId` is the current score's (`null`: an older score or none).
 */
export function useRescoreApplication(ref: ApplicationRef, assessmentId: string | null) {
  const queryClient = useQueryClient()
  // The assessment the rescore replaces, and until when to wait for it.
  const [pending, setPending] = useState<{ replaces: string | null; until: number } | null>(null)
  const waiting = pending !== null && pending.replaces === assessmentId

  const request = useMutation({
    mutationFn: () =>
      api
        .POST("/applications/{application_id}/rescore", {
          params: { path: { application_id: ref.applicationId } },
        })
        .then(unwrap),
    onSuccess: () => {
      setPending({ replaces: assessmentId, until: Date.now() + RESCORE_WAIT_MS })
      toast.success("Rescoring. The new score shows here in a moment.")
    },
  })

  useEffect(() => {
    if (!waiting || pending === null) return
    const until = pending.until
    const timer = setInterval(() => {
      if (Date.now() > until) {
        setPending(null)
        return
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.applications.detail(ref.applicationId) })
    }, RESCORE_POLL_MS)
    return () => clearInterval(timer)
  }, [waiting, pending, queryClient, ref.applicationId])

  // The new score arrived (once per rescore): refresh the other places that show it.
  const arrived = pending !== null && pending.replaces !== assessmentId
  useEffect(() => {
    if (!arrived) return
    void Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(ref.campaignId) }),
      queryClient.invalidateQueries({ queryKey: queryKeys.applications.rescores(ref.campaignId) }),
      queryClient.invalidateQueries({ queryKey: queryKeys.home.all }),
      ref.personId ? queryClient.invalidateQueries({ queryKey: queryKeys.people.detail(ref.personId) }) : undefined,
    ])
  }, [arrived, queryClient, ref.campaignId, ref.personId])

  return { rescore: () => request.mutate(), requesting: request.isPending, waiting }
}

/**
 * Dismiss the resume's integrity flags on this application, with an optional
 * note (E7-05, spec EPIC-07 §7.3). The flags stay, marked dismissed: the
 * detail is updated with the answer, and the table's "Flagged" filter and
 * Home's count are refreshed.
 */
export function useDismissFlags(ref: ApplicationRef) {
  const queryClient = useQueryClient()
  return useMutation<Integrity, Error, { note: string }>({
    mutationFn: ({ note }) =>
      api
        .POST("/applications/{application_id}/integrity/dismiss", {
          params: { path: { application_id: ref.applicationId } },
          body: { note: note.trim() === "" ? null : note.trim() },
        })
        .then(unwrap),
    onSuccess: (integrity) => {
      queryClient.setQueryData<ApplicationDetail>(queryKeys.applications.detail(ref.applicationId), (detail) =>
        detail ? { ...detail, integrity } : detail,
      )
      toast.success("Flags dismissed")
    },
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(ref.campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.home.all }),
      ]),
  })
}

/**
 * "Show identity" in a blind campaign (E7-08, spec EPIC-07 §4.6): the
 * application with who it is, to this user from now on (recorded once, in the
 * decision log). The detail takes the answer; every list that showed the
 * label (the campaign's table, its uploads, Home, the agent's suggestions) is
 * fetched again.
 */
export function useRevealIdentity(ref: ApplicationRef) {
  const queryClient = useQueryClient()
  return useMutation<ApplicationDetail, Error, void>({
    mutationFn: () =>
      api
        .POST("/applications/{application_id}/reveal", { params: { path: { application_id: ref.applicationId } } })
        .then(unwrap),
    onSuccess: (detail) => {
      queryClient.setQueryData<ApplicationDetail>(queryKeys.applications.detail(ref.applicationId), detail)
    },
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.applications.campaignLists(ref.campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.resumes.campaignLists(ref.campaignId) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.agentRuns.details() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.home.all }),
      ]),
  })
}
