import { describe, expect, it } from "vitest"

import { BACKEND, DATA, NO_ATTENTION, makeCampaign, makeHome, makeItem, makeStats, stages } from "./fixtures"
import {
  attentionItems,
  nextBestActions,
  nextStep,
  onboardingPlace,
  orderReviewItems,
  possibleDividerIndex,
  queueBaseline,
  splitArrivals,
  stageBreakdown,
  stageHref,
  statsFromHome,
  stepsDone,
  sumStages,
  unlikelyWaiting,
  type HomeData,
} from "./model"

const NOW = new Date("2026-11-18T12:00:00Z")
const OPTIONS = { now: NOW, canUpload: true, canSource: false, canCreateCampaign: true }

describe("the review queue's order", () => {
  it("puts strong before possible, then the best score, then the newest", () => {
    const items = [
      makeItem("possible-high", { category: "moderate_match", score: 74 }),
      makeItem("strong-old", { score: 80, created_at: "2026-11-10T08:00:00Z" }),
      makeItem("strong-best", { score: 95 }),
      makeItem("strong-new", { score: 80, created_at: "2026-11-18T09:00:00Z" }),
      makeItem("unscored", { category: "moderate_match", score: null }),
    ]
    expect(orderReviewItems(items).map((item) => item.id)).toEqual([
      "strong-best",
      "strong-new",
      "strong-old",
      "possible-high",
      "unscored",
    ])
  })

  it("draws the possible-matches divider above the first possible match after strong ones only", () => {
    const strong = makeItem("a")
    const possible = makeItem("b", { category: "moderate_match", score: 60 })
    expect(possibleDividerIndex([strong, possible])).toBe(1)
    expect(possibleDividerIndex([possible])).toBe(-1)
    expect(possibleDividerIndex([strong])).toBe(-1)
  })
})

describe("new arrivals", () => {
  const loaded = new Date("2026-11-18T10:00:00Z")
  const first = [makeItem("a", { created_at: "2026-11-18T08:00:00Z" }), makeItem("b", { score: 80 })]

  it("shows everything Home loaded with", () => {
    const { shown, arrivals } = splitArrivals(first, queueBaseline(first, loaded))
    expect(shown.map((item) => item.id)).toEqual(["a", "b"])
    expect(arrivals).toEqual([])
  })

  it("holds back a match scored after Home loaded, and slots older ones in quietly", () => {
    const baseline = queueBaseline(first, loaded)
    const later = [
      ...first,
      makeItem("new", { score: 99, created_at: "2026-11-18T10:05:00Z" }),
      // Below the first 10 before; it moves up when a row above it is reviewed.
      makeItem("moved-up", { score: 51, category: "moderate_match", created_at: "2026-11-01T08:00:00Z" }),
    ]
    const { shown, arrivals } = splitArrivals(later, baseline)
    expect(shown.map((item) => item.id)).toEqual(["a", "b", "moved-up"])
    expect(arrivals.map((item) => item.id)).toEqual(["new"])

    // Revealed: known from now on.
    const revealed = { ...baseline, known: new Set([...baseline.known, "new"]) }
    expect(splitArrivals(later, revealed).shown.map((item) => item.id)).toEqual(["new", "a", "b", "moved-up"])
  })

  it("counts from the newest row when it is later than the load (a clock behind the server)", () => {
    const ahead = [makeItem("a", { created_at: "2026-11-18T10:30:00Z" })]
    expect(queueBaseline(ahead, loaded).since).toBe("2026-11-18T10:30:00Z")
  })
})

describe("needs attention", () => {
  const home = makeHome({
    attention: {
      failed_resumes: [
        { campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" }, count: 2 },
        { campaign: { id: DATA, title: "Data team", status: "active" }, count: 1 },
      ],
      stuck: [
        {
          stage: "phone_call",
          count: 3,
          campaigns: [{ campaign: { id: DATA, title: "Data team", status: "active" }, count: 3 }],
        },
      ],
      offers_waiting: {
        count: 1,
        oldest: {
          id: "app-offer",
          campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" },
          person: { id: "p", name: "Odette Larkin", email: null, current_role: null, identity_hidden: false },
          pipeline_stage: "offer",
          stage_changed_at: "2026-11-12T09:00:00Z",
        },
      },
      quiet_campaigns: [{ id: DATA, title: "Data team", status: "active" }],
      pool_suggestions: [],
      flagged: [],
    },
  })

  it("counts flagged candidates in one line after failed uploads, leading to the campaign with most (E7-05)", () => {
    const flagged = {
      ...home,
      attention: {
        ...home.attention,
        flagged: [
          { campaign: { id: DATA, title: "Data team", status: "active" as const }, count: 2 },
          { campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" as const }, count: 1 },
        ],
      },
    }
    const items = attentionItems(flagged, OPTIONS)
    expect(items.map((item) => item.kind)).toEqual(["failed", "flagged", "offer", "stuck", "quiet"])
    expect(items[1]).toEqual({
      key: "flagged",
      kind: "flagged",
      title: "3 candidates flagged for a look",
      detail: "Data team (2) and Backend hire, Q1 (1)",
      action: { label: "Review them", href: `/campaigns/${DATA}?flagged=true` },
    })
  })

  it("lists failed uploads, an offer waiting, people stuck and quiet campaigns, one action each", () => {
    const items = attentionItems(home, OPTIONS)
    expect(items.map((item) => item.kind)).toEqual(["failed", "offer", "stuck", "quiet"])
    expect(items.map((item) => item.title)).toEqual([
      "3 resumes couldn't be read",
      "1 offer has waited 6 days for an answer",
      "3 candidates have been in Phone screen for 7+ days",
      "Data team has had no activity this week",
    ])
    expect(items[0].detail).toBe("Backend hire, Q1 (2) and Data team (1)")
    expect(items[0].action).toEqual({ label: "Open uploads", href: `/campaigns/${BACKEND}?tab=uploads` })
    expect(items[1].detail).toBe("Odette Larkin · Backend hire, Q1")
    expect(items[1].action).toEqual({ label: "Open application", href: `/campaigns/${BACKEND}?open=app-offer` })
    expect(items[2].action).toEqual({ label: "Review them", href: `/campaigns/${DATA}?stage=phone_call` })
    expect(items[3].detail).toBe("General · last change yesterday")
    expect(items[3].action).toMatchObject({ label: "Upload resumes", upload: { id: DATA } })
  })

  it("links to the campaign instead of uploading for a role that can't upload", () => {
    const quiet = attentionItems(home, { now: NOW, canUpload: false, canSource: false }).at(-1)
    expect(quiet?.action).toEqual({ label: "Open campaign", href: `/campaigns/${DATA}` })
  })

  it("is empty when nothing needs attention", () => {
    expect(attentionItems(makeHome(), OPTIONS)).toEqual([])
  })

  it("ranks the next-best actions: offer, stuck, failed, quiet, then the unlikely matches", () => {
    const items = nextBestActions(home, 5, OPTIONS)
    expect(items.map((item) => item.kind)).toEqual(["offer", "stuck", "failed", "quiet", "unlikely"])
    const unlikely = items.at(-1)!
    expect(unlikely.title).toBe("5 unlikely matches haven't had a first look")
    // Most of them in the Backend campaign (5 with no stage), filtered to the unlikely and not-a-match ones.
    expect(unlikely.detail).toBe("Across 2 campaigns, most in Backend hire, Q1")
    expect(unlikely.action).toEqual({ label: "Look through them", href: `/campaigns/${BACKEND}?cat=weak,low` })
    expect(nextBestActions(home, 1, OPTIONS).at(-1)?.title).toBe("1 unlikely match hasn't had a first look")
  })

  describe("the talent pool's suggestions (E8-07)", () => {
    const waiting = makeHome({
      attention: {
        ...home.attention,
        pool_suggestions: [
          { campaign: { id: BACKEND, title: "Backend hire, Q1", status: "active" }, run_id: "run-1", pending: 4 },
          { campaign: { id: "c-unlisted", title: "Ops lead", status: "active" }, run_id: "run-2", pending: 1 },
        ],
      },
    })
    const sourcing = { ...OPTIONS, canSource: true }

    it("adds one line per campaign after failed uploads, linking to its Talent pool tab", () => {
      const items = attentionItems(waiting, sourcing)
      expect(items.map((item) => item.kind)).toEqual(["failed", "pool", "pool", "offer", "stuck", "quiet"])
      const [first, second] = items.filter((item) => item.kind === "pool")
      expect(first.title).toBe("4 suggestions from your talent pool waiting")
      expect(first.detail).toBe("Backend hire, Q1 · General")
      expect(first.action).toEqual({ label: "Review suggestions", href: `/campaigns/${BACKEND}?tab=talent` })
      // A campaign beyond Home's campaign cards: no client to name.
      expect(second.title).toBe("1 suggestion from your talent pool waiting")
      expect(second.detail).toBe("Ops lead")
    })

    it("ranks them after an offer waiting among the next-best actions", () => {
      expect(nextBestActions(waiting, 0, sourcing).map((item) => item.kind)).toEqual([
        "offer",
        "pool",
        "pool",
        "stuck",
        "failed",
        "quiet",
      ])
    })

    it("hides them from those who can't decide them", () => {
      expect(attentionItems(waiting, OPTIONS).some((item) => item.kind === "pool")).toBe(false)
      expect(nextBestActions(waiting, 0, OPTIONS).some((item) => item.kind === "pool")).toBe(false)
    })
  })

  it("never leaves the queue's place empty: more resumes, or a new campaign", () => {
    const calm = makeHome({ attention: NO_ATTENTION })
    const [upload] = nextBestActions(calm, 0, OPTIONS)
    expect(upload.kind).toBe("upload")
    expect(upload.title).toBe("More resumes for Backend hire, Q1")

    const closed = makeHome({ active_campaigns: [] })
    expect(nextBestActions(closed, 0, OPTIONS)).toMatchObject([
      { kind: "no-open", action: { label: "New campaign", href: "/campaigns/new" } },
    ])
    expect(nextBestActions(closed, 0, { ...OPTIONS, canCreateCampaign: false })[0].action).toEqual({
      label: "Open campaigns",
      href: "/campaigns",
    })
  })

  it("counts the unlikely matches as the open campaigns' unreviewed minus the queue", () => {
    const home: HomeData = makeHome({ ready_for_review: { total: 4, items: [] } })
    // 5 + 2 with no stage in the two open campaigns, both listed.
    expect(unlikelyWaiting(home, makeStats({ active: 2, unreviewed: 40 }))).toBe(3)
    // More open campaigns than Home lists: the workspace's count.
    expect(unlikelyWaiting(home, makeStats({ total: 12, active: 12, unreviewed: 40 }))).toBe(36)
    expect(unlikelyWaiting(makeHome({ ready_for_review: { total: 9, items: [] } }), makeStats())).toBe(0)
  })
})

describe("the pipeline", () => {
  const campaigns = [
    makeCampaign({ id: "a", title: "Alpha", counts: { ...makeCampaign().counts, by_stage: stages({ phone_call: 1 }) } }),
    makeCampaign({ id: "b", title: "Beta", counts: { ...makeCampaign().counts, by_stage: stages({ phone_call: 3 }) } }),
    makeCampaign({ id: "c", title: "Gamma", counts: { ...makeCampaign().counts, by_stage: stages({ screened: 2 }) } }),
  ]

  it("sums the open campaigns' stages", () => {
    expect(sumStages(campaigns)).toEqual(stages({ phone_call: 4, screened: 2 }))
  })

  it("breaks a stage down by campaign, most first, each linking to its Candidates tab filtered to it", () => {
    expect(stageBreakdown(campaigns, "phone_call").map(({ campaign, count }) => [campaign.title, count])).toEqual([
      ["Beta", 3],
      ["Alpha", 1],
    ])
    expect(stageHref("b", "phone_call")).toBe("/campaigns/b?stage=phone_call")
    expect(stageHref("b", "rejected_manual")).toBe("/campaigns/b?stage=rejected_manual")
    // There is no filter for "no stage yet": New leads to the tab as it is.
    expect(stageHref("b", "unreviewed")).toBe("/campaigns/b")
  })

  it("stands in for the workspace counts from Home's own campaigns", () => {
    const stats = statsFromHome(makeHome())
    expect(stats.campaigns).toEqual({ total: 2, active: 2, closed: 0, archived: 0 })
    expect(stats.applications.by_stage.unreviewed).toBe(7)
    expect(stats.applications.total).toBe(12)
  })
})

describe("getting started", () => {
  it("is the focal point until there is a campaign with resumes, then a side block, then gone", () => {
    expect(onboardingPlace({ client: true, campaign: false, resume: false, teammate: true })).toBe("main")
    expect(onboardingPlace({ client: true, campaign: true, resume: false, teammate: false })).toBe("main")
    expect(onboardingPlace({ client: true, campaign: true, resume: true, teammate: false })).toBe("side")
    expect(onboardingPlace({ client: true, campaign: true, resume: true, teammate: true })).toBeNull()
  })

  it("counts the steps done and picks the next one, never uploading before a campaign exists", () => {
    const fresh = { client: true, campaign: false, resume: false, teammate: false }
    expect(stepsDone(fresh)).toBe(1)
    expect(nextStep(fresh)).toBe("campaign")
    expect(nextStep({ client: false, campaign: false, resume: false, teammate: false })).toBe("client")
    expect(nextStep({ client: true, campaign: true, resume: true, teammate: false })).toBe("teammate")
    expect(nextStep({ client: true, campaign: true, resume: true, teammate: true })).toBeNull()
  })
})
