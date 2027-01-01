"use client"

import { queryOptions, useQuery } from "@tanstack/react-query"

import { api, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"

/*
 * The active agency (`GET /agency`, any member): its name, and since E7-08
 * whether new campaigns use blind review. Settings → Agency changes it; the
 * new campaign form starts from its default.
 */

export type Agency = Schema<"Agency">

export function agencyQuery() {
  return queryOptions({
    queryKey: queryKeys.agency.all,
    queryFn: ({ signal }) => api.GET("/agency", { signal }).then(unwrap),
  })
}

export function useAgency() {
  return useQuery(agencyQuery())
}
