import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react"
import axe from "axe-core"
import type { UrlUpdateEvent } from "nuqs/adapters/testing"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { API_V2_BASE_URL } from "@/lib/api/base-url"
import type { Schema } from "@/lib/api/client"
import { meAs } from "@/test/auth"

import { clearUnsavedDrafts } from "@/lib/use-autosave"
import { makePerson, makePersonApplication } from "@/test/people"
import { giveNotAFitReason } from "@/test/not-a-fit"

import { CandidatesTab } from "./candidates-tab"
import { makeApplication } from "./fixtures"
import type { Application } from "./model"
import {
  CAMPAIGN_ID,
  deferred,
  installDomPolyfills,
  installFakeApi,
  json,
  problem,
  renderWithProviders,
} from "./test-utils"

const { toast } = vi.hoisted(() => ({
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}))
vi.mock("sonner", () => ({ toast }))

beforeEach(() => {
  installDomPolyfills()
  toast.success.mockClear()
  toast.warning.mockClear()
  toast.error.mockClear()
})
afterEach(() => {
  clearUnsavedDrafts()
})

// Autosave waits 800 ms after the last key press, so these tests run on real
// timers with waits longer than that, and get their own timeout.
const AUTOSAVE_TEST_TIMEOUT_MS = 15_000
const SAVE_WAIT = { timeout: 4_000 }

const ADA_PERSON_ID = "aaaaaaaa-0000-4000-8000-000000000001"
const OTHER_CAMPAIGN_ID = "22222222-2222-4222-8222-222222222222"

const ada = makeApplication(0, {
  campaign_id: CAMPAIGN_ID,
  person: { id: ADA_PERSON_ID, name: "Ada Lovelace", email: "ada@example.com", current_role: null, identity_hidden: false },
  score: 82,
  category: "strong_match",
  score_breakdown: {
    skills_match: 32,
    experience_match: 25,
    project_relevance: 12,
    education_bonus: 8,
    communication_quality: 5,
  } as unknown as Application["score_breakdown"],
  summary: "Ada builds analytical engines.",
  recommendation: "Proceed to technical interview",
  strengths: ["Deep React knowledge", "Ships tested code"],
  weaknesses: ["No Kubernetes"],
  missing_skills: ["Kubernetes"],
  skills: ["React", "TypeScript", "PostgreSQL"],
  years_of_experience: 6,
  pipeline_stage: "screened",
  notes: "Called on Monday.",
})
const grace = makeApplication(1, {
  campaign_id: CAMPAIGN_ID,
  person: { id: "p-grace", name: "Grace Hopper", email: "grace@example.com", current_role: null, identity_hidden: false },
  score: 70,
  category: "moderate_match",
  pipeline_stage: null,
  notes: null,
})
const adaPerson = makePerson({
  id: ADA_PERSON_ID,
  profile: {
    ...makePerson().profile,
    work_experience: [
      { title: "Lead engineer", company: "Analytical Engines Ltd", duration: "2021 to now", description: "Built the mill." },
      { role: "Engineer", company: "Babbage & Co" },
      { company: "Third place, not shown" },
    ],
  },
  applications: [
    makePersonApplication("app-elsewhere", { id: OTHER_CAMPAIGN_ID, title: "Data platform lead" }, {
      score: 64,
      category: "moderate_match",
      pipeline_stage: "technical",
    }),
    makePersonApplication(ada.id, { id: CAMPAIGN_ID, title: "Senior frontend engineer" }),
  ],
})

function renderTab(searchParams = `?open=${ada.id}`, me?: Schema<"Me">) {
  const onUrlUpdate = vi.fn<(event: UrlUpdateEvent) => void>()
  const result = renderWithProviders(<CandidatesTab campaignId={CAMPAIGN_ID} />, { searchParams, onUrlUpdate, me })
  return { ...result, onUrlUpdate }
}

const panel = () => screen.getByRole("dialog")
const table = () => document.querySelector<HTMLElement>("[data-slot='candidates-table']")!
const stageOf = (name: string) =>
  within(table()).getByText(name).closest("tr")?.querySelector("td[data-column='stage']")?.textContent
const notesField = () => within(panel()).getByRole("textbox", { name: "Notes" })
const notesStatus = () => within(panel()).getByRole("status")

async function openPanel(searchParams?: string, me?: Schema<"Me">) {
  renderTab(searchParams, me)
  await within(await screen.findByRole("dialog")).findByRole("heading", { name: "Ada Lovelace" })
}

/** Pick a stage from the panel's selector (Radix Select, opened from the keyboard). */
async function chooseStage(label: string) {
  const trigger = within(panel()).getByRole("combobox", { name: "Stage" })
  fireEvent.keyDown(trigger, { key: "Enter" })
  const listbox = await screen.findByRole("listbox")
  fireEvent.click(within(listbox).getByRole("option", { name: label }))
}

describe("ReviewPanel: content", () => {
  it("shows contact, the decision, the score, must-haves, breakdown, experience and notes", async () => {
    installFakeApi({ applications: [ada, grace], people: [adaPerson], requiredSkills: ["React", "Kubernetes"] })
    await openPanel()
    const view = within(panel())

    expect(view.getByRole("link", { name: /ada@example.com/ }).getAttribute("href")).toBe("mailto:ada@example.com")
    // The current role (the latest work entry) under the name, and again in Recent experience.
    expect(await view.findAllByText("Lead engineer at Analytical Engines Ltd")).toHaveLength(2)
    expect(view.getByRole("link", { name: /Open full profile/ }).getAttribute("href")).toBe(
      `/people/${ADA_PERSON_ID}?application=${ada.id}`,
    )
    // Screened: the next stage is Phone screen.
    expect(view.getByRole("button", { name: "Move to phone screen" })).toBeTruthy()
    expect(view.getByRole("button", { name: "Not a fit" })).toBeTruthy()

    const score = view.getByRole("region", { name: "Score" })
    expect(score.textContent).toContain("82Strong match")
    // The recommendation, then the summary, as one paragraph.
    expect(within(score).getByText(/analytical engines/).textContent).toBe(
      "Proceed to technical interview. Ada builds analytical engines.",
    )

    const musts = within(view.getByRole("region", { name: "Must-haves" })).getAllByRole("listitem")
    expect(musts.map((chip) => [chip.textContent, chip.dataset.has])).toEqual([
      ["React (has it)", "true"],
      ["Kubernetes (missing)", undefined],
    ])

    const breakdown = view.getByRole("region", { name: "How the score adds up" })
    const parts = breakdown.querySelectorAll("[data-slot='score-part']")
    expect([...parts].map((part) => part.textContent)).toEqual([
      "Skills32 / 40",
      "Experience25 / 30",
      "Relevant projects12 / 15",
      "Education8 / 10",
      "Resume quality5 / 5",
    ])
    // Bars are as wide as the share of the part's maximum (a CSS variable, no other inline style).
    const bar = parts[0].querySelector<HTMLElement>("[data-slot='score-bar']")
    expect(bar?.style.getPropertyValue("--bar")).toBe("80%")

    // The two latest roles, read defensively (`title` or `role`).
    const experience = within(view.getByRole("region", { name: "Recent experience" })).getAllByRole("listitem")
    expect(experience.map((item) => item.textContent)).toEqual([
      "Lead engineer at Analytical Engines Ltd2021 to now · Built the mill.",
      "Engineer at Babbage & Co",
    ])
    expect((notesField() as HTMLTextAreaElement).value).toBe("Called on Monday.")
  })

  it("moves to the next stage, or marks not a fit, with an undo", async () => {
    const api = installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()

    fireEvent.click(within(panel()).getByRole("button", { name: "Move to phone screen" }))
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Phone screen"))
    expect(api.callsTo("PATCH", /^\/applications\//)[0].body).toEqual({ pipeline_stage: "phone_call" })
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Ada Lovelace moved to Phone screen", expect.anything()),
    )
    // The next step follows the new stage.
    expect(within(panel()).getByRole("button", { name: "Move to technical" })).toBeTruthy()

    // Undo puts the previous stage back.
    const undo = toast.success.mock.calls[0][1] as { action: { onClick: () => void } }
    act(() => undo.action.onClick())
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Screened"))

    fireEvent.click(within(panel()).getByRole("button", { name: "Not a fit" }))
    await giveNotAFitReason()
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Not a fit"))
    expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({
      pipeline_stage: "rejected_manual",
      rejection: { reason: "not_enough_experience", must_haves: [] },
    })
    expect(await within(panel()).findByText(/Marked not a fit/)).toBeTruthy()
    expect(within(panel()).queryByRole("button", { name: "Not a fit" })).toBeNull()
  })

  it("lists the Person's other applications, linking into their campaigns", async () => {
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    const also = within(panel()).getByRole("region", { name: "Also applied to" })
    const link = await within(also).findByRole("link", { name: "Data platform lead" })
    expect(link.getAttribute("href")).toBe(`/campaigns/${OTHER_CAMPAIGN_ID}?open=app-elsewhere`)
    expect(also.textContent).toContain("Technical")
    // This application is not listed as "another" one.
    expect(within(also).queryByRole("link", { name: "Senior frontend engineer" })).toBeNull()
  })

  it("says when the other applications could not be loaded", async () => {
    installFakeApi({ applications: [ada, grace], people: [] })
    await openPanel()
    const also = within(panel()).getByRole("region", { name: "Also applied to" })
    expect(await within(also).findByText("Could not load their other applications.")).toBeTruthy()
    expect(within(also).getByRole("button", { name: "Retry" })).toBeTruthy()
  })

  it("explains an unscored application instead of an empty breakdown", async () => {
    const pending = { ...ada, score: null, category: null, score_breakdown: null, summary: null, recommendation: null }
    installFakeApi({ applications: [pending], people: [makePerson({ id: ADA_PERSON_ID })] })
    await openPanel()
    expect(within(panel()).getByText(/Not scored yet/)).toBeTruthy()
    expect(within(panel()).queryByRole("region", { name: "How the score adds up" })).toBeNull()
    expect(await within(panel()).findByText("No other applications.")).toBeTruthy()
  })

  it("shows not found for an unknown or another campaign's application, and errors with a retry", async () => {
    const foreign = { ...ada, id: "foreign-app", campaign_id: OTHER_CAMPAIGN_ID }
    let failures = 1
    installFakeApi({
      applications: [grace],
      override: ({ method, path }) => {
        if (method === "GET" && path === "/applications/foreign-app") return json(foreign)
        if (method === "GET" && path === "/applications/flaky" && failures-- > 0) {
          return problem(400, "Bad Request", "The server is having a moment")
        }
        if (method === "GET" && path === "/applications/flaky") return json({ ...ada, id: "flaky" })
        return undefined
      },
    })
    const first = renderTab("?open=missing-app")
    expect(await within(await screen.findByRole("dialog")).findByText("Candidate not found")).toBeTruthy()
    first.unmount()

    const second = renderTab("?open=foreign-app")
    expect(await within(await screen.findByRole("dialog")).findByText("Candidate not found")).toBeTruthy()
    second.unmount()

    renderTab("?open=flaky")
    const dialog = await screen.findByRole("dialog")
    expect(await within(dialog).findByText(/Could not load the candidate/)).toBeTruthy()
    fireEvent.click(within(dialog).getByRole("button", { name: "Retry" }))
    expect(await within(dialog).findByRole("heading", { name: "Ada Lovelace" })).toBeTruthy()
  })
})

describe("ReviewPanel: stage", () => {
  it("moves the candidate optimistically: the panel and the table row change at once", async () => {
    const response = deferred<Response>()
    const api = installFakeApi({
      applications: [ada, grace],
      people: [adaPerson],
      override: ({ method }) => (method === "PATCH" ? response.promise : undefined),
    })
    await openPanel()
    expect(stageOf("Ada Lovelace")).toBe("Screened")

    await chooseStage("Offer")
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Offer"))
    expect(within(panel()).getByRole("combobox", { name: "Stage" }).textContent).toContain("Offer")
    const patch = api.callsTo("PATCH", /^\/applications\//)
    expect(patch).toHaveLength(1)
    expect(patch[0].path).toBe(`/applications/${ada.id}`)
    expect(patch[0].body).toEqual({ pipeline_stage: "offer" })

    api.store[0] = { ...api.store[0], pipeline_stage: "offer" }
    response.resolve(json(api.store[0]))
    await waitFor(() => expect(api.callsTo("GET", /^\/campaigns\/[^/]+\/applications$/).length).toBeGreaterThan(1))
    expect(stageOf("Ada Lovelace")).toBe("Offer")
    expect(toast.error).not.toHaveBeenCalled()
  })

  it("can move a candidate back to new (no stage)", async () => {
    const api = installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    await chooseStage("New")
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("New"))
    expect(api.callsTo("PATCH", /^\/applications\//)[0].body).toEqual({ pipeline_stage: null })
  })

  it("rolls the panel and the row back when the change fails", async () => {
    const response = deferred<Response>()
    // Refetches after the failure never answer: the old stage must come from the rollback.
    const never = new Promise<Response>(() => {})
    let failed = false
    installFakeApi({
      applications: [ada, grace],
      people: [adaPerson],
      override: ({ method }) => {
        if (method === "PATCH") {
          failed = true
          return response.promise
        }
        return failed ? never : undefined
      },
    })
    await openPanel()
    await chooseStage("Hired")
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Hired"))

    response.resolve(problem(409, "Conflict", "The application changed meanwhile"))
    await waitFor(() => expect(stageOf("Ada Lovelace")).toBe("Screened"))
    expect(within(panel()).getByRole("combobox", { name: "Stage" }).textContent).toContain("Screened")
    expect(toast.error).toHaveBeenCalledWith("Conflict", expect.objectContaining({ description: "The application changed meanwhile" }))
  })

  it("focuses the stage selector with S, but not while typing", async () => {
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    const trigger = within(panel()).getByRole("combobox", { name: "Stage" })

    fireEvent.keyDown(notesField(), { key: "s" })
    expect(document.activeElement).not.toBe(trigger)
    fireEvent.keyDown(document.body, { key: "s", metaKey: true })
    expect(document.activeElement).not.toBe(trigger)

    fireEvent.keyDown(document.body, { key: "s" })
    expect(document.activeElement).toBe(trigger)
    // A second S does not pick "Screened" by typeahead: letters on the closed selector are ignored.
    fireEvent.keyDown(trigger, { key: "s" })
    expect(screen.queryByRole("listbox")).toBeNull()
  })
})

describe("ReviewPanel: notes autosave", () => {
  it(
    "shows Saving… while typing, saves after a pause and shows Saved",
    async () => {
      const api = installFakeApi({ applications: [ada, grace], people: [adaPerson] })
      await openPanel()
      expect(notesStatus().textContent).toBe("Saves as you type")

      fireEvent.change(notesField(), { target: { value: "Called on Monday. Strong" } })
      fireEvent.change(notesField(), { target: { value: "Called on Monday. Strong yes." } })
      expect(notesStatus().textContent).toBe("Saving…")
      // Debounced: nothing is sent while typing.
      expect(api.callsTo("PATCH", /^\/applications\//)).toHaveLength(0)

      await waitFor(() => expect(notesStatus().textContent).toBe("Saved"), SAVE_WAIT)
      const patches = api.callsTo("PATCH", /^\/applications\//)
      expect(patches).toHaveLength(1)
      expect(patches[0].body).toEqual({ notes: "Called on Monday. Strong yes." })
    },
    AUTOSAVE_TEST_TIMEOUT_MS,
  )

  it(
    "keeps the text on error, shows the problem, and retries",
    async () => {
      let fail = true
      const api = installFakeApi({
        applications: [ada, grace],
        people: [adaPerson],
        override: ({ method }) => (method === "PATCH" && fail ? problem(503, "Service Unavailable", "Database is down") : undefined),
      })
      await openPanel()
      fireEvent.change(notesField(), { target: { value: "Offer next week" } })

      await waitFor(() => expect(notesStatus().textContent).toBe("Not saved: Database is down"), SAVE_WAIT)
      expect((notesField() as HTMLTextAreaElement).value).toBe("Offer next week")
      expect(notesField().getAttribute("aria-invalid")).toBe("true")

      fail = false
      fireEvent.click(within(panel()).getByRole("button", { name: "Retry" }))
      await waitFor(() => expect(notesStatus().textContent).toBe("Saved"), SAVE_WAIT)
      expect(api.callsTo("PATCH", /^\/applications\//).at(-1)?.body).toEqual({ notes: "Offer next week" })
    },
    AUTOSAVE_TEST_TIMEOUT_MS,
  )

  it(
    "saves pending notes at once when switching candidates, then shows the next one's",
    async () => {
      const api = installFakeApi({ applications: [ada, grace], people: [adaPerson] })
      await openPanel()
      fireEvent.change(notesField(), { target: { value: "Switching away" } })

      fireEvent.click(within(table()).getByText("Grace Hopper"))
      await within(panel()).findByRole("heading", { name: "Grace Hopper" })
      // Flushed on switch, without waiting for the pause.
      await waitFor(() => expect(api.callsTo("PATCH", /^\/applications\//)).toHaveLength(1))
      expect(api.callsTo("PATCH", /^\/applications\//)[0].path).toBe(`/applications/${ada.id}`)
      expect((notesField() as HTMLTextAreaElement).value).toBe("")

      // Back to Ada: the saved notes are there (from the cache the save updated).
      fireEvent.click(within(table()).getByText("Ada Lovelace"))
      await within(panel()).findByRole("heading", { name: "Ada Lovelace" })
      expect((notesField() as HTMLTextAreaElement).value).toBe("Switching away")
    },
    AUTOSAVE_TEST_TIMEOUT_MS,
  )

  it(
    "saves on close; a failed last save toasts and keeps the text for next time",
    async () => {
      let fail = true
      installFakeApi({
        applications: [ada, grace],
        people: [adaPerson],
        override: ({ method }) => (method === "PATCH" && fail ? problem(503, "Service Unavailable") : undefined),
      })
      await openPanel()
      fireEvent.change(notesField(), { target: { value: "Do not lose me" } })
      fireEvent.click(within(panel()).getByRole("button", { name: "Close" }))
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Notes not saved", expect.anything()))

      // Reopened: the kept text is back and saved again.
      fail = false
      act(() => {
        fireEvent.click(within(table()).getByText("Ada Lovelace"))
      })
      await within(await screen.findByRole("dialog")).findByRole("heading", { name: "Ada Lovelace" })
      expect((notesField() as HTMLTextAreaElement).value).toBe("Do not lose me")
      await waitFor(() => expect(notesStatus().textContent).toBe("Saved"), SAVE_WAIT)
    },
    AUTOSAVE_TEST_TIMEOUT_MS,
  )
})

describe("ReviewPanel: a viewer reads, and changes nothing (E2-10)", () => {
  it("shows the stage and the notes as text, with no decision buttons, stage selector or S shortcut", async () => {
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel(undefined, meAs("viewer"))
    const view = within(panel())

    expect(view.getByRole("link", { name: /Open full profile/ })).toBeTruthy()
    expect(view.queryByRole("button", { name: "Move to phone screen" })).toBeNull()
    expect(view.queryByRole("button", { name: "Not a fit" })).toBeNull()
    expect(view.queryByRole("combobox", { name: "Stage" })).toBeNull()
    expect(view.getByText("Screened")).toBeTruthy()
    expect(view.queryByRole("textbox", { name: "Notes" })).toBeNull()
    expect(view.getByRole("group", { name: "Notes" }).textContent).toContain("Called on Monday.")
    expect(panel().textContent).not.toContain("stage ·")
  })
})

describe("ReviewPanel: the resume PDF (R3)", () => {
  /** A window as wide as `wide` says, and a browser whose `pdfViewerEnabled` is `viewer` (undefined: not reported). */
  function screenOf({ wide, viewer }: { wide: boolean; viewer?: boolean }) {
    vi.stubGlobal(
      "matchMedia",
      vi.fn((query: string) => ({ matches: wide, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    )
    // jsdom has no `pdfViewerEnabled`.
    if (viewer !== undefined) Object.defineProperty(navigator, "pdfViewerEnabled", { configurable: true, get: () => viewer })
  }
  afterEach(() => {
    vi.unstubAllGlobals()
    Reflect.deleteProperty(navigator, "pdfViewerEnabled")
  })

  const pdfUrl = (application: Application) => `${API_V2_BASE_URL}/resumes/${application.resume_id}/pdf`

  async function openResumeTab() {
    const tab = within(panel()).getByRole("tab", { name: "Resume" })
    fireEvent.mouseDown(tab, { button: 0 })
    await waitFor(() => expect(within(panel()).getByRole("tab", { name: "Resume", selected: true })).toBeTruthy())
    return within(within(panel()).getByRole("tabpanel", { name: "Resume" }))
  }

  it("opens on the review, and shows the scored resume's PDF in the Resume tab with links to open and save it", async () => {
    screenOf({ wide: true })
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    expect(within(panel()).getByRole("tab", { name: "Review", selected: true })).toBeTruthy()
    // Nothing is fetched or embedded until the tab is chosen.
    expect(panel().querySelector("object")).toBeNull()

    const tab = await openResumeTab()
    const pdf = tab.getByLabelText("Resume of Ada Lovelace (PDF)")
    expect(pdf.tagName).toBe("OBJECT")
    expect(pdf.getAttribute("type")).toBe("application/pdf")
    expect(pdf.getAttribute("data")).toBe(`${pdfUrl(ada)}#view=FitH`)
    // The fallback, for a browser that can't show it after all.
    expect(pdf.textContent).toContain("Open it in a new tab or download it")

    const open = tab.getByRole("link", { name: "Open in new tab" })
    expect(open.getAttribute("href")).toBe(pdfUrl(ada))
    expect(open.getAttribute("target")).toBe("_blank")
    expect(open.getAttribute("rel")).toBe("noopener")
    const download = tab.getByRole("link", { name: "Download PDF" })
    expect(download.getAttribute("href")).toBe(`${pdfUrl(ada)}?download=true`)
    expect(download.hasAttribute("download")).toBe(true)
    // S is the stage's shortcut on the review only.
    expect(panel().textContent).not.toContain("stage ·")
  })

  it("keeps the Resume tab while moving to another candidate, and the review as it was when going back", async () => {
    screenOf({ wide: true })
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    await openResumeTab()

    fireEvent.click(within(table()).getByText("Grace Hopper"))
    await within(panel()).findByRole("heading", { name: "Grace Hopper" })
    expect(within(panel()).getByRole("tab", { name: "Resume", selected: true })).toBeTruthy()
    expect(within(panel()).getByLabelText("Resume of Grace Hopper (PDF)").getAttribute("data")).toBe(
      `${pdfUrl(grace)}#view=FitH`,
    )

    fireEvent.mouseDown(within(panel()).getByRole("tab", { name: "Review" }), { button: 0 })
    await waitFor(() => expect(panel().querySelector("object")).toBeNull())
    expect(within(panel()).getByRole("combobox", { name: "Stage" })).toBeTruthy()
  })

  it("offers links instead of an embedded PDF at phone width, or where the browser has no PDF viewer", async () => {
    screenOf({ wide: false })
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    let tab = await openResumeTab()
    expect(panel().querySelector("object")).toBeNull()
    expect(tab.getByText("Open the resume in a new tab to read it, or download it.")).toBeTruthy()
    expect(tab.getByRole("link", { name: "Open in new tab" }).getAttribute("href")).toBe(pdfUrl(ada))
    expect(tab.getByRole("link", { name: "Download PDF" })).toBeTruthy()

    cleanup()
    screenOf({ wide: true, viewer: false })
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel()
    tab = await openResumeTab()
    expect(panel().querySelector("object")).toBeNull()
    expect(tab.getByRole("link", { name: "Open in new tab" })).toBeTruthy()
  })

  it("is there for a viewer too (workspace:read)", async () => {
    screenOf({ wide: true })
    installFakeApi({ applications: [ada, grace], people: [adaPerson] })
    await openPanel(undefined, meAs("viewer"))
    const tab = await openResumeTab()
    expect(tab.getByLabelText("Resume of Ada Lovelace (PDF)")).toBeTruthy()
  })
})

describe("ReviewPanel: blind review (E7-08)", () => {
  const hidden = {
    ...ada,
    person: { id: ADA_PERSON_ID, name: "Candidate 4F2A", email: null, current_role: "Lead engineer", identity_hidden: true },
  }

  function installBlind() {
    const fake = installFakeApi({
      applications: [hidden, grace],
      people: [adaPerson],
      override: (call) => {
        if (call.method !== "POST" || call.path !== `/applications/${ada.id}/reveal`) return undefined
        // As the server does: the application with who it is, from now on.
        fake.store[0] = { ...fake.store[0], person: ada.person }
        return json({ ...fake.store[0], assessment: null, integrity: null })
      },
    })
    return fake
  }

  async function openHidden(me?: Schema<"Me">) {
    renderTab(undefined, me)
    await within(await screen.findByRole("dialog")).findByRole("heading", { name: "Candidate 4F2A" })
  }

  it("shows a label with no email, Person link, profile or resume file", async () => {
    const fake = installBlind()
    await openHidden()
    const view = within(panel())

    expect(view.getByRole("note", { name: "Blind review" })).toBeTruthy()
    expect(view.getByText("Blind review: who this is stays hidden")).toBeTruthy()
    expect(view.getByText("Lead engineer")).toBeTruthy() // the role stays: it says what they do, not who
    expect(view.queryByRole("link", { name: /Open full profile/ })).toBeNull()
    expect(view.queryByText(/Also applied to/)).toBeNull()
    expect(fake.callsTo("GET", /^\/people\//)).toEqual([]) // their Person isn't loaded
    expect(document.body.textContent).not.toContain("Ada Lovelace")

    fireEvent.mouseDown(view.getByRole("tab", { name: "Resume" }))
    fireEvent.click(view.getByRole("tab", { name: "Resume" }))
    expect(await view.findByText(/The resume file stays hidden in blind review/)).toBeTruthy()
    expect(fake.callsTo("GET", /\/pdf$/)).toEqual([])
  })

  it("Show identity reveals the candidate to you", async () => {
    const fake = installBlind()
    await openHidden()

    fireEvent.click(within(panel()).getByRole("button", { name: "Show identity" }))

    expect(await within(panel()).findByRole("heading", { name: "Ada Lovelace" })).toBeTruthy()
    expect(fake.callsTo("POST", /\/reveal$/)).toHaveLength(1)
    expect(within(panel()).queryByRole("note", { name: "Blind review" })).toBeNull()
    expect(within(panel()).getByRole("link", { name: /Open full profile/ })).toBeTruthy()
    expect(within(table()).getByText("Ada Lovelace")).toBeTruthy() // the table was fetched again
  })

  it("finds nothing serious for axe in the blind panel", async () => {
    installBlind()
    await openHidden()
    // Colour contrast needs a real layout: the e2e's checks have it.
    const results = await axe.run(panel(), { rules: { "color-contrast": { enabled: false } } })
    const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical")
    expect(serious.map((v) => v.id)).toEqual([])
  })

  it("offers a viewer no Show identity", async () => {
    installBlind()
    await openHidden(meAs("viewer"))
    expect(within(panel()).getByRole("note", { name: "Blind review" })).toBeTruthy()
    expect(within(panel()).queryByRole("button", { name: "Show identity" })).toBeNull()
  })
})
