import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import axe from "axe-core"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import type { Schema } from "@/lib/api/client"
import { HIDDEN, makeAssessment, makeIntegrity, requirement } from "@/test/assessments"
import { meAs } from "@/test/auth"
import { clearUnsavedDrafts } from "@/lib/use-autosave"

import { CandidatesTab } from "./candidates-tab"
import { makeApplication } from "./fixtures"
import { CAMPAIGN_ID, installDomPolyfills, installFakeApi, renderWithProviders } from "./test-utils"

/*
 * The review panel's evidence (E7-05, EPIC-07 §4.2, §7.3): each verdict with
 * its quote, why a score is low, older and outdated scores with Rescore, and
 * the resume's integrity flags with Dismiss.
 */

const { toast } = vi.hoisted(() => ({ toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() } }))
vi.mock("sonner", () => ({ toast }))

beforeEach(() => {
  installDomPolyfills()
  toast.success.mockClear()
})
afterEach(() => clearUnsavedDrafts())

const ada = makeApplication(0, {
  campaign_id: CAMPAIGN_ID,
  person: { id: "p-ada", name: "Ada Lovelace", email: "ada@example.com", current_role: null, identity_hidden: false },
  score: 72,
  category: "moderate_match",
  summary: "Ada builds payment systems.",
  pipeline_stage: null,
})

const panel = () => screen.getByRole("dialog")

async function openAda(details: NonNullable<Parameters<typeof installFakeApi>[0]>["details"], me?: Schema<"Me">) {
  const api = installFakeApi({ applications: [ada], details })
  renderWithProviders(<CandidatesTab campaignId={CAMPAIGN_ID} />, { searchParams: `?open=${ada.id}`, me })
  await within(await screen.findByRole("dialog")).findByRole("heading", { name: "Ada Lovelace" })
  return api
}

/** The verdict rows of a requirement list: its direct items. */
function verdicts(name: string) {
  const list = within(panel()).getByRole("list", { name })
  return [...list.querySelectorAll(":scope > li")] as HTMLElement[]
}

describe("a score from verdicts", () => {
  it("shows each requirement's verdict with its quote, or why there is none", async () => {
    await openAda({ [ada.id]: { assessment: makeAssessment() } })
    const view = within(panel())

    const score = await view.findByRole("region", { name: "Score" })
    expect(score.textContent).toContain("72Possible match")
    expect(score.textContent).toContain("Scored against version 2 of the requirements · gemini-3.5-flash-lite")
    expect(score.textContent).toContain("Ada builds payment systems.")

    expect(view.getByRole("heading", { name: "Must-haves · 2 of 3 with evidence" })).toBeTruthy()
    const musts = verdicts("Must-haves")
    expect(musts.map((row) => row.dataset.verdict)).toEqual(["met", "partial", "missing"])
    expect(musts[0].textContent).toBe("Go: metBuilt payment APIs in Go serving 2M requests a dayExperience · Ledgerly")
    expect(musts[0].querySelector("q")?.textContent).toBe("Built payment APIs in Go serving 2M requests a day")
    expect(musts[1].textContent).toContain("PostgreSQL: partly met")
    expect(musts[2].textContent).toBe("Payments: missingNo mention found.")

    const nices = verdicts("Nice-to-haves")
    expect(nices.map((row) => row.textContent)).toEqual([
      "Kafka: metEvent pipeline on KafkaProject · Fraud alerts",
      "Kubernetes: no evidenceNo evidence: the model's quote wasn't in the resume.",
    ])
    expect(view.getByRole("region", { name: "Experience" }).textContent).toBe("Experience6 years (3+ asked)")
    // A possible match is not explained as low; the older breakdown is gone.
    expect(view.queryByRole("region", { name: "Why it scored low" })).toBeNull()
    expect(view.queryByRole("region", { name: "How the score adds up" })).toBeNull()
    expect(view.queryByText(/Older score/)).toBeNull()
  })

  it("leads an unlikely or low match with its missing, then unproven, must-haves", async () => {
    const assessment = makeAssessment({
      score: 31,
      category: "weak_match",
      requirements: [
        requirement("m1", "Go", "unverified"),
        requirement("m2", "Payments", "missing"),
        requirement("m3", "PostgreSQL", "met", [{ quote: "Ran Postgres", label: "Skills", section: "skills" }]),
      ],
    })
    await openAda({ [ada.id]: { assessment } })
    const why = await within(panel()).findByRole("region", { name: "Why it scored low" })
    expect(
      within(why)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["Paymentsnot found in the resume", "Goclaimed without a quote from the resume"])
    // It comes before the must-haves.
    const order = [...panel().querySelectorAll("section[aria-label]")].map((s) => s.getAttribute("aria-label"))
    expect(order.indexOf("Why it scored low")).toBeLessThan(order.indexOf("Must-haves · 1 of 3 with evidence"))
  })

  it("says a low score with every must-have shown is held down by the rest", async () => {
    const assessment = makeAssessment({
      score: 20,
      category: "low_match",
      requirements: [requirement("m1", "Go", "partial", [{ quote: "Some Go", label: "Skills", section: "skills" }])],
    })
    await openAda({ [ada.id]: { assessment } })
    const why = await within(panel()).findByRole("region", { name: "Why it scored low" })
    expect(why.textContent).toContain("Every must-have has evidence.")
  })

  it("says when there are no must-haves to judge, or the experience isn't stated", async () => {
    const assessment = makeAssessment({ requirements: [], years_of_experience: null, min_years: 4 })
    await openAda({ [ada.id]: { assessment } })
    const view = within(panel())
    expect(await view.findByText("No must-haves to judge.")).toBeTruthy()
    expect(view.queryByRole("region", { name: "Nice-to-haves" })).toBeNull()
    expect(view.getByRole("region", { name: "Experience" }).textContent).toBe("ExperienceNot stated (4+ asked)")
  })

  it("offers Rescore for a score against earlier requirements, and shows the new score when it lands", async () => {
    const api = await openAda({ [ada.id]: { assessment: makeAssessment({ stale: true }) } })
    const view = within(panel())
    const notice = (await view.findByText("Scored against earlier requirements.")).closest(
      "[data-slot='rescore-notice']",
    )!
    fireEvent.click(within(notice as HTMLElement).getByRole("button", { name: "Rescore" }))

    await waitFor(() => expect(api.callsTo("POST", /^\/applications\/[^/]+\/rescore$/)).toHaveLength(1))
    expect(toast.success).toHaveBeenCalledWith("Rescoring. The new score shows here in a moment.")
    expect(await within(notice as HTMLElement).findByRole("button", { name: "Rescoring…" })).toBeTruthy()

    // The task finishes: the detail, read again, has the new assessment.
    api.setDetail(ada.id, { assessment: makeAssessment({ id: "assessment-2", score: 88, category: "strong_match" }) })
    await waitFor(() => expect(view.getByRole("region", { name: "Score" }).textContent).toContain("88Strong match"), {
      timeout: 5_000,
    })
    expect(view.queryByText("Scored against earlier requirements.")).toBeNull()
  }, 15_000)
})

describe("an older score", () => {
  it("keeps its breakdown, says it has no evidence and offers Rescore", async () => {
    const older = { ...ada, score_breakdown: { skills_match: 30 } as unknown as typeof ada.score_breakdown }
    installFakeApi({ applications: [older] })
    renderWithProviders(<CandidatesTab campaignId={CAMPAIGN_ID} />, { searchParams: `?open=${ada.id}` })
    const view = within(await screen.findByRole("dialog"))
    const notice = (await view.findByText("Older score: no evidence.")).closest("[data-slot='rescore-notice']")!
    expect(within(notice as HTMLElement).getByRole("button", { name: "Rescore" })).toBeTruthy()
    expect(view.getByRole("region", { name: "How the score adds up" }).textContent).toContain("Skills30 / 40")
    expect(view.getByRole("region", { name: "Score" }).textContent).toContain("72Possible match")
  })

  it("offers no Rescore to a viewer", async () => {
    await openAda({ [ada.id]: { assessment: makeAssessment({ stale: true }) } }, meAs("viewer"))
    const view = within(panel())
    expect(await view.findByText("Scored against earlier requirements.")).toBeTruthy()
    expect(view.queryByRole("button", { name: "Rescore" })).toBeNull()
  })
})

describe("integrity flags", () => {
  it("shows what was hidden or aimed at the AI above the score, and dismisses with a note", async () => {
    const api = await openAda({ [ada.id]: { assessment: makeAssessment(), integrity: makeIntegrity() } })
    const view = within(panel())
    const flags = await view.findByRole("region", { name: "Integrity" })
    expect(flags.textContent).toContain("Flagged for a look")
    expect(flags.textContent).toContain("A flag doesn't change the score or the stage.")
    const kinds = [...flags.querySelectorAll("[data-flag]")]
    expect(kinds.map((kind) => kind.getAttribute("data-flag"))).toEqual(["hidden_text", "instructions"])
    expect(kinds[0].textContent).toBe(`Hidden text removed${HIDDEN}Page 1`)
    expect(kinds[1].textContent).toBe(`Instructions aimed at the AI${HIDDEN}Page 1 · hidden in the PDF`)
    // Above the score.
    const order = [...panel().querySelectorAll("section[aria-label]")].map((s) => s.getAttribute("aria-label"))
    expect(order.indexOf("Integrity")).toBeLessThan(order.indexOf("Score"))

    fireEvent.click(within(flags).getByRole("button", { name: "Dismiss" }))
    fireEvent.change(within(flags).getByRole("textbox", { name: "Note (optional)" }), {
      target: { value: "  The footer of a template.  " },
    })
    fireEvent.click(within(flags).getByRole("button", { name: "Dismiss flags" }))

    await waitFor(() => expect(api.callsTo("POST", /\/integrity\/dismiss$/)).toHaveLength(1))
    expect(api.callsTo("POST", /\/integrity\/dismiss$/)[0].body).toEqual({ note: "The footer of a template." })
    // Dismissed flags stay, collapsed.
    const collapsed = await waitFor(() => {
      const found = panel().querySelector("details[data-slot='integrity']")
      expect(found).not.toBeNull()
      return found as HTMLDetailsElement
    })
    expect(collapsed.open).toBe(false)
    expect(collapsed.querySelector("summary")?.textContent).toBe("Integrity flags dismissed")
    expect(collapsed.textContent).toContain(HIDDEN)
    expect(view.queryByRole("region", { name: "Integrity" })).toBeNull()
    expect(toast.success).toHaveBeenCalledWith("Flags dismissed")
  })

  it("dismisses without a note, and cancelling sends nothing", async () => {
    const api = await openAda({ [ada.id]: { integrity: makeIntegrity() } })
    const flags = await within(panel()).findByRole("region", { name: "Integrity" })
    fireEvent.click(within(flags).getByRole("button", { name: "Dismiss" }))
    fireEvent.click(within(flags).getByRole("button", { name: "Cancel" }))
    expect(within(flags).queryByRole("textbox")).toBeNull()
    expect(api.callsTo("POST", /\/integrity\/dismiss$/)).toHaveLength(0)

    fireEvent.click(within(flags).getByRole("button", { name: "Dismiss" }))
    fireEvent.click(within(flags).getByRole("button", { name: "Dismiss flags" }))
    await waitFor(() => expect(api.callsTo("POST", /\/integrity\/dismiss$/)[0]?.body).toEqual({ note: null }))
  })

  it("lets a viewer read the flags but not dismiss them", async () => {
    await openAda({ [ada.id]: { integrity: makeIntegrity() } }, meAs("viewer"))
    const flags = await within(panel()).findByRole("region", { name: "Integrity" })
    expect(within(flags).queryByRole("button", { name: "Dismiss" })).toBeNull()
  })

  it("says quietly that a scan couldn't be checked, and shows nothing for a clean resume", async () => {
    await openAda({
      [ada.id]: { integrity: makeIntegrity({ checked: false, reason: "scanned", flags: [], hidden_text: null }) },
    })
    expect(
      await within(panel()).findByText("Not checked for hidden text: the resume is a scan, read by OCR."),
    ).toBeTruthy()
    expect(within(panel()).queryByRole("region", { name: "Integrity" })).toBeNull()
  })

  it("shows nothing for a resume checked clean", async () => {
    await openAda({
      [ada.id]: { assessment: makeAssessment(), integrity: makeIntegrity({ flags: [], hidden_text: null }) },
    })
    await within(panel()).findByRole("region", { name: "Score" })
    expect(panel().querySelector("[data-slot='integrity']")).toBeNull()
    expect(within(panel()).queryByText(/Not checked/)).toBeNull()
  })
})

/**
 * axe on the rendered panel: no serious or critical violations. Colour contrast
 * needs a real layout, so jsdom leaves it to the e2e's checks (`checkScreen`).
 */
async function seriousViolations(node: Element): Promise<string[]> {
  const results = await axe.run(node, { rules: { "color-contrast": { enabled: false } } })
  return results.violations
    .filter((violation) => violation.impact === "serious" || violation.impact === "critical")
    .map((violation) => `${violation.id}: ${violation.nodes.map((n) => n.target.join(" ")).join(", ")}`)
}

describe("accessibility (axe)", () => {
  it("finds nothing serious in verdicts, a stale note, why it scored low and open flags", async () => {
    const assessment = makeAssessment({ score: 31, category: "weak_match", stale: true })
    await openAda({ [ada.id]: { assessment, integrity: makeIntegrity() } })
    await within(panel()).findByRole("region", { name: "Why it scored low" })
    fireEvent.click(within(panel()).getByRole("button", { name: "Dismiss" }))
    expect(await seriousViolations(panel())).toEqual([])
  })

  it("finds nothing serious in dismissed flags and an older score", async () => {
    await openAda({ [ada.id]: { integrity: makeIntegrity({ dismissed: true }) } })
    await within(panel()).findByText("Older score: no evidence.")
    expect(await seriousViolations(panel())).toEqual([])
  })
})
