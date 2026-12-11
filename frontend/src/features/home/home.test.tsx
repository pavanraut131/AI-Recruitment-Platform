import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"

import type { Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"
import { makeQueryClient } from "@/lib/query/query-client"
import { meAs, meFixture } from "@/test/auth"
import { deferred, json, problem, renderWithProviders, toApiCall, type ApiCall } from "@/test/helpers"

import { Home } from "./home"
import { HOME_POLL_MS, homeQuery } from "./queries"
import { homeFacts, timeOfDayGreeting } from "./summary"

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

type HomeData = Schema<"Home">

const BACKEND = "c0000000-0000-4000-8000-000000000001"
const DATA = "c0000000-0000-4000-8000-000000000002"

function makeCampaign(overrides: Partial<Schema<"Campaign">> = {}): Schema<"Campaign"> {
  return {
    id: BACKEND,
    title: "Backend hire, Q1",
    role: "Backend Engineer",
    description: null,
    required_skills: ["Python"],
    status: "active",
    client: { id: "00000000-0000-4000-8000-00000000c001", name: "General" },
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-01T09:00:00Z",
    last_activity_at: "2026-11-17T09:00:00Z",
    counts: { resumes: 12, in_progress: 2, failed: 1, new_resumes_24h: 5, applications: 9, strong_matches: 4, by_stage: { unreviewed: 0, screened: 0, phone_call: 0, technical: 0, offer: 0, hired: 0, rejected_manual: 0 } },
    ...overrides,
  }
}

function makeProcessing(id: string, overrides: Partial<Schema<"ProcessingResume">> = {}): Schema<"ProcessingResume"> {
  return {
    id,
    campaign_id: BACKEND,
    campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" },
    filename: `${id}.pdf`,
    size_bytes: 120_000,
    status: "extracting",
    processing_step: null,
    error_message: null,
    retry_count: 0,
    application_id: null,
    uploaded_at: "2026-11-18T09:00:00Z",
    updated_at: "2026-11-18T09:00:00Z",
    ...overrides,
  }
}

function makeMatch(id: string, overrides: Partial<Schema<"RecentMatch">> = {}): Schema<"RecentMatch"> {
  return {
    id,
    campaign: { id: DATA, title: "Data team", status: "active" },
    person: { id: `person-${id}`, name: "Ada Lovelace", email: "ada@example.com", current_role: null },
    score: 91,
    category: "strong_match",
    pipeline_stage: null,
    created_at: "2026-11-18T08:00:00Z",
    ...overrides,
  }
}

// The Home v2 parts (H1), empty: this screen does not show them yet (H2).
const HOME_V2_EMPTY: Pick<HomeData, "ready_for_review" | "attention" | "week" | "onboarding"> = {
  ready_for_review: { total: 0, items: [] },
  attention: { failed_resumes: [], stuck: [], offers_waiting: { count: 0, oldest: null }, quiet_campaigns: [] },
  week: {
    days: ["2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18"].map((date) => ({ date, resumes: 0, strong_matches: 0 })),
    previous: { resumes: 0, strong_matches: 0 },
  },
  onboarding: { client: true, campaign: true, resume: true, teammate: false },
}

const HOME: HomeData = {
  active_campaigns: [
    makeCampaign(),
    makeCampaign({
      id: DATA,
      title: "Data team",
      role: "Data Engineer",
      counts: { resumes: 3, in_progress: 0, failed: 0, new_resumes_24h: 0, applications: 3, strong_matches: 0, by_stage: { unreviewed: 0, screened: 0, phone_call: 0, technical: 0, offer: 0, hired: 0, rejected_manual: 0 } },
    }),
  ],
  processing: {
    total: 12,
    items: [
      makeProcessing("cv-ada", { status: "processing" }),
      makeProcessing("cv-bob", { status: "pending", campaign_id: DATA, campaign: { id: DATA, title: "Data team", status: "active" } }),
    ],
    last_processed_at: null,
  },
  recent_strong_matches: [
    makeMatch("app-1"),
    makeMatch("app-2", { person: { id: "person-2", name: null, email: null, current_role: null }, score: 93 }),
    makeMatch("app-3", {
      person: { id: "person-3", name: "Grace Hopper", email: null, current_role: null },
      pipeline_stage: "phone_call",
      score: 95,
    }),
  ],
  ...HOME_V2_EMPTY,
}

const EMPTY_HOME: HomeData = {
  active_campaigns: [],
  processing: { total: 0, items: [], last_processed_at: null },
  recent_strong_matches: [],
  ...HOME_V2_EMPTY,
}

function stats({
  total = 2,
  active = 2,
  unreviewed = 7,
}: { total?: number; active?: number; unreviewed?: number } = {}): Schema<"Stats"> {
  return {
    campaigns: { total, active, closed: total - active, archived: 0 },
    resumes: { total: 0, pending: 0, extracting: 0, processing: 0, done: 0, failed: 0, quota_exceeded: 0 },
    applications: {
      total: 0,
      by_category: { strong_match: 0, moderate_match: 0, weak_match: 0, rejected: 0 },
      by_stage: { unreviewed, screened: 0, phone_call: 0, technical: 0, offer: 0, hired: 0, rejected_manual: 0 },
    },
    people: 0,
  }
}

/** A fake `/api/v2` for Home: `GET /home` and `GET /stats`. */
const ACME = { id: "00000000-0000-4000-8000-00000000c002", name: "Acme Corp" }
const CLIENTS = {
  items: [
    { ...ACME, status: "active", created_at: "2026-11-01T09:00:00Z", updated_at: "2026-11-01T09:00:00Z" },
    {
      id: "00000000-0000-4000-8000-00000000c001",
      name: "General",
      status: "active",
      created_at: "2026-11-01T09:00:00Z",
      updated_at: "2026-11-01T09:00:00Z",
    },
  ],
  total: 2,
  page: 1,
  page_size: 100,
}

function installHomeApi(routes: { home: () => Response | Promise<Response>; stats?: () => Response }) {
  const calls: ApiCall[] = []
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const call = await toApiCall(request)
      calls.push(call)
      if (call.method === "GET" && call.path === "/clients") return json(CLIENTS)
      if (call.method === "GET" && call.path === "/home") return routes.home()
      if (call.method === "GET" && call.path === "/stats") return (routes.stats ?? (() => json(stats())))()
      return problem(404, "Not Found")
    }),
  )
  return calls
}

function renderHome({ me = meAs("owner"), searchParams }: { me?: Schema<"Me">; searchParams?: string } = {}) {
  const queryClient = makeQueryClient()
  queryClient.setDefaultOptions({ queries: { ...queryClient.getDefaultOptions().queries, retry: false } })
  // The auth gate loaded the signed-in user before Home rendered.
  queryClient.setQueryData(queryKeys.me.all, me)
  return renderWithProviders(<Home />, { queryClient, searchParams, me: null })
}

function section(name: string) {
  return screen.getByRole("region", { name })
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe("Home", () => {
  it("shows a skeleton, then the queue, the open campaigns and the processing line", async () => {
    const response = deferred<Response>()
    installHomeApi({ home: () => response.promise })
    renderHome()

    expect(screen.getByLabelText("Loading home")).toBeTruthy()
    response.resolve(json(HOME))

    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
    expect(section("Open campaigns")).toBeTruthy()
    expect(section("Processing")).toBeTruthy()
    expect(screen.getAllByRole("link", { name: "New campaign" })[0].getAttribute("href")).toBe("/campaigns/new")
  })

  it("shows its title and the day's numbers as one row, then the date", async () => {
    installHomeApi({ home: () => json(HOME) })
    renderHome()

    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeTruthy()
    // 5 + 0 new resumes over the two campaigns Home lists (both of the 2 open ones); the date comes last.
    const today = await screen.findByRole("list", { name: "Today" })
    const items = () => within(today).getAllByRole("listitem").map((item) => item.textContent)
    await waitFor(() => expect(items()).toHaveLength(4))
    expect(items().slice(0, 3)).toEqual(["7 waiting for a first look", "2 open campaigns", "5 new resumes today"])
    expect(items()[3]).toMatch(/^[A-Z][a-z]+day \d{1,2} [A-Z][a-z]+$/)
  })

  it("lists open campaigns as rows with the counts the API gives, linking to each workspace", async () => {
    installHomeApi({ home: () => json(HOME) })
    renderHome()
    const campaigns = await screen.findByRole("region", { name: "Open campaigns" })

    const rows = within(campaigns).getAllByRole("listitem")
    expect(rows).toHaveLength(2)
    const backend = within(rows[0])
    expect(backend.getByRole("link", { name: "Backend hire, Q1" }).getAttribute("href")).toBe(`/campaigns/${BACKEND}`)
    // The client, then the role (the title does not say it).
    expect(backend.getByText("General · Backend Engineer")).toBeTruthy()
    expect(backend.getByText("9 applicants · 4 strong · 5 new today · 2 processing · 1 failed")).toBeTruthy()
    expect(within(rows[1]).getByText("3 applicants")).toBeTruthy()
    expect(within(campaigns).getByRole("link", { name: "All campaigns" }).getAttribute("href")).toBe("/campaigns")
  })

  it("says how many resumes are processing, linking each to its campaign's Uploads tab", async () => {
    installHomeApi({ home: () => json(HOME) })
    renderHome()
    const processing = await screen.findByRole("region", { name: "Processing" })

    expect(within(processing).getByText("12 resumes are being read and scored.")).toBeTruthy()
    const items = within(processing).getAllByRole("listitem")
    expect(items).toHaveLength(2)
    expect(within(items[0]).getByText("cv-ada.pdf")).toBeTruthy()
    expect(within(items[0]).getByText("· Scoring")).toBeTruthy()
    expect(within(items[0]).getByRole("link", { name: "Backend hire, Q1: uploads" }).getAttribute("href")).toBe(
      `/campaigns/${BACKEND}?tab=uploads`,
    )
    expect(within(items[1]).getByText("· Queued")).toBeTruthy()
    expect(within(items[1]).getByRole("link", { name: "Data team: uploads" }).getAttribute("href")).toBe(
      `/campaigns/${DATA}?tab=uploads`,
    )
    expect(within(processing).getByText("Showing the 2 newest.")).toBeTruthy()
  })

  it("queues the strong matches nobody has looked at yet, best first, linking to each in their campaign", async () => {
    installHomeApi({ home: () => json(HOME) })
    renderHome()
    const queue = await screen.findByRole("region", { name: "Ready for review" })

    const rows = within(queue).getAllByRole("listitem")
    // Grace Hopper is already at Phone screen: not in the queue.
    expect(rows).toHaveLength(2)
    expect(within(queue).queryByText("Grace Hopper")).toBeNull()
    const unnamed = within(rows[0])
    expect(unnamed.getByRole("link", { name: "Unnamed candidate" }).getAttribute("href")).toBe(`/campaigns/${DATA}?open=app-2`)
    expect(unnamed.getByText("93")).toBeTruthy()
    const ada = within(rows[1])
    expect(ada.getByRole("link", { name: "Ada Lovelace" }).getAttribute("href")).toBe(`/campaigns/${DATA}?open=app-1`)
    expect(ada.getAllByText(/Data team/).length).toBeGreaterThan(0)
    expect(ada.getByText("91")).toBeTruthy()
  })

  it("says so quietly when there is nothing to review or process", async () => {
    installHomeApi({
      home: () => json({ ...HOME, processing: { total: 0, items: [] }, recent_strong_matches: [] }),
    })
    renderHome()

    expect(await screen.findByText("All uploads are processed.")).toBeTruthy()
    expect(screen.getByText(/No strong matches yet/)).toBeTruthy()
    expect(within(section("Open campaigns")).getAllByRole("listitem")).toHaveLength(2)
  })

  it("tells when every recent strong match has been looked at", async () => {
    installHomeApi({
      home: () => json({ ...HOME, recent_strong_matches: [makeMatch("app-9", { pipeline_stage: "screened" })] }),
    })
    renderHome()

    expect(await screen.findByText(/You have looked at every recent strong match/)).toBeTruthy()
  })

  it("invites creating the first campaign on a first run", async () => {
    const calls = installHomeApi({
      home: () => json(EMPTY_HOME),
      stats: () => json(stats({ total: 0, active: 0, unreviewed: 0 })),
    })
    renderHome()

    expect(await screen.findByText("Create your first campaign")).toBeTruthy()
    const links = screen.getAllByRole("link", { name: "New campaign" })
    expect(links).toHaveLength(2)
    expect(links.every((link) => link.getAttribute("href") === "/campaigns/new")).toBe(true)
    expect(screen.queryByRole("region", { name: "Open campaigns" })).toBeNull()
    expect(calls.map((call) => call.path).sort()).toEqual(["/clients", "/home", "/stats"])
  })

  it("points to the campaign list when every campaign is closed", async () => {
    installHomeApi({ home: () => json(EMPTY_HOME), stats: () => json(stats({ total: 3, active: 0, unreviewed: 0 })) })
    renderHome()

    const campaigns = await screen.findByRole("region", { name: "Open campaigns" })
    expect(within(campaigns).getByText(/No open campaigns/)).toBeTruthy()
    expect(screen.getByText("No campaigns are open")).toBeTruthy()
    expect(screen.queryByText("Create your first campaign")).toBeNull()
  })

  it("still shows the day without its sentence when the counts fail to load", async () => {
    installHomeApi({ home: () => json(HOME), stats: () => problem(503, "Service Unavailable") })
    renderHome()

    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
    expect(screen.queryByText(/waiting for a first look/)).toBeNull()
  })

  it("shows the problem on error, and retries", async () => {
    let calls = 0
    installHomeApi({
      home: () => {
        calls += 1
        return calls === 1 ? problem(503, "Service Unavailable", "The database is starting.") : json(HOME)
      },
    })
    renderHome()

    expect(await screen.findByText("The database is starting.")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Try again" }))
    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
  })
})

describe("the greeting", () => {
  it("greets the signed-in user by first name, by the reader's clock", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date(2026, 10, 27, 14, 30))
    installHomeApi({ home: () => json(HOME) })
    renderHome({ me: meFixture() })

    expect(await screen.findByText("Good afternoon, Priya")).toBeTruthy()
    vi.useRealTimers()
  })

  it("is left out without a name to greet", async () => {
    installHomeApi({ home: () => json(HOME) })
    renderHome({ me: meAs("owner", { user: { ...meFixture().user, display_name: " " } }) })

    await screen.findByRole("heading", { level: 1, name: "Home" })
    expect(screen.queryByText(/^Good (morning|afternoon|evening)/)).toBeNull()
  })

  it("follows the time of day", () => {
    expect(timeOfDayGreeting(new Date(2026, 10, 27, 5, 0))).toBe("Good morning")
    expect(timeOfDayGreeting(new Date(2026, 10, 27, 11, 59))).toBe("Good morning")
    expect(timeOfDayGreeting(new Date(2026, 10, 27, 12, 0))).toBe("Good afternoon")
    expect(timeOfDayGreeting(new Date(2026, 10, 27, 18, 0))).toBe("Good evening")
    expect(timeOfDayGreeting(new Date(2026, 10, 27, 2, 0))).toBe("Good evening")
  })
})

describe("homeFacts", () => {
  const home = (newToday: number[]): HomeData => ({
    ...EMPTY_HOME,
    active_campaigns: newToday.map((n, index) =>
      makeCampaign({ id: `c${index}`, counts: { ...makeCampaign().counts, new_resumes_24h: n } }),
    ),
  })
  const text = (facts: ReturnType<typeof homeFacts>) =>
    facts ? facts.map((fact) => (fact.count === null ? fact.label : `${fact.count.toLocaleString("en-GB")} ${fact.label}`)) : null

  it("leads with the candidates waiting for a first look", () => {
    expect(text(homeFacts(home([0, 0]), stats({ active: 2, unreviewed: 1 })))).toEqual([
      "1 waiting for a first look",
      "2 open campaigns",
    ])
    expect(text(homeFacts(home([2, 1]), stats({ active: 1, unreviewed: 1200 })))).toEqual([
      "1,200 waiting for a first look",
      "1 open campaign",
      "3 new resumes today",
    ])
  })

  it("leaves out the new resumes when Home does not list every open campaign", () => {
    expect(text(homeFacts(home([4]), stats({ total: 12, active: 11, unreviewed: 3 })))).toEqual([
      "3 waiting for a first look",
      "11 open campaigns",
    ])
  })

  it("covers a clear desk, no open campaigns and a first run", () => {
    expect(text(homeFacts(home([0]), stats({ active: 1, unreviewed: 0 })))).toEqual([
      "Everyone has had a first look",
      "1 open campaign",
    ])
    expect(text(homeFacts(EMPTY_HOME, stats({ total: 3, active: 0 })))).toEqual(["No campaigns are open"])
    expect(homeFacts(EMPTY_HOME, stats({ total: 0, active: 0 }))).toBeNull()
  })
})

describe("homeQuery", () => {
  it("refetches while resumes are processing, and stops when none are", () => {
    const interval = homeQuery().refetchInterval as (query: { state: { data?: HomeData } }) => number | false
    expect(interval({ state: { data: HOME } })).toBe(HOME_POLL_MS)
    expect(interval({ state: { data: EMPTY_HOME } })).toBe(false)
    expect(interval({ state: {} })).toBe(false)
  })
})

describe("Home: clients and roles (E2-10)", () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it("shows the client in the URL only: /home and /stats with its client_id, and a way back to all clients", async () => {
    const calls = installHomeApi({ home: () => json(HOME) })
    renderHome({ searchParams: `?client=${ACME.id}` })

    expect(await screen.findByText(/^Only Acme Corp\./)).toBeTruthy()
    const requested = (path: string) => calls.filter((call) => call.path === path).map((call) => call.url.searchParams.getAll("client_id"))
    expect(requested("/home")).toEqual([[ACME.id]])
    expect(requested("/stats")).toEqual([[ACME.id]])
    // New campaigns start with Home's client.
    expect(screen.getAllByRole("link", { name: "New campaign" })[0].getAttribute("href")).toBe(`/campaigns/new?client=${ACME.id}`)

    fireEvent.click(screen.getByRole("button", { name: "Show all clients" }))
    await waitFor(() => expect(requested("/home")).toContainEqual([]))
    expect(screen.queryByText(/^Only Acme Corp\./)).toBeNull()
  })

  it("defaults to the client remembered for the agency when the URL has none", async () => {
    window.localStorage.setItem(`hireflow.client.${meAs("owner").active_agency!.id}`, ACME.id)
    const calls = installHomeApi({ home: () => json(HOME) })
    renderHome()

    expect(await screen.findByText(/^Only Acme Corp\./)).toBeTruthy()
    expect(calls.find((call) => call.path === "/home")?.url.searchParams.getAll("client_id")).toEqual([ACME.id])
  })

  it("says a chosen client has no campaigns yet, instead of a first run", async () => {
    installHomeApi({ home: () => json(EMPTY_HOME), stats: () => json(stats({ total: 0, active: 0, unreviewed: 0 })) })
    renderHome({ searchParams: `?client=${ACME.id}` })

    expect(await screen.findByText("No campaigns for Acme Corp yet")).toBeTruthy()
    expect(screen.queryByText("Create your first campaign")).toBeNull()
  })

  it("offers no New campaign to a viewer, and a first run says what will show up", async () => {
    installHomeApi({ home: () => json(EMPTY_HOME), stats: () => json(stats({ total: 0, active: 0, unreviewed: 0 })) })
    renderHome({ me: meAs("viewer") })

    expect(await screen.findByText("No campaigns yet")).toBeTruthy()
    expect(screen.queryByRole("link", { name: "New campaign" })).toBeNull()
  })
})
