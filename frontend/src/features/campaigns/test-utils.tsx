import { QueryClientProvider } from "@tanstack/react-query"
import { render } from "@testing-library/react"
import { NuqsTestingAdapter, type OnUrlUpdateFunction } from "nuqs/adapters/testing"
import { vi } from "vitest"

import type { Schema } from "@/lib/api/client"
import { PROBLEM_MEDIA_TYPE } from "@/lib/api/problem"
import { makeQueryClient } from "@/lib/query/query-client"
import { signInForTest } from "@/test/auth"

/*
 * Test helpers for the campaigns feature: the app's real QueryClient (minus
 * retries) and nuqs's testing adapter around the UI, and a stubbed `fetch`
 * that answers `/api/v2` requests by method and path, the same way
 * src/lib/api/client.test.ts stubs it.
 */

type Handler = (request: Request, match: { url: URL; params: Record<string, string> }) => Response | Promise<Response>

/**
 * Stubs `fetch` for the generated client. Routes are `"METHOD /path"` with
 * `{name}` segments, relative to `/api/v2`, e.g. `"GET /campaigns/{id}"`.
 * An unmatched request fails the test loudly with a 599.
 */
export function mockApi(routes: Record<string, Handler>) {
  // The client pickers' list and the agency (blind review's default), unless a test routes them itself.
  const withDefaults: Record<string, Handler> = {
    "GET /clients": () => json(pageOf([GENERAL_CLIENT])),
    "GET /agency": () => json(AGENCY),
    ...routes,
  }
  const compiled = Object.entries(withDefaults).map(([route, handler]) => {
    const [method, path] = route.split(" ")
    const names: string[] = []
    const pattern = new RegExp(
      `^/api/v2${path.replace(/\{(\w+)\}/g, (_, name: string) => {
        names.push(name)
        return "([^/]+)"
      })}$`,
    )
    return { method, pattern, names, handler }
  })
  const fetchMock = vi.fn(async (request: Request) => {
    const url = new URL(request.url)
    for (const { method, pattern, names, handler } of compiled) {
      const found = request.method === method ? pattern.exec(url.pathname) : null
      if (!found) continue
      const params = Object.fromEntries(names.map((name, index) => [name, decodeURIComponent(found[index + 1])]))
      return handler(request, { url, params })
    }
    return new Response(`No mock for ${request.method} ${url.pathname}`, { status: 599 })
  })
  vi.stubGlobal("fetch", fetchMock)
  return fetchMock
}

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })
}

export function problem(status: number, title: string, detail?: string, errors?: Schema<"FieldError">[]): Response {
  return new Response(JSON.stringify({ type: "about:blank", title, status, detail, errors }), {
    status,
    headers: { "Content-Type": PROBLEM_MEDIA_TYPE },
  })
}

/** A promise the test resolves by hand, to observe loading states. */
export function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

export function renderWithProviders(
  ui: React.ReactElement,
  {
    searchParams = "",
    onUrlUpdate,
    me,
  }: {
    searchParams?: string
    onUrlUpdate?: OnUrlUpdateFunction
    /** The signed-in user (default: an owner, every permission). */
    me?: Schema<"Me"> | null
  } = {},
) {
  const queryClient = makeQueryClient()
  queryClient.setDefaultOptions({
    queries: { ...queryClient.getDefaultOptions().queries, retry: false },
  })
  signInForTest(queryClient, me)
  const result = render(
    <QueryClientProvider client={queryClient}>
      <NuqsTestingAdapter searchParams={searchParams} onUrlUpdate={onUrlUpdate} hasMemory>
        {ui}
      </NuqsTestingAdapter>
    </QueryClientProvider>,
  )
  return { ...result, queryClient }
}

/** The active agency: new campaigns aren't blind unless a test says so. */
export const AGENCY: Schema<"Agency"> = {
  id: "a0000000-0000-4000-8000-000000000001",
  name: "Northbank Talent",
  slug: "northbank",
  blind_review_default: false,
}

export const CAMPAIGN_ID = "11111111-1111-4111-8111-111111111111"

export function clientFixture(overrides: Partial<Schema<"Client">> = {}): Schema<"Client"> {
  return {
    id: "00000000-0000-4000-8000-00000000c001",
    name: "General",
    status: "active",
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-01T09:00:00Z",
    ...overrides,
  }
}

/** The agency's one client in most tests (every campaign fixture is run for it). */
export const GENERAL_CLIENT = clientFixture()

export function campaignFixture(overrides: Partial<Schema<"Campaign">> = {}): Schema<"Campaign"> {
  return {
    id: CAMPAIGN_ID,
    title: "Backend hire, Q1",
    role: "Backend Engineer",
    description: "Build our APIs.",
    required_skills: ["Python", "PostgreSQL"],
    status: "active",
    blind_review: false,
    client: { id: "00000000-0000-4000-8000-00000000c001", name: "General" },
    created_at: "2026-11-10T09:00:00Z",
    updated_at: "2026-11-10T09:00:00Z",
    last_activity_at: "2026-11-17T09:00:00Z",
    counts: { resumes: 12, in_progress: 2, failed: 1, new_resumes_24h: 3, applications: 9, strong_matches: 4, by_stage: { unreviewed: 0, sourced: 0, screened: 0, phone_call: 0, technical: 0, offer: 0, hired: 0, rejected_manual: 0 } },
    ...overrides,
  }
}

export function pageOf<T>(items: T[], { total = items.length, page = 1, page_size = 20 } = {}) {
  return { items, total, page, page_size }
}

export function briefFixture(overrides: Partial<Schema<"JudgedRequirements">> = {}): Schema<"JudgedRequirements"> {
  return {
    status: "ready",
    version: 2,
    updated_at: new Date(Date.now() - 2 * 60_000).toISOString(),
    current: true,
    fallback: false,
    must_haves: [
      { id: "m1", text: "Go", kind: "skill", judged: true },
      { id: "m2", text: "PostgreSQL", kind: "skill", judged: true },
      { id: "m3", text: "Right to work in the UK", kind: "credential", judged: false },
    ],
    nice_to_haves: [{ id: "n1", text: "Kubernetes", kind: "skill", judged: true }],
    min_years: 3,
    set_aside: [{ text: "Under 35", attribute: "age" }],
    ...overrides,
  }
}

export function statsFixture(overrides: Partial<Schema<"CampaignStats">> = {}): Schema<"CampaignStats"> {
  return {
    resumes: { total: 12, pending: 1, extracting: 0, processing: 1, done: 9, failed: 1, quota_exceeded: 0 },
    applications: {
      total: 9,
      by_category: { strong_match: 4, moderate_match: 3, weak_match: 1, low_match: 1 },
      by_stage: {
        unreviewed: 9,
        sourced: 0,
        screened: 0,
        phone_call: 0,
        technical: 0,
        offer: 0,
        hired: 0,
        rejected_manual: 0,
      },
    },
    avg_score: 71.4,
    score_histogram: [],
    top_skills: [],
    ...overrides,
  }
}
