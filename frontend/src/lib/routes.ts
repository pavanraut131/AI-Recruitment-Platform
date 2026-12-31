import type { CategoryTone, Stage } from "@/lib/applications"

/**
 * Links between screens that belong to different features (the review panel
 * links to the Person profile and back, both link to campaigns), so neither
 * feature hard-codes the other's URL keys.
 */

/** An application in its campaign: the Candidates tab with its review panel open (`open`, E1-05). */
export function applicationHref(campaignId: string, applicationId: string): string {
  return `/campaigns/${encodeURIComponent(campaignId)}?open=${encodeURIComponent(applicationId)}`
}

/** A Person's profile, optionally showing one of their applications (`application`, E1-07). */
export function personHref(personId: string, applicationId?: string): string {
  const path = `/people/${encodeURIComponent(personId)}`
  return applicationId ? `${path}?application=${encodeURIComponent(applicationId)}` : path
}

/** A campaign's workspace, on its default tab (Candidates) or on `tab` (`?tab=`, E1-04; `talent`, E8-06). */
export function campaignHref(campaignId: string, tab?: "uploads" | "talent" | "insights" | "settings"): string {
  const path = `/campaigns/${encodeURIComponent(campaignId)}`
  return tab ? `${path}?tab=${tab}` : path
}

/**
 * A campaign's Candidates tab filtered to `stage` and/or category `tones`, as
 * its URL state reads them (`?stage=`, `?cat=`; features/applications/url-state).
 * Home's pipeline and next-best actions link here.
 */
export function candidatesHref(
  campaignId: string,
  { stage, tones, flagged }: { stage?: Stage; tones?: readonly CategoryTone[]; flagged?: boolean } = {},
): string {
  const params = new URLSearchParams()
  if (tones && tones.length > 0) params.set("cat", tones.join(","))
  if (stage) params.set("stage", stage)
  if (flagged) params.set("flagged", "true")
  const query = params.toString().replaceAll("%2C", ",")
  return query ? `${campaignHref(campaignId)}?${query}` : campaignHref(campaignId)
}
