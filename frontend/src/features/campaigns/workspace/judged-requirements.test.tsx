import { fireEvent, screen, waitFor, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"

import { campaignBriefQuery, BRIEF_POLL_MS } from "../api"
import { meAs } from "@/test/auth"
import { installDomPolyfills } from "@/test/helpers"

import { briefFixture, CAMPAIGN_ID, json, mockApi, renderWithProviders } from "../test-utils"
import { JudgedRequirementsCard } from "./judged-requirements"

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

beforeEach(() => {
  installDomPolyfills()
})

function renderCard(me = meAs("owner")) {
  return renderWithProviders(<JudgedRequirementsCard campaignId={CAMPAIGN_ID} />, { me })
}

describe("JudgedRequirementsCard", () => {
  it("lists what candidates are judged on, what to check yourself and what is not used", async () => {
    mockApi({ "GET /campaigns/{id}/brief": () => json(briefFixture()) })
    renderCard()

    await screen.findByText("Go · PostgreSQL")
    expect(screen.getByRole("heading", { name: "What candidates are judged on" })).toBeTruthy()
    expect(screen.getByText(/Version 2 · updated/).textContent).toContain("2 minutes ago")
    const dl = screen.getByLabelText("Requirements")
    const pairs = Object.fromEntries(
      Array.from(dl.querySelectorAll("dt")).map((dt) => [dt.textContent, dt.nextElementSibling?.textContent]),
    )
    expect(pairs).toEqual({
      "Must-haves": "Go · PostgreSQL",
      "Nice-to-haves": "Kubernetes",
      Experience: "3+ years",
      "Check yourself": "Right to work in the UK",
      "Not used": "“Under 35” (age is a protected attribute)",
    })
    expect(screen.queryByRole("button")).toBeNull()
  })

  it("says it is reading, and checks again until it is read", async () => {
    mockApi({
      "GET /campaigns/{id}/brief": () => json(briefFixture({ status: "reading", version: null, updated_at: null })),
    })
    renderCard()

    expect((await screen.findByRole("status")).textContent).toBe("Reading the requirements…")
    const interval = campaignBriefQuery(CAMPAIGN_ID).refetchInterval as (query: {
      state: { data?: ReturnType<typeof briefFixture> }
    }) => number | false
    expect(interval({ state: { data: briefFixture({ status: "reading" }) } })).toBe(BRIEF_POLL_MS)
    expect(interval({ state: { data: briefFixture() } })).toBe(false)
  })

  it("shows the failure with Retry, which reads the requirements again", async () => {
    let posted = 0
    mockApi({
      "GET /campaigns/{id}/brief": () => json(briefFixture({ status: "failed", fallback: true })),
      "POST /campaigns/{id}/brief": () => {
        posted += 1
        return json(briefFixture({ status: "reading", fallback: true }), 202)
      },
    })
    renderCard()

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("Couldn’t read the requirements.")
    expect(alert.textContent).toContain("judged on the required skills alone")
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }))

    await waitFor(() => expect(posted).toBe(1))
    expect((await screen.findByRole("status")).textContent).toContain("Reading the new requirements")
  })

  it("offers a viewer no Retry", async () => {
    mockApi({ "GET /campaigns/{id}/brief": () => json(briefFixture({ status: "failed" })) })
    renderCard(meAs("viewer"))

    expect((await screen.findByRole("alert")).textContent).toContain("judged on the version below")
    expect(screen.queryByRole("button")).toBeNull()
  })

  it("offers to read the requirements of a campaign made before briefs", async () => {
    mockApi({
      "GET /campaigns/{id}/brief": () => json(briefFixture({ status: "none", version: null, updated_at: null })),
    })
    renderCard()

    expect(await screen.findByText("The requirements haven’t been read yet.")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Read the requirements" })).toBeTruthy()
    expect(screen.queryByLabelText("Requirements")).toBeNull()
  })
})
