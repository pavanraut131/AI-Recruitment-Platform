"use client"

import { queryOptions, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"

import { api, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"

import {
  MOVING_STATUSES,
  POLL_MS,
  type AgentRun,
  type AgentRunDetail,
  type AgentSuggestion,
  type SuggestionStatus,
} from "./model"

/*
 * Server state for the Talent pool tab (ADR 0007; EPIC-06-08 §9, E8-06): the
 * campaign's newest run, that run's detail, and the three writes (start,
 * decide, stop). The campaign's event stream (`useCampaignEvents`, mounted by
 * the workspace) patches these keys as the run moves on; a moving run is also
 * polled, so the tab keeps up if the stream is down.
 */

/** Only the newest run is shown: the tab is about the search in hand. */
const LIST_PARAMS = { limit: 1 } as const

export function latestRunQuery(campaignId: string) {
  return queryOptions({
    queryKey: queryKeys.agentRuns.list(campaignId, LIST_PARAMS),
    queryFn: ({ signal }) =>
      api
        .GET("/campaigns/{campaign_id}/agent-runs", {
          params: { path: { campaign_id: campaignId }, query: LIST_PARAMS },
          signal,
        })
        .then(unwrap),
    select: (runs: AgentRun[]) => runs[0] ?? null,
  })
}

function pollWhileMoving(status: AgentRun["status"] | undefined): number | false {
  return status !== undefined && MOVING_STATUSES.has(status) ? POLL_MS : false
}

/** The campaign's newest run (`null`: never run), polled while it moves on. */
export function useLatestRun(campaignId: string) {
  return useQuery({
    ...latestRunQuery(campaignId),
    refetchInterval: (query) => pollWhileMoving(query.state.data?.[0]?.status),
  })
}

export function runDetailQuery(runId: string) {
  return queryOptions({
    queryKey: queryKeys.agentRuns.detail(runId),
    queryFn: ({ signal }) =>
      api
        .GET("/agent-runs/{run_id}", {
          params: { path: { run_id: runId } },
          signal,
        })
        .then(unwrap),
  })
}

/** A run's brief, queries, suggestions and decisions, polled while it moves on. */
export function useRunDetail(runId: string | undefined) {
  return useQuery({
    ...runDetailQuery(runId ?? ""),
    enabled: runId !== undefined,
    refetchInterval: (query) => pollWhileMoving(query.state.data?.status),
  })
}

/** The team's names by user id, to say who decided (only for roles that may read the team). */
export function useTeamNames(enabled: boolean) {
  const params = { page: 1, page_size: 100 }
  return useQuery({
    queryKey: queryKeys.team.members(params),
    queryFn: ({ signal }) => api.GET("/team/members", { params: { query: params }, signal }).then(unwrap),
    enabled,
    select: (page) => new Map(page.items.map((member) => [member.user.id, member.user.display_name])),
    meta: { errorToast: false },
  })
}

function invalidateRuns(queryClient: QueryClient, campaignId: string, runId?: string) {
  void queryClient.invalidateQueries({
    queryKey: queryKeys.agentRuns.campaignLists(campaignId),
  })
  if (runId)
    void queryClient.invalidateQueries({
      queryKey: queryKeys.agentRuns.detail(runId),
    })
}

/**
 * `POST /campaigns/{id}/agent-runs`. Each call sends a new `Idempotency-Key`
 * that a retry of the same request reuses, so a request the network repeats
 * starts one run. The tab shows a failure itself (a 409 names the active run,
 * a 429 the daily cap), so the error toast is off.
 */
export function useStartRun(campaignId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (idempotencyKey: string) =>
      api
        .POST("/campaigns/{campaign_id}/agent-runs", {
          params: {
            path: { campaign_id: campaignId },
            header: { "Idempotency-Key": idempotencyKey },
          },
          body: {},
        })
        .then(unwrap),
    meta: { errorToast: false },
    onSuccess: (run) => {
      queryClient.setQueryData(queryKeys.agentRuns.list(campaignId, LIST_PARAMS), [run])
      invalidateRuns(queryClient, campaignId)
    },
    onError: () => invalidateRuns(queryClient, campaignId),
  })
}

export type Decision = Schema<"DecisionIn">

const STATUS_OF_DECISION: Record<Decision["decision"], SuggestionStatus> = {
  approve: "approved",
  skip: "skipped",
}

/**
 * `POST /agent-runs/{id}/decisions`: one decision, saved at once (spec §4.2
 * step 5). The card shows it straight away; the apply step then adds an
 * approved person to Sourced, and the run's events bring the card's "Added".
 * A failure rolls the card back and the toast says why.
 */
export function useDecide(campaignId: string, runId: string) {
  const queryClient = useQueryClient()
  const detailKey = queryKeys.agentRuns.detail(runId)
  return useMutation({
    mutationFn: (decision: Decision) =>
      api
        .POST("/agent-runs/{run_id}/decisions", {
          params: { path: { run_id: runId } },
          body: { decisions: [decision] },
        })
        .then(unwrap),
    onMutate: async (decision) => {
      await queryClient.cancelQueries({ queryKey: detailKey })
      const previous = queryClient.getQueryData<AgentRunDetail>(detailKey)
      queryClient.setQueryData<AgentRunDetail>(detailKey, (run) =>
        run
          ? {
              ...run,
              suggestions: run.suggestions.map((suggestion): AgentSuggestion =>
                suggestion.id === decision.suggestion_id
                  ? {
                      ...suggestion,
                      status: STATUS_OF_DECISION[decision.decision],
                    }
                  : suggestion,
              ),
            }
          : run,
      )
      return { previous }
    },
    onError: (_error, _decision, context) => {
      if (context?.previous) queryClient.setQueryData(detailKey, context.previous)
    },
    onSettled: () => invalidateRuns(queryClient, campaignId, runId),
  })
}

/** `POST /agent-runs/{id}/cancel`: undecided suggestions are dropped; people already added stay. */
export function useCancelRun(campaignId: string, runId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () =>
      api
        .POST("/agent-runs/{run_id}/cancel", {
          params: { path: { run_id: runId } },
        })
        .then(unwrap),
    onSettled: () => invalidateRuns(queryClient, campaignId, runId),
  })
}
