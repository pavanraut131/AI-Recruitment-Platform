import { describe, expect, it } from "vitest"

import { BRIEF, decisionFixture, runFixture, suggestionFixture } from "./fixtures"
import {
  composeMessage,
  decisionCounts,
  firstName,
  isDecidable,
  latestDecisions,
  mustHaveSummary,
  orderedVerdicts,
  parseBrief,
  parseQueries,
  progressSteps,
  tabState,
} from "./model"

describe("tabState", () => {
  it("maps every run status to what the tab shows", () => {
    expect(tabState(undefined)).toBe("never_run")
    for (const status of ["queued", "running", "waiting_quota", "failed", "cancelled", "expired"] as const) {
      expect(tabState(runFixture({ status }))).toBe(status)
    }
    expect(tabState(runFixture({ status: "awaiting_approval" }))).toBe("deciding")
    expect(tabState(runFixture({ status: "applying" }))).toBe("deciding")
    expect(tabState(runFixture({ status: "completed", suggestion_count: 3 }))).toBe("completed")
    expect(tabState(runFixture({ status: "completed", suggestion_count: 0 }))).toBe("no_matches")
  })
})

describe("progressSteps", () => {
  const states = (steps: ReturnType<typeof progressSteps>) => steps.map((step) => step.state)

  it("has every step to come before the first node", () => {
    expect(states(progressSteps(runFixture({ step: null, rounds: 0 })))).toEqual([
      "upcoming",
      "upcoming",
      "upcoming",
      "upcoming",
    ])
  })

  it("groups the graph's nodes into the four steps a person reads", () => {
    expect(states(progressSteps(runFixture({ step: "understand" })))).toEqual([
      "active",
      "upcoming",
      "upcoming",
      "upcoming",
    ])
    for (const step of ["plan_search", "retrieve", "evaluate"]) {
      expect(states(progressSteps(runFixture({ step })))).toEqual(["done", "active", "upcoming", "upcoming"])
    }
    expect(states(progressSteps(runFixture({ step: "draft" })))).toEqual(["done", "done", "done", "active"])
  })

  it("names the round and counts the candidates being checked", () => {
    const steps = progressSteps(runFixture({ step: "check_each", rounds: 2, candidates_checked: 4 }), { of: 12 })
    expect(steps[1].detail).toBe("Round 2 of up to 3")
    expect(steps[2]).toMatchObject({
      label: "Checking 12 candidates",
      detail: "4 of 12 checked",
      state: "active",
    })
    // Without the event (the stream is down), the count still shows.
    expect(progressSteps(runFixture({ step: "check_each", candidates_checked: 4 }))[2]).toMatchObject({
      label: "Checking candidates",
      detail: "4 checked",
    })
  })
})

describe("parseBrief", () => {
  it("reads the agent's brief, with the requirements it can't check and the ones it ignored", () => {
    expect(parseBrief(BRIEF)).toEqual({
      role: "Backend Engineer",
      mustHaves: [
        { id: "m1", text: "Go", searchable: true },
        { id: "m2", text: "Kubernetes", searchable: true },
        { id: "m3", text: "Right to work in the UK", searchable: false },
      ],
      niceToHaves: [{ id: "n1", text: "Kafka", searchable: true }],
      seniority: "senior",
      minYears: 5,
      ignored: [{ text: "under 35", attribute: "age" }],
    })
  })

  it("is null before the brief is read, and leaves out what is malformed", () => {
    expect(parseBrief(null)).toBeNull()
    expect(parseBrief({ must_haves: [] })).toBeNull()
    expect(
      parseBrief({
        role: "X",
        must_haves: [{ id: "m1" }, "Go"],
        ignored: [{ text: 3 }],
      }),
    ).toMatchObject({
      mustHaves: [],
      ignored: [],
    })
  })
})

describe("parseQueries", () => {
  it("lists each round's query texts in round order", () => {
    expect(
      parseQueries([
        { round: 2, queries: [{ text: "Kafka", covers: [] }] },
        {
          round: 1,
          queries: [{ text: "payments Go", covers: ["m1"] }, { covers: [] }],
        },
        "junk",
      ]),
    ).toEqual([
      { round: 1, queries: ["payments Go"] },
      { round: 2, queries: ["Kafka"] },
    ])
    expect(parseQueries(null)).toEqual([])
  })
})

describe("suggestions", () => {
  it("orders must-haves before nice-to-haves", () => {
    const { mustHaves, niceToHaves } = orderedVerdicts(suggestionFixture().verdicts)
    expect(mustHaves.map((verdict) => verdict.requirement)).toEqual(["Go", "Kubernetes"])
    expect(niceToHaves.map((verdict) => verdict.requirement)).toEqual(["Kafka"])
  })

  it("says how many must-haves have evidence", () => {
    expect(mustHaveSummary({ met_count: 3, must_have_count: 4 })).toBe("3 of 4 must-haves with evidence")
    expect(mustHaveSummary({ met_count: 1, must_have_count: 1 })).toBe("1 of 1 must-have with evidence")
    expect(mustHaveSummary({ met_count: 0, must_have_count: 0 })).toBe("No must-haves to check")
  })

  it("counts the decisions", () => {
    const statuses = ["applied", "applied", "approved", "skipped", "pending", "failed"] as const
    expect(decisionCounts(statuses.map((status) => ({ status })))).toEqual({
      total: 6,
      added: 2,
      adding: 1,
      skipped: 1,
      pending: 1,
    })
  })

  it("lets a decision change until it is applied, while the run waits", () => {
    const waiting = runFixture({ status: "awaiting_approval" })
    for (const status of ["pending", "approved", "skipped"] as const)
      expect(isDecidable(waiting, { status })).toBe(true)
    for (const status of ["applied", "already_in_campaign", "failed", "cancelled"] as const) {
      expect(isDecidable(waiting, { status })).toBe(false)
    }
    expect(isDecidable(runFixture({ status: "applying" }), { status: "pending" })).toBe(false)
  })

  it("keeps each suggestion's latest decision", () => {
    const latest = latestDecisions([
      decisionFixture({ id: "d-1", decision: "approve" }),
      decisionFixture({ id: "d-2", decision: "skip" }),
      decisionFixture({ id: "d-3", suggestion_id: "s-bo" }),
    ])
    expect(latest.get("s-ana")?.id).toBe("d-2")
    expect(latest.get("s-bo")?.id).toBe("d-3")
  })
})

describe("composeMessage", () => {
  const template = "Hi {first_name},\n\nWe're hiring a Backend Engineer.\n\nBest,\n{recruiter_name}"

  it("fills in the names and puts the person's line after the greeting", () => {
    expect(
      composeMessage(template, {
        firstName: "Ana",
        recruiterName: "Priya Shah",
        line: " You built ledgers in Go. ",
      }),
    ).toBe("Hi Ana,\n\nYou built ledgers in Go.\n\nWe're hiring a Backend Engineer.\n\nBest,\nPriya Shah")
  })

  it("works without a line, a first name or blank lines", () => {
    expect(
      composeMessage(template, {
        firstName: null,
        recruiterName: "Priya",
        line: "",
      }),
    ).toBe("Hi there,\n\nWe're hiring a Backend Engineer.\n\nBest,\nPriya")
    expect(
      composeMessage("Hi {first_name}, a role for you.", {
        firstName: "Bo",
        recruiterName: "P",
        line: "Go.",
      }),
    ).toBe("Hi Bo, a role for you.\n\nGo.")
    expect(
      composeMessage("Hi {first_name},\nA role.", {
        firstName: "Bo",
        recruiterName: "P",
        line: "Go.",
      }),
    ).toBe("Hi Bo,\n\nGo.\n\nA role.")
  })

  it("takes the first word of a name", () => {
    expect(firstName("  Ana Maria Lima ")).toBe("Ana")
    expect(firstName(null)).toBeNull()
    expect(firstName("  ")).toBeNull()
  })
})
