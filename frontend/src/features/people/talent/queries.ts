"use client"

import { keepPreviousData, queryOptions, useQuery } from "@tanstack/react-query"

import { api, isApiProblem, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys, type PeopleListParams, type TalentSearchParams } from "@/lib/api/query-keys"
import { shouldRetry } from "@/lib/query/query-client"

export type PersonListItem = Schema<"PersonListItem">
export type TalentSearchHit = Schema<"TalentSearchHit">
export type SnippetPart = Schema<"SnippetPart">

/** A search is fresh this long: each request embeds the query, one call to the AI provider. */
const SEARCH_STALE_TIME_MS = 5 * 60_000

export function peopleListQuery(params: PeopleListParams) {
  return queryOptions({
    queryKey: queryKeys.people.list(params),
    queryFn: ({ signal }) => api.GET("/people", { params: { query: params }, signal }).then(unwrap),
  })
}

/** One page of people. The previous page stays on screen while the next search or page loads. */
export function usePeople(params: PeopleListParams, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({ ...peopleListQuery(params), placeholderData: keepPreviousData, enabled })
}

export function talentSearchQuery(params: TalentSearchParams) {
  return queryOptions({
    queryKey: queryKeys.people.search(params),
    queryFn: ({ signal }) => api.GET("/talent/search", { params: { query: params }, signal }).then(unwrap),
    staleTime: SEARCH_STALE_TIME_MS,
    // A 503 is the provider's quota (with Retry-After, about a minute): retrying within seconds
    // only delays the error. Other failures retry as everywhere.
    retry: (failureCount, error) => !(isApiProblem(error) && error.status === 503) && shouldRetry(failureCount, error),
  })
}

/**
 * The talent pool searched by meaning and words (E6-06, `GET /talent/search`): the best matches,
 * best first, each with the profile sections that matched. The previous results stay on screen
 * while the next search loads.
 */
export function useTalentSearch(params: TalentSearchParams, { enabled }: { enabled: boolean }) {
  return useQuery({ ...talentSearchQuery(params), placeholderData: keepPreviousData, enabled })
}
