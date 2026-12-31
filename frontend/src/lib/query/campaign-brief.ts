import { queryOptions } from "@tanstack/react-query"

import { api, unwrap, type Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"

export type JudgedRequirements = Schema<"JudgedRequirements">

/** How often the brief is checked while it is being read (a model call: seconds). */
export const BRIEF_POLL_MS = 3000

/**
 * What a campaign's candidates are judged on: its brief's must-haves and
 * nice-to-haves. Read again every few seconds while a new version is being read.
 * The campaign's workspace shows it; the "Not a fit" form names its must-haves.
 */
export function campaignBriefQuery(campaignId: string) {
  return queryOptions({
    queryKey: queryKeys.campaigns.brief(campaignId),
    queryFn: ({ signal }) =>
      api.GET("/campaigns/{campaign_id}/brief", { params: { path: { campaign_id: campaignId } }, signal }).then(unwrap),
    refetchInterval: (query) => (query.state.data?.status === "reading" ? BRIEF_POLL_MS : false),
  })
}
