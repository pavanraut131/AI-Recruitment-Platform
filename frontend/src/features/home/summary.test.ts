import { describe, expect, it } from "vitest"

import { WEEK_DATES, makeCampaign, stages } from "./fixtures"
import {
  campaignLegend,
  campaignStack,
  campaignSubline,
  lastProcessedPhrase,
  sparkPoints,
  weekDelta,
  weekRange,
  weekdayShort,
} from "./summary"

describe("a campaign card's words", () => {
  it("stacks new, in progress and offer or hired, each a share of every application", () => {
    // Sourced (added from the talent pool) is in progress: in the pipeline, approved by a person.
    const counts = stages({ unreviewed: 7, sourced: 2, screened: 2, phone_call: 3, technical: 2, offer: 1, rejected_manual: 7 })
    expect(campaignStack(counts)).toEqual({ fresh: 7, progress: 9, closing: 1, total: 24 })
    expect(campaignLegend(counts).map(({ label }) => label)).toEqual(["7 new", "9 in progress", "1 offer"])
    expect(campaignLegend(stages({ offer: 2, hired: 1 })).map(({ label }) => label)).toEqual(["2 offers, 1 hired"])
    expect(campaignLegend(stages({ hired: 1 })).map(({ label }) => label)).toEqual(["1 hired"])
    expect(campaignLegend(stages())).toEqual([])
  })

  it("says the client, then what is new today or how long it has been quiet", () => {
    const now = new Date("2026-11-26T09:00:00Z")
    expect(campaignSubline(makeCampaign(), now, 7)).toBe("General · 5 new today")
    const quiet = makeCampaign({ counts: { ...makeCampaign().counts, new_resumes_24h: 0 } })
    expect(campaignSubline(quiet, now, 7)).toBe("General · no activity for 9 days")
    expect(campaignSubline(quiet, new Date("2026-11-20T09:00:00Z"), 7)).toBe("General")
  })

  it("says when the last upload finished, by the reader's clock", () => {
    const now = new Date(2026, 11, 11, 15, 0)
    expect(lastProcessedPhrase(new Date(2026, 11, 11, 8, 12).toISOString(), now)).toBe("at 08:12")
    expect(lastProcessedPhrase(new Date(2026, 11, 10, 16, 40).toISOString(), now)).toBe("on Thursday at 16:40")
    expect(lastProcessedPhrase(new Date(2026, 11, 3, 16, 40).toISOString(), now)).toBe("on 3 Dec")
  })
})

describe("this week", () => {
  it("names the 7 days, across a month too", () => {
    const days = WEEK_DATES.map((date) => ({ date, resumes: 0, strong_matches: 0 }))
    expect(weekRange(days)).toBe("Thu 12 – Wed 18 Nov")
    const across = ["2026-11-28", "2026-12-04"].map((date) => ({ date, resumes: 0, strong_matches: 0 }))
    expect(weekRange(across)).toBe("Sat 28 Nov – Fri 4 Dec")
    expect(weekdayShort("2026-12-11")).toBe("Fri")
  })

  it("compares with last week", () => {
    expect(weekDelta(38, 29)).toBe("+9 on last week")
    expect(weekDelta(11, 21)).toBe("−10 on last week")
    expect(weekDelta(4, 4)).toBe("Same as last week")
  })

  it("draws the sparkline from the baseline up to the week's highest day", () => {
    expect(sparkPoints([0, 5, 10], 92, 28, 3)).toEqual([
      [3, 25],
      [46, 14],
      [89, 3],
    ])
    // A quiet week stays on the baseline.
    expect(sparkPoints([0, 0], 92, 28, 3)).toEqual([
      [3, 25],
      [89, 25],
    ])
  })
})
