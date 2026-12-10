import { fireEvent, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"

import { installDomPolyfills } from "@/test/helpers"

import { CAMPAIGN_ID, campaignFixture, json, mockApi, renderWithProviders, statsFixture } from "../test-utils"
import { CampaignWorkspace } from "./campaign-workspace"

/*
 * The Insights tab and its charts (Recharts) load when the tab first opens,
 * not with the campaign page (R3 walkthrough: Lighthouse found them unused
 * on the Candidates tab). Its own file: the module registry is per file, so
 * "not loaded yet" holds only before any test here opens the tab.
 */
const { insightsLoaded } = vi.hoisted(() => ({ insightsLoaded: vi.fn() }))
vi.mock("../insights/insights-tab", async (importOriginal) => {
  insightsLoaded()
  return importOriginal()
})
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock("@/lib/query/use-campaign-events", () => ({ useCampaignEvents: vi.fn(() => "open") }))

beforeEach(() => installDomPolyfills())

describe("CampaignWorkspace's Insights tab", () => {
  it("is loaded when it is first opened, not with the page", async () => {
    mockApi({
      "GET /campaigns/{id}": () => json(campaignFixture()),
      "GET /campaigns/{id}/stats": () => json(statsFixture()),
    })
    renderWithProviders(
      <CampaignWorkspace campaignId={CAMPAIGN_ID} candidatesTab={<p>Candidates slot</p>} uploadsTab={<p>Uploads slot</p>} />,
    )
    expect(await screen.findByText("Candidates slot")).toBeTruthy()
    expect(insightsLoaded).not.toHaveBeenCalled()

    fireEvent.mouseDown(screen.getByRole("tab", { name: "Insights" }))
    expect(await screen.findByRole("heading", { name: "Score histogram" }, { timeout: 5_000 })).toBeTruthy()
    expect(insightsLoaded).toHaveBeenCalledTimes(1)
  })
})
