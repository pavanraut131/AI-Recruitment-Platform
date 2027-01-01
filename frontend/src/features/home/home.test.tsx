import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { toast } from "sonner"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import type { Schema } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/query-keys"
import { makeQueryClient } from "@/lib/query/query-client"
import { meAs, meFixture } from "@/test/auth"
import {
  deferred,
  installDomPolyfills,
  json,
  problem,
  renderWithProviders,
  toApiCall,
  type ApiCall,
} from "@/test/helpers"
import { giveNotAFitReason } from "@/test/not-a-fit"

import { BACKEND, DATA, GENERAL, WEEK_DATES, makeCampaign, makeHome, makeItem, makeStats, type HomeData } from "./fixtures"
import { Home } from "./home"
import { HOME_POLL_MS, homeQuery } from "./queries"
import { homeFacts, timeOfDayGreeting } from "./summary"

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() } }))
const push = vi.fn()
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }))

const ACME = { id: "00000000-0000-4000-8000-00000000c002", name: "Acme Corp" }
const CLIENTS = {
  items: [ACME, GENERAL].map((client) => ({
    ...client,
    status: "active",
    created_at: "2026-11-01T09:00:00Z",
    updated_at: "2026-11-01T09:00:00Z",
  })),
  total: 2,
  page: 1,
  page_size: 100,
}

function person(id: string, name: string | null, currentRole: string | null = null) {
  return { id, name, email: null, current_role: currentRole, identity_hidden: false }
}

/** Eight rows: five strong, three possible, so "See all" and the divider show. */
const QUEUE = [
  makeItem("app-1", { score: 93, person: person("p1", "Amara Ashdown", "Backend lead at Finch Pay") }),
  makeItem("app-2", { score: 88, person: person("p2", "Nikhil Oyelaran"), summary: null }),
  makeItem("app-3", { score: 84, person: person("p3", "Greta Lindqvist") }),
  makeItem("app-4", { score: 81, person: person("p4", null) }),
  makeItem("app-5", { score: 78, person: person("p5", "Hamid Thistlewood") }),
  makeItem("app-6", { score: 67, category: "moderate_match", person: person("p6", "Darius Holloway") }),
  makeItem("app-7", { score: 60, category: "moderate_match", person: person("p7", "Katja Merriweather") }),
  makeItem("app-8", { score: 55, category: "moderate_match", person: person("p8", "Lorcan Ivers") }),
]

const BUSY = makeHome({
  ready_for_review: { total: 8, items: QUEUE },
  processing: { total: 0, items: [], last_processed_at: "2026-11-18T08:12:00Z" },
  attention: {
    failed_resumes: [{ campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" }, count: 2 }],
    stuck: [],
    offers_waiting: { count: 0, oldest: null },
    quiet_campaigns: [],
    pool_suggestions: [],
    flagged: [],
  },
  week: {
    days: WEEK_DATES.map((date, index) => ({ date, resumes: index, strong_matches: index % 2 })),
    previous: { resumes: 12, strong_matches: 5 },
  },
})

type Routes = {
  home: () => Response | Promise<Response>
  stats?: () => Response
  patch?: (call: ApiCall) => Response | Promise<Response>
}

function installHomeApi(routes: Routes) {
  const calls: ApiCall[] = []
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const call = await toApiCall(request)
      calls.push(call)
      if (call.method === "GET" && call.path === "/clients") return json(CLIENTS)
      if (call.method === "GET" && call.path === "/home") return routes.home()
      if (call.method === "GET" && call.path === "/stats") return (routes.stats ?? (() => json(makeStats())))()
      if (call.method === "GET" && call.path === "/auth/csrf") return json({ csrf_token: "token" })
      if (call.method === "PATCH" && call.path.startsWith("/applications/")) {
        if (routes.patch) return routes.patch(call)
        return json({ id: call.path.split("/")[2], ...(call.body as object) })
      }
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
  const view = renderWithProviders(<Home />, { queryClient, searchParams, me: null })
  return { ...view, queryClient }
}

function section(name: string) {
  return screen.getByRole("region", { name })
}

/** The queue's candidate rows (the "Possible matches" divider is aria-hidden). */
function queueRows() {
  return within(section("Ready for review")).getAllByRole("listitem")
}

function rowOf(name: string) {
  const row = queueRows().find((each) => within(each).queryByRole("link", { name }))
  if (!row) throw new Error(`No queue row for ${name}`)
  return row
}

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
  installDomPolyfills()
})

afterEach(() => {
  vi.useRealTimers()
})

describe("Home", () => {
  it("shows a skeleton, then the queue, the open campaigns and the processing line", async () => {
    const response = deferred<Response>()
    installHomeApi({ home: () => response.promise })
    renderHome()

    expect(screen.getByLabelText("Loading home")).toBeTruthy()
    response.resolve(json(BUSY))

    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
    expect(section("Open campaigns")).toBeTruthy()
    expect(screen.getByRole("group", { name: "Processing" }).textContent).toMatch(/All uploads processed, last one (at|on) /)
    expect(screen.getAllByRole("link", { name: "New campaign" })[0].getAttribute("href")).toBe("/campaigns/new")
  })

  it("shows its title and the day's numbers as one row, then the date", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()

    expect(await screen.findByRole("heading", { level: 1, name: "Home" })).toBeTruthy()
    const today = await screen.findByRole("list", { name: "Today" })
    const items = () => within(today).getAllByRole("listitem").map((item) => item.textContent)
    await waitFor(() => expect(items()).toHaveLength(4))
    // The Ready for review queue's total (8), not every application with no stage (the stats' 7).
    expect(items().slice(0, 3)).toEqual(["8 waiting for a first look", "2 open campaigns", "5 new resumes today"])
    expect(items()[3]).toMatch(/^[A-Z][a-z]+day \d{1,2} [A-Z][a-z]+$/)
  })

  it("still shows Home without its numbers when the counts fail to load", async () => {
    installHomeApi({ home: () => json(BUSY), stats: () => problem(503, "Service Unavailable") })
    renderHome()

    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
    expect(screen.queryByText(/waiting for a first look/)).toBeNull()
  })

  it("shows the problem on error, and retries", async () => {
    let calls = 0
    installHomeApi({
      home: () => {
        calls += 1
        return calls === 1 ? problem(503, "Service Unavailable", "The database is starting.") : json(BUSY)
      },
    })
    renderHome()

    expect(await screen.findByText("The database is starting.")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Try again" }))
    expect(await screen.findByRole("region", { name: "Ready for review" })).toBeTruthy()
  })
})

describe("Ready for review", () => {
  it("lists the first six with role, reason, campaign, client, score and when; strong, then possible", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    const rows = queueRows()
    expect(rows).toHaveLength(6)
    const amara = within(rows[0])
    expect(amara.getByRole("link", { name: "Amara Ashdown" }).getAttribute("href")).toBe(`/campaigns/${DATA}?open=app-1`)
    expect(amara.getByText("Backend lead at Finch Pay")).toBeTruthy()
    expect(amara.getByText("All 3 must-haves; 7 years of Python")).toBeTruthy()
    expect(amara.getByText(/^Data team/)).toBeTruthy()
    expect(amara.getByText(/^General · scored/)).toBeTruthy()
    expect(amara.getByText("93")).toBeTruthy()
    expect(amara.getByText("Strong match")).toBeTruthy()
    // An unnamed candidate keeps a name to click.
    expect(within(rows[3]).getByRole("link", { name: "Unnamed candidate" })).toBeTruthy()
    // The divider sits above the first possible match.
    expect(within(section("Ready for review")).getByText("Possible matches")).toBeTruthy()
    expect(within(rows[5]).getByText("Possible match")).toBeTruthy()
    expect(screen.getByText("Showing 6 of 8")).toBeTruthy()
  })

  it("shows all of them with See all, and fewer again", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    fireEvent.click(screen.getByRole("button", { name: "See all 8" }))
    expect(queueRows()).toHaveLength(8)
    expect(screen.getByText("Showing 8 of 8")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }))
    expect(queueRows()).toHaveLength(6)
  })

  it("says where the rest wait when the queue holds more than Home sends", async () => {
    installHomeApi({ home: () => json({ ...BUSY, ready_for_review: { total: 23, items: QUEUE } }) })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    fireEvent.click(screen.getByRole("button", { name: "See all 23" }))
    expect(screen.getByText("Showing 8 of 23. The rest wait in each campaign's Candidates tab")).toBeTruthy()
  })

  it("shortlists from the row: Screened, a toast with Undo, and the counts refetched", async () => {
    let home = BUSY
    const calls = installHomeApi({
      home: () => json(home),
      patch: (call) => {
        const stage = (call.body as { pipeline_stage: string | null }).pipeline_stage
        const items = stage === null ? QUEUE : QUEUE.filter((item) => item.id !== "app-1")
        home = { ...BUSY, ready_for_review: { total: items.length, items } }
        return json({ id: "app-1", pipeline_stage: stage })
      },
    })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })
    const homeRequests = () => calls.filter((call) => call.path === "/home").length
    const statsRequests = () => calls.filter((call) => call.path === "/stats").length
    const before = { home: homeRequests(), stats: statsRequests() }

    fireEvent.click(within(rowOf("Amara Ashdown")).getByRole("button", { name: "Shortlist" }))
    // Gone at once.
    expect(within(section("Ready for review")).queryByRole("link", { name: "Amara Ashdown" })).toBeNull()

    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    const patch = calls.find((call) => call.method === "PATCH")!
    expect(patch.path).toBe("/applications/app-1")
    expect(patch.body).toEqual({ pipeline_stage: "screened" })
    const [message, options] = vi.mocked(toast.success).mock.calls[0] as unknown as [
      string,
      { action: { label: string; onClick: () => void } },
    ]
    expect(message).toBe("Amara Ashdown is shortlisted (Screened)")
    expect(options.action.label).toBe("Undo")
    // Home and the workspace counts refetch without a reload.
    expect(homeRequests()).toBeGreaterThan(before.home)
    expect(statsRequests()).toBeGreaterThan(before.stats)
    await waitFor(() => expect(screen.getByText("Showing 6 of 7")).toBeTruthy())

    act(() => options.action.onClick())
    expect(await within(section("Ready for review")).findByRole("link", { name: "Amara Ashdown" })).toBeTruthy()
    await waitFor(() => expect(calls.filter((call) => call.method === "PATCH").at(-1)?.body).toEqual({ pipeline_stage: null }))
    await waitFor(() => expect(toast.success).toHaveBeenLastCalledWith("Amara Ashdown is back in Ready for review"))
    expect(screen.getByText("Showing 6 of 8")).toBeTruthy()
  })

  it("marks not a fit, and brings the row back when the request fails", async () => {
    installHomeApi({ home: () => json(BUSY), patch: () => problem(409, "Conflict", "The application was deleted.") })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    fireEvent.click(within(rowOf("Greta Lindqvist")).getByRole("button", { name: "Not a fit" }))
    await giveNotAFitReason()
    expect(within(section("Ready for review")).queryByRole("link", { name: "Greta Lindqvist" })).toBeNull()
    expect(await within(section("Ready for review")).findByRole("link", { name: "Greta Lindqvist" })).toBeTruthy()
    expect(toast.success).not.toHaveBeenCalled()
  })

  it("moves the active row with J and K, opens Move stage with S, and works its menu with the keyboard", async () => {
    const calls = installHomeApi({ home: () => json(BUSY) })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    fireEvent.keyDown(document.body, { key: "j" })
    const first = screen.getByRole("link", { name: "Amara Ashdown" })
    expect(document.activeElement).toBe(first)
    expect(rowOf("Amara Ashdown").hasAttribute("data-active")).toBe(true)
    fireEvent.keyDown(document.activeElement!, { key: "j" })
    expect(document.activeElement).toBe(screen.getByRole("link", { name: "Nikhil Oyelaran" }))
    fireEvent.keyDown(document.activeElement!, { key: "k" })
    expect(document.activeElement).toBe(first)

    fireEvent.keyDown(document.activeElement!, { key: "s" })
    const menu = await screen.findByRole("menu", { name: "Move stage" })
    const items = within(menu).getAllByRole("menuitem").map((item) => item.textContent)
    expect(items).toEqual(["ScreenedShortlist", "Phone screen", "Technical", "Offer", "Hired", "Not a fit"])
    await waitFor(() => expect(document.activeElement?.textContent).toBe("ScreenedShortlist"))

    fireEvent.keyDown(document.activeElement!, { key: "Escape" })
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull())

    fireEvent.keyDown(document.body, { key: "s" })
    const reopened = await screen.findByRole("menu")
    fireEvent.click(within(reopened).getByRole("menuitem", { name: "Phone screen" }))
    await waitFor(() => expect(calls.find((call) => call.method === "PATCH")?.body).toEqual({ pipeline_stage: "phone_call" }))
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Amara Ashdown moved to Phone screen", expect.anything()))
    // Focus moved on to the next row.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("link", { name: "Nikhil Oyelaran" })))
  })

  it("opens the active row's review with Enter when nothing has focus", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    fireEvent.keyDown(document.body, { key: "j" })
    ;(document.activeElement as HTMLElement).blur()
    fireEvent.keyDown(document.body, { key: "Enter" })
    expect(push).toHaveBeenCalledWith(`/campaigns/${DATA}?open=app-1`)
  })

  it("gives a viewer the queue without its actions", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome({ me: meAs("viewer") })
    await screen.findByRole("region", { name: "Ready for review" })

    expect(within(section("Ready for review")).queryByRole("button", { name: "Shortlist" })).toBeNull()
    expect(within(section("Ready for review")).queryByRole("button", { name: /Move stage/ })).toBeNull()
    fireEvent.keyDown(document.body, { key: "j" })
    fireEvent.keyDown(document.activeElement!, { key: "s" })
    expect(screen.queryByRole("menu")).toBeNull()
  })

  it("holds a new match behind an 'N new' pill, announced, then slots it in tinted and focused", async () => {
    let home: HomeData = { ...BUSY, ready_for_review: { total: 2, items: QUEUE.slice(0, 2) } }
    installHomeApi({ home: () => json(home) })
    const { queryClient } = renderHome()
    await screen.findByRole("region", { name: "Ready for review" })
    expect(queueRows()).toHaveLength(2)

    const arrival = makeItem("app-new", {
      score: 99,
      created_at: new Date(Date.now() + 60_000).toISOString(),
      person: person("pn", "Soren Kettering"),
    })
    home = { ...home, ready_for_review: { total: 3, items: [arrival, ...QUEUE.slice(0, 2)] } }
    await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.home.all }))

    const pill = await screen.findByRole("button", { name: "1 new match, show" })
    // Not under the pointer yet; the count is.
    expect(queueRows()).toHaveLength(2)
    expect(screen.getByText("Showing 2 of 3")).toBeTruthy()
    expect(screen.getByText(/^New strong match: Soren Kettering, Data team\./)).toBeTruthy()

    fireEvent.click(pill)
    const row = rowOf("Soren Kettering")
    expect(queueRows()[0]).toBe(row)
    expect(row.hasAttribute("data-fresh")).toBe(true)
    expect(within(row).getByText("New")).toBeTruthy()
    await waitFor(() => expect(document.activeElement).toBe(within(row).getByRole("link", { name: "Soren Kettering" })))
    expect(screen.queryByRole("button", { name: /new match/ })).toBeNull()
  })

  it("slots in quietly a row that was already waiting below the first ten", async () => {
    let home: HomeData = { ...BUSY, ready_for_review: { total: 3, items: QUEUE.slice(0, 2) } }
    installHomeApi({ home: () => json(home) })
    const { queryClient } = renderHome()
    await screen.findByRole("region", { name: "Ready for review" })

    home = { ...home, ready_for_review: { total: 3, items: QUEUE.slice(0, 3) } }
    await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.home.all }))
    await waitFor(() => expect(queueRows()).toHaveLength(3))
    expect(screen.queryByRole("button", { name: /new match/ })).toBeNull()
  })
})

describe("When the queue is empty", () => {
  const ATTENTION: HomeData["attention"] = {
    failed_resumes: [{ campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" }, count: 2 }],
    stuck: [
      { stage: "phone_call", count: 3, campaigns: [{ campaign: { id: DATA, title: "Data team", status: "active" }, count: 3 }] },
    ],
    offers_waiting: {
      count: 1,
      oldest: {
        id: "app-offer",
        campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" },
        person: person("p", "Odette Larkin"),
        pipeline_stage: "offer",
        stage_changed_at: "2026-11-10T09:00:00Z",
      },
    },
    quiet_campaigns: [{ id: DATA, title: "Data team", status: "active" }],
    pool_suggestions: [],
    flagged: [],
  }

  it("lists the next-best actions in their place, ranked, the first one tinted", async () => {
    installHomeApi({ home: () => json(makeHome({ attention: ATTENTION })) })
    renderHome()
    const queue = await screen.findByRole("region", { name: "Ready for review" })

    expect(within(queue).getByText("Nobody is waiting")).toBeTruthy()
    expect(within(queue).getByText("Every strong and possible match has had a first look. Here is what is next.")).toBeTruthy()
    const actions = within(queue).getAllByRole("listitem")
    expect(actions.map((row) => row.getAttribute("data-kind"))).toEqual(["offer", "stuck", "failed", "quiet", "unlikely"])
    expect(within(actions[0]).getByRole("link", { name: "Open application" }).className).toContain("bg-primary-soft")
    expect(within(actions[1]).getByRole("link", { name: "Review them" }).getAttribute("href")).toBe(`/campaigns/${DATA}?stage=phone_call`)
    expect(within(actions[3]).getByRole("button", { name: "Upload resumes to Data team" })).toBeTruthy()
    // 5 + 2 with no stage across the two open campaigns, none in the queue.
    expect(within(actions[4]).getByText("7 unlikely matches haven't had a first look")).toBeTruthy()
    // Needs attention is not repeated below.
    expect(screen.queryByRole("region", { name: "Needs attention" })).toBeNull()
  })

  it("shows Needs attention beside a busy queue instead", async () => {
    installHomeApi({ home: () => json({ ...BUSY, attention: ATTENTION }) })
    renderHome()
    const attention = await screen.findByRole("region", { name: "Needs attention" })

    expect(within(attention).getByText("4 things to unblock")).toBeTruthy()
    expect(within(attention).getAllByRole("listitem").map((row) => row.getAttribute("data-kind"))).toEqual([
      "failed",
      "offer",
      "stuck",
      "quiet",
    ])
    expect(within(attention).getByRole("link", { name: "Open uploads" }).getAttribute("href")).toBe(`/campaigns/${BACKEND}?tab=uploads`)
  })

  it("offers a new campaign when none is open", async () => {
    installHomeApi({
      home: () => json(makeHome({ active_campaigns: [] })),
      stats: () => json(makeStats({ total: 3, active: 0, unreviewed: 0 })),
    })
    renderHome()

    const queue = await screen.findByRole("region", { name: "Ready for review" })
    expect(within(queue).getByText("No campaign is open")).toBeTruthy()
    expect(within(section("Open campaigns")).getByText(/No open campaigns/)).toBeTruthy()
  })
})

describe("The talent pool's suggestions (E8-07)", () => {
  const WAITING: HomeData = {
    ...BUSY,
    attention: {
      ...BUSY.attention,
      pool_suggestions: [
        { campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" }, run_id: "run-1", pending: 4 },
      ],
    },
  }
  const REDISCOVERY: Schema<"Me">["features"] = ["semantic_search", "talent_rediscovery"]

  it("lists a campaign's waiting suggestions in Needs attention, linking to its Talent pool tab", async () => {
    installHomeApi({ home: () => json(WAITING) })
    renderHome({ me: meAs("recruiter", { features: REDISCOVERY }) })
    const attention = await screen.findByRole("region", { name: "Needs attention" })

    const row = within(attention).getByText("4 suggestions from your talent pool waiting").closest("li")!
    expect(row.getAttribute("data-kind")).toBe("pool")
    expect(row.textContent).toContain("Backend hire, Q1 · General")
    expect(within(row).getByRole("link", { name: "Review suggestions" }).getAttribute("href")).toBe(
      `/campaigns/${BACKEND}?tab=talent`,
    )
  })

  it.each([
    ["a viewer", meAs("viewer", { features: REDISCOVERY })],
    ["an agency with the flag off", meAs("recruiter", { features: ["semantic_search"] })],
  ])("hides them from %s", async (_who, me) => {
    installHomeApi({ home: () => json(WAITING) })
    renderHome({ me })
    const attention = await screen.findByRole("region", { name: "Needs attention" })

    expect(within(attention).getAllByRole("listitem").map((row) => row.getAttribute("data-kind"))).toEqual(["failed"])
    expect(screen.queryByText(/from your talent pool waiting/)).toBeNull()
  })
})

describe("Pipeline", () => {
  it("counts each stage across the open campaigns and breaks one down into links to the Candidates tab", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    const pipeline = await screen.findByRole("region", { name: "Pipeline" })

    expect(within(pipeline).getByText("Across 2 open campaigns")).toBeTruthy()
    const stage = (name: RegExp) => within(pipeline).getByRole("button", { name })
    expect(stage(/^7\s*New/).getAttribute("aria-expanded")).toBe("false")
    fireEvent.click(stage(/^1\s*Phone screen/))
    const detail = within(pipeline).getByRole("region", { name: "Phone screen by campaign" })
    expect(within(detail).getByRole("link", { name: /Backend hire, Q1/ }).getAttribute("href")).toBe(
      `/campaigns/${BACKEND}?stage=phone_call`,
    )
    expect(stage(/^1\s*Phone screen/).getAttribute("aria-expanded")).toBe("true")

    fireEvent.click(within(pipeline).getByRole("button", { name: "1 not a fit" }))
    const notAFit = within(pipeline).getByRole("region", { name: "Not a fit by campaign" })
    expect(within(notAFit).getByRole("link", { name: /Data team/ }).getAttribute("href")).toBe(
      `/campaigns/${DATA}?stage=rejected_manual`,
    )
  })
})

describe("Open campaigns", () => {
  class FakeXHR {
    static sent: FormData[] = []
    upload = { addEventListener: () => {} }
    withCredentials = false
    responseType = ""
    open() {}
    setRequestHeader() {}
    addEventListener() {}
    send(body: FormData) {
      FakeXHR.sent.push(body)
    }
  }

  beforeEach(() => {
    FakeXHR.sent = []
    vi.stubGlobal("XMLHttpRequest", FakeXHR)
  })

  it("draws each campaign's pipeline with its legend in words, and says what is new or failed", async () => {
    const failing = makeCampaign({ counts: { ...makeCampaign().counts, failed: 2, in_progress: 3 } })
    installHomeApi({ home: () => json(makeHome({ active_campaigns: [failing, makeHome().active_campaigns[1]] })) })
    renderHome()
    const campaigns = await screen.findByRole("region", { name: "Open campaigns" })

    const card = within(campaigns).getAllByRole("listitem")[0]
    expect(within(card).getByRole("link", { name: "Backend hire, Q1" }).getAttribute("href")).toBe(`/campaigns/${BACKEND}`)
    expect(within(card).getByText("9 applicants")).toBeTruthy()
    expect(card.textContent).toContain("General · 5 new today · 2 couldn't be read")
    expect(within(card).getByText("5 new")).toBeTruthy()
    expect(within(card).getByText("3 in progress")).toBeTruthy()
    expect(within(card).getByText("1 offer")).toBeTruthy()
    expect(within(card).getByText("Reading and scoring 3 resumes")).toBeTruthy()
    // The bar uses the chart greens and grey, never amber.
    expect([...card.querySelectorAll("[data-segment]")].map((segment) => segment.className)).toEqual([
      expect.stringContaining("bg-chart-4"),
      expect.stringContaining("bg-chart-2"),
      expect.stringContaining("bg-chart-1"),
    ])
  })

  it("uploads chosen PDFs to the campaign through the Uploads tab's mutation, turning other files away", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    const campaigns = await screen.findByRole("region", { name: "Open campaigns" })

    expect(within(campaigns).getByRole("button", { name: "Upload resumes to Backend hire, Q1" })).toBeTruthy()
    const input = within(campaigns).getByLabelText("PDF resumes for Backend hire, Q1")
    const pdf = new File(["%PDF-1.4"], "asha.pdf", { type: "application/pdf" })
    const doc = new File(["hello"], "notes.docx", { type: "" })
    fireEvent.change(input, { target: { files: [pdf, doc] } })

    await waitFor(() => expect(FakeXHR.sent).toHaveLength(1))
    expect((FakeXHR.sent[0].getAll("files") as File[]).map((file) => file.name)).toEqual(["asha.pdf"])
    expect(toast.success).toHaveBeenCalledWith("Uploading 1 resume to Backend hire, Q1", expect.anything())
    expect(toast.error).toHaveBeenCalledWith("1 file not uploaded", {
      description: "notes.docx: Only PDF files are accepted",
    })
  })

  it("shows the resumes still processing", async () => {
    installHomeApi({ home: () => json({ ...BUSY, processing: { total: 3, items: [], last_processed_at: null } }) })
    renderHome()

    const processing = await screen.findByRole("group", { name: "Processing" })
    expect(within(processing).getByText("3 resumes are being read and scored.")).toBeTruthy()
    expect(within(processing).getByText("Drag resumes onto a campaign to upload them.")).toBeTruthy()
  })

  it("refetches the counts when a poll shows resumes finished", async () => {
    const campaign = BUSY.active_campaigns[0]
    let finished = false
    const calls = installHomeApi({
      home: () =>
        json(
          finished
            ? BUSY
            : {
                ...BUSY,
                processing: { total: 1, items: [], last_processed_at: null },
                active_campaigns: [
                  { ...campaign, counts: { ...campaign.counts, applications: campaign.counts.applications - 1 } },
                  ...BUSY.active_campaigns.slice(1),
                ],
              },
        ),
    })
    const { queryClient } = renderHome()
    await screen.findByText("1 resume is being read and scored.")
    const statsRequests = () => calls.filter((call) => call.path === "/stats").length
    await waitFor(() => expect(statsRequests()).toBe(1))

    finished = true
    await act(() => queryClient.invalidateQueries({ queryKey: queryKeys.home.all }))
    await waitFor(() => expect(statsRequests()).toBe(2))
  })
})

describe("This week", () => {
  it("shows two numbers with sparklines and the change on last week", async () => {
    installHomeApi({ home: () => json(BUSY) })
    renderHome()
    const week = await screen.findByRole("region", { name: "This week" })

    expect(within(week).getByText("Thu 12 – Wed 18 Nov")).toBeTruthy()
    // 0+1+…+6 resumes (21, 9 more than 12), 3 strong matches (2 fewer than 5).
    expect(within(week).getByText("21")).toBeTruthy()
    expect(within(week).getByText("+9 on last week")).toBeTruthy()
    expect(within(week).getByText("−2 on last week")).toBeTruthy()
    expect(within(week).getByRole("img", { name: /^Resumes received per day: Thu 0, Fri 1, .* Wed 6$/ })).toBeTruthy()
  })
})

describe("Getting started", () => {
  const FRESH = makeHome({
    active_campaigns: [],
    onboarding: { client: true, campaign: false, resume: false, teammate: true },
  })
  const EMPTY_STATS = () => json(makeStats({ total: 0, active: 0, unreviewed: 0, applications: 0 }))

  it("is a new agency's focal point: the next step is the one primary button", async () => {
    installHomeApi({ home: () => json(FRESH), stats: EMPTY_STATS })
    renderHome()

    const steps = await screen.findByRole("region", { name: /^Get .* ready$/ })
    expect(within(steps).getByText("2 of 4 done")).toBeTruthy()
    const create = within(steps).getByRole("link", { name: "Create campaign" })
    expect(create.getAttribute("href")).toBe("/campaigns/new")
    expect(create.getAttribute("data-variant")).toBe("default")
    expect((within(steps).getByRole("button", { name: "Upload resumes" }) as HTMLButtonElement).disabled).toBe(true)
    expect(within(steps).getByText("After you create a campaign.")).toBeTruthy()
    expect(screen.getByText("Four steps to your first ranked shortlist")).toBeTruthy()
    // The header's New campaign steps back.
    expect(screen.queryAllByRole("link", { name: "New campaign" })).toHaveLength(0)
    expect(within(section("Ready for review")).getByText(/show up here, best first, as resumes are scored/)).toBeTruthy()
    expect(within(section("Open campaigns")).getByText(/No campaigns yet/)).toBeTruthy()
    expect(screen.queryByRole("region", { name: "This week" })).toBeNull()
  })

  it("shrinks to a side block with what is left, which can be hidden", async () => {
    installHomeApi({ home: () => json({ ...BUSY, onboarding: { client: true, campaign: true, resume: true, teammate: false } }) })
    renderHome()

    const side = await screen.findByRole("region", { name: "Getting started" })
    expect(within(side).getByText("3 of 4 done")).toBeTruthy()
    expect(within(side).getAllByRole("listitem")).toHaveLength(1)
    expect(within(side).getByRole("link", { name: "Invite a teammate" }).getAttribute("href")).toBe("/settings/team")
    fireEvent.click(within(side).getByRole("button", { name: "Hide getting started" }))
    expect(screen.queryByRole("region", { name: "Getting started" })).toBeNull()
  })

  it("gives a viewer of an empty agency the plain sentence instead", async () => {
    installHomeApi({ home: () => json(FRESH), stats: EMPTY_STATS })
    renderHome({ me: meAs("viewer") })

    expect(await screen.findByText("No campaigns yet")).toBeTruthy()
    expect(screen.queryByRole("link", { name: "New campaign" })).toBeNull()
    expect(screen.queryByRole("region", { name: /^Get .* ready$/ })).toBeNull()
  })
})

describe("the greeting", () => {
  it("greets the signed-in user by first name, by the reader's clock", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    vi.setSystemTime(new Date(2026, 10, 27, 14, 30))
    installHomeApi({ home: () => json(BUSY) })
    renderHome({ me: meFixture() })

    expect(await screen.findByText("Good afternoon, Priya")).toBeTruthy()
  })

  it("is left out without a name to greet", async () => {
    installHomeApi({ home: () => json(BUSY) })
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
  const home = (newToday: number[], waiting = 0): HomeData =>
    makeHome({
      active_campaigns: newToday.map((n, index) =>
        makeCampaign({ id: `c${index}`, counts: { ...makeCampaign().counts, new_resumes_24h: n } }),
      ),
      ready_for_review: { total: waiting, items: [] },
    })
  const text = (facts: ReturnType<typeof homeFacts>) =>
    facts ? facts.map((fact) => (fact.count === null ? fact.label : `${fact.count.toLocaleString("en-GB")} ${fact.label}`)) : null

  it("leads with the candidates waiting for a first look", () => {
    expect(text(homeFacts(home([0, 0], 1), makeStats({ active: 2 })))).toEqual([
      "1 waiting for a first look",
      "2 open campaigns",
    ])
    expect(text(homeFacts(home([2, 1], 1200), makeStats({ active: 1 })))).toEqual([
      "1,200 waiting for a first look",
      "1 open campaign",
      "3 new resumes today",
    ])
  })

  it("counts the review queue, not unreviewed applications in closed campaigns or unlikely matches (B7)", () => {
    // The client recruiter's Home in the walkthrough: 2 unreviewed in a closed campaign, none ready.
    expect(text(homeFacts(home([0], 0), makeStats({ total: 2, active: 1, unreviewed: 3 })))).toEqual([
      "Everyone has had a first look",
      "1 open campaign",
    ])
  })

  it("leaves out the new resumes when Home does not list every open campaign", () => {
    expect(text(homeFacts(home([4], 3), makeStats({ total: 12, active: 11 })))).toEqual([
      "3 waiting for a first look",
      "11 open campaigns",
    ])
  })

  it("covers a clear desk, no open campaigns and a first run", () => {
    expect(text(homeFacts(home([0]), makeStats({ active: 1 })))).toEqual([
      "Everyone has had a first look",
      "1 open campaign",
    ])
    expect(text(homeFacts(home([]), makeStats({ total: 3, active: 0 })))).toEqual(["No campaigns are open"])
    expect(homeFacts(home([]), makeStats({ total: 0, active: 0 }))).toBeNull()
  })
})

describe("homeQuery", () => {
  it("refetches while resumes are processing, and stops when none are", () => {
    const interval = homeQuery().refetchInterval as (query: { state: { data?: HomeData } }) => number | false
    const processing = makeHome({ processing: { total: 2, items: [], last_processed_at: null } })
    expect(interval({ state: { data: processing } })).toBe(HOME_POLL_MS)
    expect(interval({ state: { data: makeHome() } })).toBe(false)
    expect(interval({ state: {} })).toBe(false)
  })
})

describe("Home: clients and roles (E2-10)", () => {
  it("shows the client in the URL only: /home and /stats with its client_id, and a way back to all clients", async () => {
    const calls = installHomeApi({ home: () => json(BUSY) })
    renderHome({ searchParams: `?client=${ACME.id}` })

    expect(await screen.findByText(/^Only Acme Corp\./)).toBeTruthy()
    const requested = (path: string) =>
      calls.filter((call) => call.path === path).map((call) => call.url.searchParams.getAll("client_id"))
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
    const calls = installHomeApi({ home: () => json(BUSY) })
    renderHome()

    expect(await screen.findByText(/^Only Acme Corp\./)).toBeTruthy()
    expect(calls.find((call) => call.path === "/home")?.url.searchParams.getAll("client_id")).toEqual([ACME.id])
  })

  it("says a chosen client has no campaigns yet, instead of Getting started", async () => {
    installHomeApi({
      home: () => json(makeHome({ active_campaigns: [], onboarding: { client: true, campaign: false, resume: false, teammate: true } })),
      stats: () => json(makeStats({ total: 0, active: 0, unreviewed: 0 })),
    })
    renderHome({ searchParams: `?client=${ACME.id}` })

    expect(await screen.findByText("No campaigns for Acme Corp yet")).toBeTruthy()
    expect(screen.queryByRole("region", { name: /^Get .* ready$/ })).toBeNull()
  })
})
