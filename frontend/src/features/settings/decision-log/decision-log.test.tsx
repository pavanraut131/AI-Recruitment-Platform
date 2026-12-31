import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import axe from "axe-core"
import { beforeEach, describe, expect, it } from "vitest"

import { json, mockRoutes, pageOf, type RouteCall } from "@/test/api"
import { meAs } from "@/test/auth"
import { installDomPolyfills } from "@/test/helpers"

import { renderSettings } from "../test-utils"
import { DecisionLogSettings } from "./decision-log"
import { APPLICATION, entryFixture, logFixture, scoreFixture, windowFixture } from "./fixtures"

const CAMPAIGNS = [
  { id: APPLICATION.campaign.id, title: "Backend Engineer" },
  { id: "c0000000-0000-4000-8000-000000000002", title: "Data Analyst" },
]

const REJECTED = entryFixture({
  occurred_at: "2026-12-30T10:00:00Z",
  to_value: "rejected_manual",
  reason: "missing_must_have",
  note: "No production Kubernetes.",
  must_haves: [{ id: "m2", text: "Kubernetes" }],
  brief_version: 2,
  against_ai: true,
})
const MOVED = entryFixture({ occurred_at: "2026-12-30T09:30:00Z", actor: { id: "u2", name: null } })
const SCORED = scoreFixture({ occurred_at: "2026-12-30T09:00:00Z" })

function logApi(log = logFixture([REJECTED, MOVED, SCORED])) {
  return mockRoutes({
    "GET /decision-log": () => json(log),
    "GET /campaigns": () => json(pageOf(CAMPAIGNS, { page_size: 100 })),
  })
}

function logCalls(calls: RouteCall[]) {
  return calls.filter((call) => call.path === "/decision-log")
}

async function chooseOption(label: string, option: string) {
  fireEvent.click(screen.getByRole("combobox", { name: label }))
  fireEvent.click(await screen.findByRole("option", { name: option }))
}

beforeEach(() => installDomPolyfills())

describe("DecisionLogSettings", () => {
  it("lists who did what, newest first, with the reason, note and must-haves", async () => {
    logApi()
    renderSettings(<DecisionLogSettings />)

    const list = await screen.findByRole("list", { name: "Decision log" })
    const items = within(list)
      .getAllByRole("listitem")
      .filter((item) => item.parentElement === list)
    expect(items.map((item) => item.getAttribute("data-kind"))).toEqual(["stage_changed", "stage_changed", "score"])
    const [rejected, moved, scored] = items
    expect(rejected.textContent).toContain("Ana Recruiter")
    expect(rejected.textContent).toContain("Marked not a fit: Missing a must-have")
    expect(rejected.textContent).toContain("Against the AI")
    expect(rejected.textContent).toContain("Missing: Kubernetes (requirements version 2)")
    expect(rejected.textContent).toContain("No production Kubernetes.")
    expect(rejected.textContent).toContain("The AI said Strong match.")
    expect(moved.textContent).toContain("Former member")
    expect(moved.textContent).not.toContain("Against the AI")
    expect(scored.textContent).toContain("HireFlow AI")
    expect(scored.textContent).toContain("Scored on upload: 81, Strong match")
    expect(scored.textContent).toContain("1,545 tokens")
    // The verdicts are folded away, with their quotes.
    expect(within(scored).getByText("Verdicts and evidence").closest("details")?.open).toBe(false)
    expect(within(scored).getByRole("list", { name: "Must-haves" }).textContent).toContain(
      "Built payment APIs in Python.",
    )
  })

  it("shows how often people went against the AI, now and in the 30 days before", async () => {
    logApi()
    renderSettings(<DecisionLogSettings />)

    const summary = await screen.findByText("Last 30 days")
    const block = summary.closest("[data-slot=disagreement]") as HTMLElement
    expect(block.textContent).toContain("2 of 8 (25%)")
    expect(block.textContent).toContain("The 30 days before")
    expect(block.textContent).toContain("No decisions")
    expect(within(block).queryByRole("note")).toBeNull()
  })

  it("warns when nobody has gone against the AI over enough decisions", async () => {
    logApi(
      logFixture([MOVED], {
        disagreement: {
          current: windowFixture({ decisions: 14, disagreements: 0, share: 0 }),
          previous: windowFixture(),
        },
      }),
    )
    renderSettings(<DecisionLogSettings />)

    const note = await screen.findByRole("note")
    expect(note.textContent).toContain("Nobody has gone against the AI in 30 days")
    expect(note.textContent).toContain("14 decisions")
  })

  it("filters by campaign, kind and period, and the summary names the campaign", async () => {
    const calls = logApi()
    renderSettings(<DecisionLogSettings />)
    await screen.findByRole("list", { name: "Decision log" })
    expect(logCalls(calls)[0].url.searchParams.toString()).toBe("page=1&page_size=50")

    await chooseOption("Campaign", "Backend Engineer")
    await chooseOption("What", "Stage changes")
    await chooseOption("When", "Last 7 days")

    await waitFor(() => {
      const query = logCalls(calls).at(-1)!.url.searchParams
      expect(query.get("campaign_id")).toBe(APPLICATION.campaign.id)
      expect(query.getAll("kind")).toEqual(["stage_changed"])
      expect(query.get("since")).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    })
    expect(await screen.findByText("Last 30 days, Backend Engineer")).toBeTruthy()
  })

  it("opens a candidate's timeline, oldest first, and goes back", async () => {
    const calls = logApi()
    renderSettings(<DecisionLogSettings />)
    await screen.findByRole("list", { name: "Decision log" })

    fireEvent.click(screen.getAllByRole("button", { name: "Ada Lovelace · Backend Engineer" })[0])

    expect(await screen.findByRole("heading", { name: "Timeline: Ada Lovelace" })).toBeTruthy()
    const query = logCalls(calls).at(-1)!.url.searchParams
    expect(query.get("application_id")).toBe(APPLICATION.id)
    expect(query.get("oldest_first")).toBe("true")
    expect(screen.getByRole("link", { name: "Open it in the campaign" }).getAttribute("href")).toBe(
      `/campaigns/${APPLICATION.campaign.id}?open=${APPLICATION.id}`,
    )
    // Inside a timeline, entries don't link to it again.
    expect(screen.queryByRole("button", { name: "Ada Lovelace · Backend Engineer" })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "Back to the log" }))
    expect(await screen.findByRole("heading", { name: "Every score and action" })).toBeTruthy()
  })

  it("says when nothing is recorded yet, and when nothing matches", async () => {
    logApi(logFixture([]))
    renderSettings(<DecisionLogSettings />)
    expect(await screen.findByText("Nothing recorded yet")).toBeTruthy()

    await chooseOption("What", "Scores")
    expect(await screen.findByText("Nothing matches these filters")).toBeTruthy()
  })

  it("only reads: nothing on the page writes", async () => {
    const calls = logApi()
    renderSettings(<DecisionLogSettings />)
    await screen.findByRole("list", { name: "Decision log" })
    fireEvent.click(screen.getAllByText("Verdicts and evidence")[0])
    fireEvent.click(screen.getAllByRole("button", { name: "Ada Lovelace · Backend Engineer" })[0])
    await screen.findByRole("heading", { name: "Timeline: Ada Lovelace" })

    expect(calls.length).toBeGreaterThan(0)
    expect(calls.filter((call) => call.method !== "GET")).toEqual([])
  })

  it.each(["recruiter", "viewer"] as const)("tells a %s they can't read it, without asking the API", async (role) => {
    const calls = logApi()
    renderSettings(<DecisionLogSettings />, { me: meAs(role) })

    expect(await screen.findByText("You don't have access to this page")).toBeTruthy()
    expect(logCalls(calls)).toEqual([])
  })

  it("has no accessibility violations", async () => {
    logApi()
    const { container } = renderSettings(<DecisionLogSettings />)
    await screen.findByRole("list", { name: "Decision log" })

    const results = await axe.run(container, { rules: { "color-contrast": { enabled: false } } })
    expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(", ")}`)).toEqual([])
  })
})
