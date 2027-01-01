import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import axe from "axe-core"
import { beforeEach, describe, expect, it, vi } from "vitest"

import { giveNotAFitReason } from "@/test/not-a-fit"

import { CandidatesTab } from "./candidates-tab"
import { makeApplication } from "./fixtures"
import { CAMPAIGN_ID, installDomPolyfills, installFakeApi, renderWithProviders } from "./test-utils"

/*
 * People decide (E7-06, spec EPIC-07 §4.4, §9.2, §9.3): "Not a fit" asks for
 * a reason first, from the panel, the stage select and the bulk bar; a
 * person's category is kept next to the AI's and marked as theirs.
 */

const { toast } = vi.hoisted(() => ({
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}))
vi.mock("sonner", () => ({ toast }))

beforeEach(() => {
  installDomPolyfills()
  toast.success.mockClear()
})

const ada = makeApplication(0, {
  campaign_id: CAMPAIGN_ID,
  person: { id: "p-ada", name: "Ada Lovelace", email: "ada@example.com", current_role: null, identity_hidden: false },
  score: 40,
  category: "weak_match",
  ai_category: "weak_match",
  pipeline_stage: "screened",
})
const alan = makeApplication(1, {
  campaign_id: CAMPAIGN_ID,
  person: { id: "p-alan", name: "Alan Turing", email: "alan@example.com", current_role: null, identity_hidden: false },
  score: 88,
  category: "strong_match",
  ai_category: "strong_match",
  pipeline_stage: null,
})

function renderTab(searchParams = "") {
  return renderWithProviders(<CandidatesTab campaignId={CAMPAIGN_ID} />, { searchParams })
}

const panel = () => screen.getByRole("dialog", { name: "Ada Lovelace" })
const form = () => screen.getByRole("dialog", { name: /^Not a fit: / })
const table = () => document.querySelector<HTMLElement>("[data-slot='candidates-table']")!
const rowOf = (name: string) => within(table()).getByText(name).closest("tr")!
const stageOf = (name: string) => rowOf(name).querySelector("td[data-column='stage']")?.textContent

async function openAda() {
  renderTab(`?open=${ada.id}`)
  await within(await screen.findByRole("dialog")).findByRole("heading", { name: "Ada Lovelace" })
}

async function choose(label: string, option: string) {
  fireEvent.keyDown(within(panel()).getByRole("combobox", { name: label }), { key: "Enter" })
  fireEvent.click(within(await screen.findByRole("listbox")).getByRole("option", { name: option }))
}

describe('"Not a fit" asks for a reason', () => {
  it("from the panel: nothing is saved until a reason is given, and Cancel saves nothing", async () => {
    const api = installFakeApi({ applications: [ada, alan] })
    await openAda()

    fireEvent.click(within(panel()).getByRole("button", { name: "Not a fit" }))
    expect(within(form()).getAllByRole("radio")).toHaveLength(7)
    fireEvent.click(within(form()).getByRole("button", { name: "Mark not a fit" }))
    expect(within(form()).getByText("Choose a reason.")).toBeTruthy()

    fireEvent.click(within(form()).getByRole("button", { name: "Cancel" }))
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /^Not a fit: / })).toBeNull())
    expect(api.callsTo("PATCH", /^\/applications\//)).toHaveLength(0)
    expect(stageOf("Ada Lovelace")).toBe("Screened")
  })

  it('names the missing must-haves from the brief, with a note; "Other" needs a note', async () => {
    const api = installFakeApi({ applications: [ada, alan] })
    await openAda()
    fireEvent.click(within(panel()).getByRole("button", { name: "Not a fit" }))

    fireEvent.click(within(form()).getByRole("radio", { name: "Other" }))
    expect(within(form()).getByRole("textbox", { name: "Note (required)" })).toBeTruthy()
    fireEvent.click(within(form()).getByRole("button", { name: "Mark not a fit" }))
    expect(within(form()).getByText('Add a note for "Other".')).toBeTruthy()

    fireEvent.click(within(form()).getByRole("radio", { name: "Missing a must-have" }))
    fireEvent.click(await within(form()).findByRole("checkbox", { name: "PostgreSQL" }))
    fireEvent.change(within(form()).getByRole("textbox", { name: "Note (optional)" }), {
      target: { value: "  Only MySQL.  " },
    })
    fireEvent.click(within(form()).getByRole("button", { name: "Mark not a fit" }))

    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Not a fit"))
    expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({
      pipeline_stage: "rejected_manual",
      rejection: { reason: "missing_must_have", must_haves: ["m2"], note: "Only MySQL." },
    })
    expect(toast.success).toHaveBeenCalledWith("Ada Lovelace marked not a fit", expect.anything())
  })

  it("from the stage select: the stage stays until the reason is given", async () => {
    const api = installFakeApi({ applications: [ada, alan] })
    await openAda()

    await choose("Stage", "Not a fit")
    expect(form()).toBeTruthy()
    fireEvent.click(within(form()).getByRole("button", { name: "Cancel" }))
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /^Not a fit: / })).toBeNull())
    expect(api.callsTo("PATCH", /^\/applications\//)).toHaveLength(0)

    await choose("Stage", "Not a fit")
    await giveNotAFitReason("Pay expectations")
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Not a fit"))
    expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({
      pipeline_stage: "rejected_manual",
      rejection: { reason: "pay_expectations", must_haves: [] },
    })
  })

  it("from the bulk bar: one reason for the whole selection", async () => {
    const api = installFakeApi({ applications: [ada, alan] })
    renderTab()
    await screen.findByText("Ada Lovelace")
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Ada Lovelace" }))
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Alan Turing" }))

    fireEvent.click(screen.getByRole("button", { name: "Not a fit" }))
    expect(screen.getByRole("dialog", { name: "Not a fit: 2 candidates" })).toBeTruthy()
    await giveNotAFitReason("Client said no", { note: "Fintech only" })

    await waitFor(() => expect(stageOf("Alan Turing")).toBe("Not a fit"))
    expect(api.callsTo("POST", /\/bulk$/)[0].body).toEqual({
      action: "reject",
      ids: [ada.id, alan.id],
      rejection: { reason: "client_declined", must_haves: [], note: "Fintech only" },
    })
  })

  it("has no serious accessibility violations", async () => {
    installFakeApi({ applications: [ada, alan] })
    await openAda()
    fireEvent.click(within(panel()).getByRole("button", { name: "Not a fit" }))
    fireEvent.click(within(form()).getByRole("radio", { name: "Missing a must-have" }))
    await within(form()).findByRole("checkbox", { name: "React" })

    const results = await axe.run(form(), { rules: { "color-contrast": { enabled: false } } })
    const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([])
  })
})

describe("a person's category", () => {
  it("is set over the AI's, marked as a person's, and choosing the AI's again goes back to it", async () => {
    const api = installFakeApi({ applications: [ada, alan] })
    await openAda()

    await choose("Category", "Strong match")
    await waitFor(() =>
      expect(rowOf("Ada Lovelace").querySelector("[data-by-person]")?.textContent).toContain(
        "A person's call; the AI said Unlikely match",
      ),
    )
    expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({ category: "strong_match" })
    expect(within(rowOf("Ada Lovelace")).getByText("Strong match")).toBeTruthy()

    // The AI's is marked in the list; choosing it clears the person's.
    fireEvent.keyDown(within(panel()).getByRole("combobox", { name: "Category" }), { key: "Enter" })
    const option = within(await screen.findByRole("listbox")).getByRole("option", { name: /Unlikely match/ })
    expect(option.textContent).toContain("the AI's")
    fireEvent.click(option)

    await waitFor(() => expect(rowOf("Ada Lovelace").querySelector("[data-by-person]")).toBeNull())
    expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({ category: null })
    expect(within(rowOf("Ada Lovelace")).getByText("Unlikely match")).toBeTruthy()
  })
})
