import { describe as group, expect, it } from "vitest"

import { actorName, describe, details, looksRubberStamped, shareText, sinceDaysAgo, subject } from "./describe"
import { entryFixture, scoreFixture, windowFixture } from "./fixtures"

group("describe", () => {
  it.each([
    [{ from_value: "screened", to_value: "phone_call" }, "Moved from Screened to Phone screen"],
    [{ from_value: null, to_value: "screened" }, "Moved from New to Screened"],
    [{ to_value: "rejected_manual", reason: "overqualified" as const }, "Marked not a fit: Overqualified"],
    [{ to_value: "rejected_manual", reason: null }, "Marked not a fit"],
    [{ from_value: "rejected_manual", to_value: "screened" }, "Restored from Not a fit to Screened"],
    [
      { from_value: null, to_value: "sourced", agent_run_id: "r0000000-0000-4000-8000-000000000001" },
      "Added from the talent pool (an agent suggestion)",
    ],
    [{ from_value: "technical", to_value: null }, "Cleared the stage (was Technical)"],
  ])("words a stage change %j", (fields, expected) => {
    expect(describe(entryFixture(fields))).toBe(expected)
  })

  it("words a category set and cleared, flags, rescores and reveals", () => {
    expect(describe(entryFixture({ kind: "category_changed", from_value: null, to_value: "weak_match" }))).toBe(
      "Set the category to Unlikely match",
    )
    expect(
      describe(
        entryFixture({
          kind: "category_changed",
          from_value: "weak_match",
          to_value: null,
          ai_category: "strong_match",
        }),
      ),
    ).toBe("Went back to the AI's category, Strong match")
    expect(describe(entryFixture({ kind: "flag_dismissed", flags: ["hidden_text", "instructions"] }))).toBe(
      "Dismissed the flags: hidden text, instructions aimed at the AI",
    )
    expect(describe(entryFixture({ kind: "rescore_requested" }))).toBe("Asked for a rescore")
    expect(describe(entryFixture({ kind: "identity_revealed" }))).toBe("Revealed who the candidate is")
  })

  it("words an upload's score and a rescore", () => {
    expect(describe(scoreFixture())).toBe("Scored on upload: 81, Strong match")
    expect(describe(scoreFixture({ actor: { id: "u1", name: "Ben" } }))).toBe("Rescored: 81, Strong match")
  })
})

group("details", () => {
  it("gives a score's versions, model, tokens and quotes", () => {
    expect(details(scoreFixture())).toEqual([
      "Requirements version 2 · gemini-2.5-flash · prompt assess_candidate/1 · 1,545 tokens · 2 of 3 quotes found in the resume",
    ])
  })

  it("gives the AI's view of a person's action and the must-haves named", () => {
    const rejected = entryFixture({
      to_value: "rejected_manual",
      reason: "missing_must_have",
      must_haves: [
        { id: "m1", text: "React" },
        { id: "m2", text: "PostgreSQL" },
      ],
      brief_version: 3,
    })
    expect(details(rejected)).toEqual([
      "The AI said Strong match.",
      "Missing: React, PostgreSQL (requirements version 3)",
    ])
    expect(details(entryFixture({ kind: "rescore_requested" }))).toEqual([])
  })
})

group("who and about whom", () => {
  it("names the AI for an upload's score, and a former member", () => {
    expect(actorName(scoreFixture())).toBe("HireFlow AI")
    expect(actorName(entryFixture({ actor: { id: "u1", name: null } }))).toBe("Former member")
    expect(actorName(entryFixture())).toBe("Ana Recruiter")
    expect(subject(entryFixture())).toBe("Ada Lovelace · Backend Engineer")
  })
})

group("the summary", () => {
  it("says the share, none, or nothing without decisions", () => {
    expect(shareText(windowFixture())).toBe("2 of 8 (25%)")
    expect(shareText(windowFixture({ disagreements: 0, share: 0 }))).toBe("none of 8 (0%)")
    expect(shareText(windowFixture({ decisions: 0, disagreements: 0, share: null }))).toBeNull()
  })

  it("warns only with enough decisions and none against the AI", () => {
    expect(looksRubberStamped(windowFixture({ decisions: 12, disagreements: 0, share: 0 }))).toBe(true)
    expect(looksRubberStamped(windowFixture({ decisions: 9, disagreements: 0, share: 0 }))).toBe(false)
    expect(looksRubberStamped(windowFixture({ decisions: 12, disagreements: 1, share: 1 / 12 }))).toBe(false)
  })

  it("starts the last N days N-1 days before today, in UTC", () => {
    expect(sinceDaysAgo(7, new Date("2026-12-31T23:30:00Z"))).toBe("2026-12-25")
    expect(sinceDaysAgo(30, new Date("2026-03-01T00:10:00Z"))).toBe("2026-01-31")
  })
})
