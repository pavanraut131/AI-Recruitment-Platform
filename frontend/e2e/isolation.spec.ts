import { expect, test, type Page } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { API_URL, apiSession, STATE, USERS } from "./support/users"

/*
 * Tenant isolation in the browser (EPIC-02 §11.4, E2-11). Agency A is the
 * seeded Default agency (campaigns with candidates, People); agency B is
 * Northbank Talent, whose admin starts signed in (saved by the setup
 * project). B's lists show none of A's campaigns or People, and A's URLs (a
 * campaign, a candidate, a Person) are B's not-found pages: not an error,
 * and nothing of A in any answer the API gave B's browser.
 *
 * A's data is the seed's, read through the API as A's owner (nothing is
 * created, so the specs after this one see the Default agency as before).
 * The API's own isolation (row-level security, the 404 sweep over every
 * operation) is proven in the backend suite (tests/tenancy). Client scoping
 * inside one agency is in team.spec (a recruiter limited to one client).
 */
test.use({ storageState: STATE.northbankAdmin })

/** A seeded campaign of agency A with candidates, one of its applications, and that application's Person. */
type AgencyA = {
  campaignId: string
  campaignTitle: string
  applicationId: string
  personId: string
  personName: string
  personEmail: string
}

type Paged<T> = { items: T[] }
type Campaign = { id: string; title: string; counts: { applications: number } }
type Application = { id: string; person: { id: string; name: string | null; email: string | null } }

async function readAgencyA(): Promise<AgencyA> {
  const { api } = await apiSession(USERS.defaultOwner)
  const campaigns = (await (await api.get("campaigns?page_size=100")).json()) as Paged<Campaign>
  const campaign = campaigns.items.find((each) => each.counts.applications > 0)
  expect(campaign, "a seeded campaign of the Default agency with candidates").toBeTruthy()
  const applications = (await (
    await api.get(`campaigns/${campaign!.id}/applications?page_size=1`)
  ).json()) as Paged<Application>
  const [application] = applications.items
  expect(application?.person.name, "a seeded candidate with a name").toBeTruthy()
  await api.dispose()
  return {
    campaignId: campaign!.id,
    campaignTitle: campaign!.title,
    applicationId: application.id,
    personId: application.person.id,
    personName: application.person.name!,
    personEmail: application.person.email ?? application.person.name!,
  }
}

/** Every JSON answer the API gives this page from now on, for the leak check at the end. */
function recordApiAnswers(page: Page): () => Promise<string> {
  const bodies: Promise<string>[] = []
  page.on("response", (response) => {
    if (!response.url().startsWith(API_URL)) return
    if (!(response.headers()["content-type"] ?? "").includes("json")) return
    bodies.push(response.text().catch(() => ""))
  })
  return async () => (await Promise.all(bodies)).join("\n")
}

/** The not-found page: its heading, no error, and none of A's names on it. */
async function expectNotFound(page: Page, heading: string, a: AgencyA): Promise<void> {
  await expect(page.getByRole("heading", { name: heading })).toBeVisible()
  // An error ("Could not load …", a 500) is an alert in <main>; Next's route announcer is outside it.
  await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0)
  await expect(page.getByText(a.campaignTitle)).toHaveCount(0)
  await expect(page.getByText(a.personName)).toHaveCount(0)
}

test("agency B sees none of agency A's campaigns or People, and A's URLs are not found", async ({
  page,
}, testInfo) => {
  const a = await readAgencyA()
  const answers = recordApiAnswers(page)

  await test.step("B's campaign list and Home: no campaign of A, listed or searched for", async () => {
    await page.goto("/campaigns")
    await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
    await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
    await expect(page.getByText(a.campaignTitle)).toHaveCount(0)

    await page.goto(`/campaigns?q=${encodeURIComponent(a.campaignTitle)}`)
    await expect(page.getByRole("heading", { name: "No campaigns match" })).toBeVisible()

    await page.goto("/")
    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
    await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
    await expect(page.getByText(a.campaignTitle)).toHaveCount(0)
  })

  await test.step("B's talent pool: no Person of A", async () => {
    await page.goto(`/talent?q=${encodeURIComponent(a.personEmail)}`)
    await expect(page.getByRole("heading", { level: 1, name: "Talent" })).toBeVisible()
    await expect(page.getByRole("heading", { name: /^No (one matches|people yet)$/ })).toBeVisible()
    await expect(page.getByText(a.personName)).toHaveCount(0)
  })

  await test.step("A's campaign URL is B's not-found page", async () => {
    await page.goto(`/campaigns/${a.campaignId}`)
    await expectNotFound(page, "Campaign not found", a)
    await checkScreen(page, testInfo, "isolation-01-campaign-not-found")
    // With one of its candidates open in the review panel: the same.
    await page.goto(`/campaigns/${a.campaignId}?open=${a.applicationId}`)
    await expectNotFound(page, "Campaign not found", a)
  })

  await test.step("A's candidate and Person URLs are not found either", async () => {
    // The old candidate link (an application's id): it stays put, it does not forward to A's campaign.
    await page.goto(`/candidates/${a.applicationId}`)
    await expectNotFound(page, "Candidate not found", a)
    await expect(page).toHaveURL(new RegExp(`/candidates/${a.applicationId}$`))
    await checkScreen(page, testInfo, "isolation-02-candidate-not-found")

    await page.goto(`/people/${a.personId}?application=${a.applicationId}`)
    await expectNotFound(page, "Person not found", a)
    await checkScreen(page, testInfo, "isolation-03-person-not-found")
  })

  await test.step("nothing of A in any answer the API gave B's browser", async () => {
    const seen = await answers()
    expect(seen).toContain("Campaign not found")
    for (const [what, value] of Object.entries({
      "A's campaign id": a.campaignId,
      "A's campaign title": a.campaignTitle,
      "A's application id": a.applicationId,
      "A's Person id": a.personId,
      "A's Person": a.personName,
      "A's Person's email": a.personEmail,
    })) {
      expect(seen.includes(value), `${what} (${value}) in an API answer to B`).toBe(false)
    }
  })
})
