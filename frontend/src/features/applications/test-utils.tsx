import { vi } from "vitest"

import type { Schema } from "@/lib/api/client"
import { json, problem, toApiCall, type ApiCall } from "@/test/helpers"

import { makeApplication } from "./fixtures"
import type { Application, BulkResult, Stage } from "./model"

/**
 * Test helpers for the applications feature: a fake `/api/v2` behind `fetch`
 * (the shared helpers in `@/test/helpers` do the rest).
 */

export {
  deferred,
  installDomPolyfills,
  json,
  problem,
  renderWithProviders,
  type ApiCall,
} from "@/test/helpers"

export const CAMPAIGN_ID = "11111111-1111-4111-8111-111111111111"

type Person = Schema<"Person">
type ApplicationDetail = Schema<"ApplicationDetail">
type Integrity = Schema<"Integrity">
type Override = (call: ApiCall) => Response | Promise<Response> | undefined

/** The campaign's brief, for the "Not a fit" form's must-haves. */
export const BRIEF = {
  status: "ready",
  version: 1,
  updated_at: "2026-11-01T09:00:00Z",
  current: true,
  fallback: false,
  must_haves: [
    { id: "m1", text: "React", kind: "skill", judged: true },
    { id: "m2", text: "PostgreSQL", kind: "skill", judged: true },
  ],
  nice_to_haves: [],
  min_years: null,
  set_aside: [],
} satisfies Schema<"JudgedRequirements">

/**
 * A fake `/api/v2` on `fetch`: lists `applications` (paged by `page` and
 * `page_size`; filters are asserted from the recorded calls, not applied),
 * answers the campaign, one application, its PATCH (applied to the fake's
 * copy, so a refetch shows it), bulk actions, the CSV export and `people`.
 * An application's detail adds `assessment` and `integrity` (null unless
 * `details` gives them, E7-05); a rescore answers 202 and dismissing flags
 * marks them dismissed; the campaign's rescore preview is `rescorePreview`.
 * `override` answers a call first when it returns a response.
 */
export function installFakeApi({
  applications = Array.from({ length: 3 }, (_, index) => makeApplication(index)),
  total,
  requiredSkills = ["React", "PostgreSQL"],
  people = [],
  details = {},
  rescorePreview = { count: 0, model_calls: 0 },
  override,
}: {
  applications?: Application[]
  total?: number
  requiredSkills?: string[]
  people?: Person[]
  details?: Record<string, Partial<Pick<ApplicationDetail, "assessment" | "integrity">>>
  rescorePreview?: { count: number; model_calls: number }
  override?: Override
} = {}) {
  const calls: ApiCall[] = []
  // The server's copy: PATCHes change it.
  const store = applications.map((application) => ({ ...application }))
  const extra = new Map(
    applications.map((application) => [
      application.id,
      { assessment: null, integrity: null, ...details[application.id] } as Pick<
        ApplicationDetail,
        "assessment" | "integrity"
      >,
    ]),
  )
  const fetchMock = vi.fn(async (request: Request) => {
    const call = await toApiCall(request)
    const { path, url, body } = call
    calls.push(call)
    const custom = await override?.(call)
    if (custom) return custom

    if (request.method === "GET" && /^\/campaigns\/[^/]+\/applications$/.test(path)) {
      const page = Number(url.searchParams.get("page") ?? 1)
      const size = Number(url.searchParams.get("page_size") ?? 20)
      const items = store.slice((page - 1) * size, page * size)
      return json({ items, total: total ?? store.length, page, page_size: size })
    }
    if (request.method === "GET" && /^\/campaigns\/[^/]+\/applications\/export$/.test(path)) {
      return new Response("name,email\n", { headers: { "Content-Type": "text/csv" } })
    }
    if (request.method === "POST" && /^\/campaigns\/[^/]+\/applications\/bulk$/.test(path)) {
      const { action, ids, stage } = body as { action: BulkResult["action"]; ids: string[]; stage?: Stage }
      const known = new Set(store.map((application) => application.id))
      // As the server does: the store moves too, so a refetch keeps the new stage.
      const moved = action === "reject" ? "rejected_manual" : action === "stage" ? stage : undefined
      if (moved) {
        store.forEach((application, index) => {
          if (ids.includes(application.id)) store[index] = { ...application, pipeline_stage: moved }
        })
      }
      return json({
        action,
        affected: ids.filter((id) => known.has(id)),
        not_found: ids.filter((id) => !known.has(id)),
      } satisfies BulkResult)
    }
    if (request.method === "GET" && /^\/campaigns\/[^/]+$/.test(path)) {
      return json({
        id: CAMPAIGN_ID,
        title: "Senior frontend engineer",
        role: "Frontend engineer",
        description: null,
        required_skills: requiredSkills,
        status: "active",
        client: { id: "00000000-0000-4000-8000-00000000c001", name: "General" },
        created_at: "2026-11-01T00:00:00Z",
        updated_at: "2026-11-01T00:00:00Z",
        last_activity_at: "2026-11-01T00:00:00Z",
        counts: { resumes: 0, in_progress: 0, failed: 0, new_resumes_24h: 0, applications: 0, strong_matches: 0 },
      })
    }
    if (request.method === "GET" && /^\/campaigns\/[^/]+\/applications\/rescore$/.test(path)) {
      return json(rescorePreview)
    }
    if (request.method === "POST" && /^\/campaigns\/[^/]+\/applications\/rescore$/.test(path)) {
      const ids = (body as { ids?: string[] } | undefined)?.ids
      return json({ count: ids?.length ?? rescorePreview.count }, 202)
    }
    const rescore = /^\/applications\/([^/]+)\/rescore$/.exec(path)
    if (request.method === "POST" && rescore) return json({ count: 1 }, 202)
    const dismiss = /^\/applications\/([^/]+)\/integrity\/dismiss$/.exec(path)
    if (request.method === "POST" && dismiss) {
      const integrity = extra.get(dismiss[1])?.integrity
      if (!integrity || integrity.flags.length === 0) {
        return problem(422, "Unprocessable Content", "This candidate's resume has no flags to dismiss")
      }
      const dismissed: Integrity = { ...integrity, dismissed: true }
      extra.set(dismiss[1], { ...extra.get(dismiss[1])!, integrity: dismissed })
      return json(dismissed)
    }
    const detail = /^\/applications\/([^/]+)$/.exec(path)
    if (detail) {
      const index = store.findIndex((application) => application.id === detail[1])
      if (index === -1) return problem(404, "Not Found", "Application not found")
      if (request.method === "PATCH") {
        // As the server does: a category is a person's, over the AI's (E7-06); the rejection is logged, not stored.
        const { rejection: _rejection, category, ...fields } = body as Partial<Application> & { rejection?: unknown }
        const current = store[index]
        const categories =
          category === undefined ? {} : { reviewer_category: category, category: category ?? current.ai_category }
        store[index] = { ...current, ...fields, ...categories, updated_at: "2026-11-18T12:00:00Z" }
        return json(store[index])
      }
      if (request.method === "GET") return json({ ...store[index], ...extra.get(detail[1]) })
    }
    if (request.method === "GET" && /^\/campaigns\/[^/]+\/brief$/.test(path)) return json(BRIEF)
    const person = /^\/people\/([^/]+)$/.exec(path)
    if (request.method === "GET" && person) {
      const found = people.find((candidate) => candidate.id === person[1])
      return found ? json(found) : problem(404, "Not Found", "Person not found")
    }
    return problem(404, "Not Found")
  })
  vi.stubGlobal("fetch", fetchMock)

  /** The calls to one endpoint, e.g. `callsTo("GET", /\/applications$/)`. */
  const callsTo = (method: string, pattern: RegExp) =>
    calls.filter((call) => call.method === method && pattern.test(call.path))
  /** Change what the detail answers next (a rescore that finished, flags…). */
  const setDetail = (applicationId: string, patch: Partial<Pick<ApplicationDetail, "assessment" | "integrity">>) =>
    extra.set(applicationId, { ...extra.get(applicationId)!, ...patch })
  return { calls, callsTo, fetchMock, store, setDetail }
}

export const LIST_PATH = /^\/campaigns\/[^/]+\/applications$/
