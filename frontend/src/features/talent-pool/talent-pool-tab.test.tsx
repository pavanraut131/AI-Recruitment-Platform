import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import { toast } from "sonner"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { queryKeys } from "@/lib/api/query-keys"
import { makeQueryClient } from "@/lib/query/query-client"
import { json, mockRoutes, problem, writesOf, type RouteCall } from "@/test/api"
import { meAs } from "@/test/auth"
import { installDomPolyfills, renderWithProviders } from "@/test/helpers"

import {
  BO,
  CAMPAIGN_ID,
  COLLEAGUE_ID,
  RUN_ID,
  TEMPLATE,
  decisionFixture,
  detailFixture,
  runFixture,
  suggestionFixture,
} from "./fixtures"
import type { AgentRun, AgentRunDetail } from "./model"
import { TalentPoolTab } from "./talent-pool-tab"

/*
 * The Talent pool tab in each state of EPIC-06-08 §4.2 (E8-06), against a
 * fake /api/v2: the newest run comes from `GET /campaigns/{id}/agent-runs`,
 * its detail from `GET /agent-runs/{id}`.
 */

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

beforeEach(() => installDomPolyfills())
afterEach(() => vi.clearAllMocks())

const OWNER = meAs("owner")

type Setup = {
  runs?: AgentRun[]
  detail?: AgentRunDetail
  me?: ReturnType<typeof meAs>
  routes?: Parameters<typeof mockRoutes>[0]
}

function renderTab({ runs = [], detail, me = OWNER, routes = {} }: Setup = {}) {
  let current = detail
  const calls: RouteCall[] = mockRoutes({
    "GET /campaigns/{id}/agent-runs": () => json(runs),
    "GET /agent-runs/{id}": () => (current ? json(current) : problem(404)),
    // Decisions are kept, as the API does: a refetch shows the cards as decided.
    "POST /agent-runs/{id}/decisions": ({ body }) => {
      const { decisions } = body as { decisions: { suggestion_id: string; decision: "approve" | "skip" }[] }
      if (current) {
        current = {
          ...current,
          suggestions: current.suggestions.map((suggestion) => {
            const decided = decisions.find((decision) => decision.suggestion_id === suggestion.id)
            if (!decided) return suggestion
            return { ...suggestion, status: decided.decision === "approve" ? "approved" : "skipped" }
          }),
        }
      }
      return json(runFixture(), 202)
    },
    "GET /team/members": () =>
      json({
        items: [
          {
            id: "m-9",
            user: {
              id: COLLEAGUE_ID,
              email: "dana@northbank.example",
              display_name: "Dana Reyes",
            },
            role: "recruiter",
            status: "active",
            all_clients: true,
            clients: [],
            joined_at: "2026-11-01T09:00:00Z",
            last_active_at: null,
            deactivated_at: null,
          },
        ],
        total: 1,
        page: 1,
        page_size: 100,
      }),
    ...routes,
  })
  const queryClient = makeQueryClient()
  queryClient.setDefaultOptions({
    queries: { ...queryClient.getDefaultOptions().queries, retry: false },
  })
  const view = renderWithProviders(<TalentPoolTab campaignId={CAMPAIGN_ID} />, {
    me,
    queryClient,
  })
  return { ...view, calls }
}

const heading = (name: string | RegExp) => screen.findByRole("heading", { level: 2, name })

describe("never run", () => {
  it("explains the search and starts it with an idempotency key", async () => {
    const started = runFixture({
      status: "queued",
      step: null,
      rounds: 0,
      suggestion_count: 0,
    })
    const runs: AgentRun[] = []
    const { calls } = renderTab({
      runs,
      routes: {
        "POST /campaigns/{id}/agent-runs": () => {
          runs.push(started)
          return json(started, 202)
        },
      },
      detail: detailFixture({
        ...started,
        brief: null,
        queries: null,
        suggestions: [],
        outreach_template: null,
      }),
    })

    await heading("Find candidates in your talent pool")
    expect(screen.getByText(/What is sent to the AI provider\./)).toBeTruthy()
    expect(screen.getByText(/Never their name, email address, phone number or links/)).toBeTruthy()
    expect(screen.getByText(/Nothing happens until you approve or skip each person/)).toBeTruthy()

    fireEvent.click(
      screen.getByRole("button", {
        name: "Find candidates in your talent pool",
      }),
    )
    await heading("Waiting to start")
    const [start] = writesOf(calls)
    expect(start.path).toBe(`/campaigns/${CAMPAIGN_ID}/agent-runs`)
    const request = vi
      .mocked(fetch)
      .mock.calls.map(([input]) => input as Request)
      .find((r) => r.method === "POST")
    expect(request?.headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/)
    // Every step is still to come.
    expect(
      within(screen.getByRole("list", { name: "Progress" })).getAllByText("(to come)", { exact: false }),
    ).toHaveLength(4)
  })

  it("says why a start was refused", async () => {
    renderTab({
      routes: {
        "POST /campaigns/{id}/agent-runs": () => problem(429, "Your agency has used today's 20 talent pool searches."),
      },
    })
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Find candidates in your talent pool",
      }),
    )
    expect((await screen.findByRole("alert")).textContent).toContain(
      "Your agency has used today's 20 talent pool searches.",
    )
  })

  it("has no button for a viewer", async () => {
    renderTab({ me: meAs("viewer") })
    await heading("Find candidates in your talent pool")
    expect(screen.getByText("No one has searched the talent pool for this campaign yet.")).toBeTruthy()
    expect(screen.queryByRole("button")).toBeNull()
  })
})

describe("while it searches", () => {
  const running = runFixture({
    status: "running",
    step: "check_each",
    rounds: 2,
    candidates_checked: 4,
    suggestion_count: 0,
  })

  it("shows the steps, the round, the queries, the counter and the brief it understood", async () => {
    const { queryClient } = renderTab({
      runs: [running],
      detail: detailFixture({
        ...running,
        suggestions: [],
        outreach_template: null,
      }),
    })
    act(() => {
      queryClient.setQueryData(queryKeys.agentRuns.progress(RUN_ID), {
        run_id: RUN_ID,
        status: "running",
        step: "check_each",
        round: 2,
        checked: 4,
        of: 12,
        suggestions: 0,
      })
    })
    await heading("Searching your talent pool")
    const progress = await screen.findByRole("list", { name: "Progress" })
    const current = within(progress).getByText("Checking 12 candidates").closest("li")
    expect(current?.getAttribute("aria-current")).toBe("step")
    expect(within(progress).getByText("4 of 12 checked")).toBeTruthy()
    expect(within(progress).getByText("Round 2 of up to 3")).toBeTruthy()
    expect(await within(progress).findByText("payments backend Go")).toBeTruthy()

    const brief = screen.getByRole("region", { name: "What it looks for" })
    expect(within(brief).getByText("Kubernetes")).toBeTruthy()
    expect(within(brief).getByText("Right to work in the UK")).toBeTruthy()
    expect(within(brief).getByText(/Resumes rarely say this/)).toBeTruthy()
    expect(within(brief).getByText("under 35")).toBeTruthy()
    expect(within(brief).getByText("(age)")).toBeTruthy()
  })

  it("stops at once: nothing is decided yet", async () => {
    const { calls } = renderTab({
      runs: [running],
      detail: detailFixture({ ...running, suggestions: [] }),
      routes: {
        "POST /agent-runs/{id}/cancel": () => json({ ...running, cancel_requested_at: "2026-12-28T09:01:00Z" }, 202),
      },
    })
    fireEvent.click(await screen.findByRole("button", { name: "Stop search" }))
    await waitFor(() => expect(writesOf(calls).map((call) => call.path)).toEqual([`/agent-runs/${RUN_ID}/cancel`]))
    expect(screen.queryByRole("alertdialog")).toBeNull()
  })

  it("says when a paused run carries on", async () => {
    const paused = runFixture({
      status: "waiting_quota",
      step: "check_each",
      retry_at: "2026-12-28T14:05:00Z",
      suggestion_count: 0,
    })
    renderTab({
      runs: [paused],
      detail: detailFixture({ ...paused, suggestions: [] }),
    })
    await heading("Paused for the AI provider's limit")
    const expected = new Date("2026-12-28T14:05:00Z").toLocaleTimeString("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
    })
    expect(screen.getByText(`The AI provider's limit was reached. It carries on at ${expected}.`)).toBeTruthy()
  })
})

describe("suggestions", () => {
  it("shows each person's verdicts, missing must-haves as plainly as met ones, and no approve-all", async () => {
    renderTab({ runs: [runFixture()], detail: detailFixture() })
    await heading("Suggestions from your talent pool")
    expect(
      await screen.findByText(/2 suggestions, best first: 2 to decide\. Undecided suggestions expire on 11 Jan\./),
    ).toBeTruthy()

    const ana = screen.getByRole("article", { name: "Ana Lima" })
    expect(within(ana).getByText("1 of 2 must-haves with evidence")).toBeTruthy()
    const verdicts = within(ana)
      .getAllByRole("listitem")
      .map((item) => item.textContent)
    expect(verdicts).toEqual(expect.arrayContaining(["Has itGo", "MissingKubernetes", "No evidenceKafka"]))
    expect(within(ana).getByRole("link", { name: "Ana Lima" }).getAttribute("href")).toBe("/people/p-ana")

    // One Approve per person, nothing that decides them all.
    expect(screen.getAllByRole("button", { name: /^Approve / })).toHaveLength(2)
    expect(screen.queryByRole("button", { name: /approve all|approve every/i })).toBeNull()
  })

  it("records whether the evidence was opened, and sends the edited line with an approval", async () => {
    const { calls } = renderTab({
      runs: [runFixture()],
      detail: detailFixture(),
    })
    const ana = await screen.findByRole("article", { name: "Ana Lima" })
    expect(within(ana).queryByText(/Built the payment ledger in Go/)).toBeNull()

    fireEvent.click(within(ana).getByRole("button", { name: "Show evidence (1 quote)" }))
    expect(within(ana).getByText("“Built the payment ledger in Go”")).toBeTruthy()
    expect(within(ana).getByText("Experience · Finch Pay, 2019–2023 · quoted from the resume")).toBeTruthy()

    fireEvent.change(within(ana).getByLabelText("Why them, in the message"), {
      target: { value: "Your Go ledgers." },
    })
    fireEvent.click(within(ana).getByRole("button", { name: "Approve Ana Lima" }))
    expect(await within(ana).findByText(/Approved\. Adding to Sourced…/)).toBeTruthy()

    const bo = screen.getByRole("article", { name: "Bo Chen" })
    fireEvent.click(within(bo).getByRole("button", { name: "Skip Bo Chen" }))

    await waitFor(() => expect(writesOf(calls)).toHaveLength(2))
    expect(writesOf(calls).map((call) => call.body)).toEqual([
      {
        decisions: [
          {
            suggestion_id: "s-ana",
            decision: "approve",
            evidence_opened: true,
            message: "Your Go ledgers.",
          },
        ],
      },
      {
        decisions: [
          {
            suggestion_id: "s-bo",
            decision: "skip",
            evidence_opened: false,
            message: null,
          },
        ],
      },
    ])
  })

  it("puts a card back when its decision fails", async () => {
    renderTab({
      runs: [runFixture()],
      detail: detailFixture(),
      routes: {
        "POST /agent-runs/{id}/decisions": () => problem(409, "The search is not waiting for decisions."),
      },
    })
    const ana = await screen.findByRole("article", { name: "Ana Lima" })
    fireEvent.click(within(ana).getByRole("button", { name: "Approve Ana Lima" }))
    await waitFor(() =>
      expect(
        (
          within(ana).getByRole("button", {
            name: "Approve Ana Lima",
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(false),
    )
    expect(within(ana).queryByText(/Approved/)).toBeNull()
  })

  it("shows a partly decided run: who decided, and what was added", async () => {
    const detail = detailFixture({
      suggestions: [
        suggestionFixture({ status: "applied", application_id: "app-1" }),
        { ...BO, status: "skipped" },
        suggestionFixture({
          id: "s-cy",
          rank: 3,
          person: { id: "p-cy", name: "Cy Moss", latest_role: null, identity_hidden: false },
        }),
      ],
      decisions: [
        decisionFixture({
          suggestion_id: "s-ana",
          message: "Your Go ledgers.",
        }),
        decisionFixture({
          id: "d-2",
          suggestion_id: "s-bo",
          decision: "skip",
          decided_by_user_id: COLLEAGUE_ID,
        }),
      ],
    })
    renderTab({ runs: [runFixture()], detail })
    expect(await screen.findByText(/3 suggestions, best first: 1 added, 1 skipped, 1 to decide\./)).toBeTruthy()

    const ana = screen.getByRole("article", { name: "Ana Lima" })
    expect(within(ana).getByRole("status").textContent).toContain(
      "Added to Sourced by you · 28 Dec · Open in Candidates",
    )
    expect(within(ana).getByRole("link", { name: "Open in Candidates" }).getAttribute("href")).toBe(
      `/campaigns/${CAMPAIGN_ID}?open=app-1`,
    )
    expect(within(ana).getByText("Your Go ledgers.")).toBeTruthy()
    expect(within(ana).queryByRole("button", { name: /Approve|Skip/ })).toBeNull()

    const bo = screen.getByRole("article", { name: "Bo Chen" })
    expect(await within(bo).findByText(/Skipped by Dana Reyes · 28 Dec/)).toBeTruthy()
    // A skip can still be changed until the run moves on.
    expect(within(bo).getByRole("button", { name: "Approve Bo Chen" })).toBeTruthy()
  })

  it("copies the message for one person, with their name, the recruiter's and their line", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })
    renderTab({ runs: [runFixture()], detail: detailFixture() })
    const ana = await screen.findByRole("article", { name: "Ana Lima" })
    expect((screen.getByLabelText(/A first message to adapt/) as HTMLTextAreaElement).value).toBe(TEMPLATE)

    fireEvent.click(within(ana).getByRole("button", { name: "Copy for Ana" }))
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(
        "Hi Ana,\n\nYou built payment ledgers in Go at Finch Pay.\n\nWe're hiring a Backend Engineer.\n\nBest,\nPriya Shah",
      ),
    )
    expect(toast.success).toHaveBeenCalledWith("Message for Ana copied")
  })

  it("asks before stopping a run with suggestions left to decide", async () => {
    const { calls } = renderTab({
      runs: [runFixture()],
      detail: detailFixture(),
      routes: {
        "POST /agent-runs/{id}/cancel": () => json(runFixture({ status: "cancelled" }), 202),
      },
    })
    fireEvent.click(await screen.findByRole("button", { name: "Stop search" }))
    const dialog = await screen.findByRole("alertdialog", {
      name: "Stop this search?",
    })
    expect(dialog.textContent).toContain(
      "The 2 suggestions you haven't decided are dropped. People already added stay in Sourced.",
    )
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop search" }))
    await waitFor(() => expect(writesOf(calls).map((call) => call.path)).toEqual([`/agent-runs/${RUN_ID}/cancel`]))
  })

  it("is read-only for a viewer", async () => {
    renderTab({
      runs: [runFixture()],
      detail: detailFixture(),
      me: meAs("viewer"),
    })
    const ana = await screen.findByRole("article", { name: "Ana Lima" })
    expect(within(ana).getByText("You built payment ledgers in Go at Finch Pay.")).toBeTruthy()
    expect(
      screen.queryByRole("button", {
        name: /Approve|Skip|Copy for|Stop search/,
      }),
    ).toBeNull()
    expect(screen.queryByRole("textbox")).toBeNull()
  })
})

describe("blind review (E7-08)", () => {
  it("shows a blind campaign's suggestions as labels, with no Person link, line or message to copy", async () => {
    const detail = detailFixture()
    const [ana, ...rest] = detail.suggestions
    renderTab({
      runs: [runFixture()],
      detail: {
        ...detail,
        suggestions: [
          {
            ...ana,
            person: { id: "p-ana", name: "Candidate 9C1E", latest_role: "Payments Backend Engineer", identity_hidden: true },
            outreach_line: null,
          },
          ...rest,
        ],
      },
    })

    const card = await screen.findByRole("article", { name: "Candidate 9C1E" })
    expect(within(card).queryByRole("link")).toBeNull()
    expect(within(card).getByText("Payments Backend Engineer")).toBeTruthy()
    expect(within(card).queryByRole("button", { name: /^Copy for/ })).toBeNull()
    expect(screen.queryByText("Ana Lima")).toBeNull()
    // Deciding still works: the evidence is what they are judged on.
    expect(within(card).getByRole("button", { name: "Approve Candidate 9C1E" })).toBeTruthy()
  })
})

describe("after the search", () => {
  it("links a finished run to the Sourced stage, and offers a new search", async () => {
    const done = runFixture({
      status: "completed",
      step: null,
      finished_at: "2026-12-28T11:00:00Z",
    })
    renderTab({
      runs: [done],
      detail: detailFixture({
        ...done,
        suggestions: [suggestionFixture({ status: "applied" }), { ...BO, status: "skipped" }],
      }),
    })
    await heading("Search finished")
    expect(await screen.findByText(/1 person added to Sourced, 1 skipped\./)).toBeTruthy()
    expect(screen.getByRole("link", { name: "See them in Candidates" }).getAttribute("href")).toBe(
      `/campaigns/${CAMPAIGN_ID}?stage=sourced`,
    )
    expect(screen.getByRole("button", { name: "Search again" })).toBeTruthy()
  })

  it("says when no one matched", async () => {
    const none = runFixture({
      status: "completed",
      step: null,
      suggestion_count: 0,
    })
    renderTab({
      runs: [none],
      detail: detailFixture({
        ...none,
        suggestions: [],
        outreach_template: null,
      }),
    })
    await heading("No one in your talent pool matches")
    expect(screen.getByText(/found no one with evidence for the must-haves/)).toBeTruthy()
  })

  it("explains a failure and tries again as a new search", async () => {
    const failed = runFixture({
      status: "failed",
      step: "check_each",
      error_code: "provider",
      error_detail: "The AI provider did not answer.",
      suggestion_count: 0,
    })
    const { calls } = renderTab({
      runs: [failed],
      detail: detailFixture({ ...failed, suggestions: [] }),
      routes: {
        "POST /campaigns/{id}/agent-runs": () => json(runFixture({ id: "run-2", status: "queued" }), 202),
      },
    })
    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("The AI provider couldn't finish the search")
    expect(alert.textContent).toContain("The AI provider did not answer.")
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }))
    await waitFor(() =>
      expect(writesOf(calls).map((call) => call.path)).toEqual([`/campaigns/${CAMPAIGN_ID}/agent-runs`]),
    )
  })

  it("keeps the people a stopped run added", async () => {
    const stopped = runFixture({ status: "cancelled", step: null })
    renderTab({
      runs: [stopped],
      detail: detailFixture({
        ...stopped,
        suggestions: [suggestionFixture({ status: "applied" }), { ...BO, status: "cancelled" }],
      }),
    })
    await heading("Search stopped")
    expect(await screen.findByText("1 person was added before it stopped; they stay in Sourced.")).toBeTruthy()
    expect(within(screen.getByRole("article", { name: "Bo Chen" })).getByRole("status").textContent).toContain(
      "Not decided before the search ended",
    )
  })

  it("says an expired run's suggestions were dropped", async () => {
    const expired = runFixture({
      status: "expired",
      step: null,
      expires_at: null,
    })
    renderTab({
      runs: [expired],
      detail: detailFixture({ ...expired, suggestions: [] }),
    })
    await heading("Search expired")
    expect(screen.getByText("No one decided within 14 days, so its suggestions were dropped.")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Search again" })).toBeTruthy()
  })
})
