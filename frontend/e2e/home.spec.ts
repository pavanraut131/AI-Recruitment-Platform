import { expect, test, type Page, type TestInfo } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { EXTRACTED_SKILLS, newRunId } from "./support/hero-data"
import { textPdf } from "./support/resume-pdf"
import { apiSession, STATE, USERS } from "./support/users"

/*
 * Home v2 (docs/specs/HOME-v2.md §5, H2) in its three states: busy (the
 * Default agency's seed, a review queue that grows while you look at it),
 * empty queue (every strong and possible match has had a first look, so the
 * queue says what is next) and a fresh agency (Getting started leads). Each
 * state gets axe in light and dark (`checkScreen`) at desktop width and at
 * 390 px, where the page must not scroll sideways.
 *
 * Order matters for Northbank: the fresh-agency test needs it without
 * campaigns (a fresh stack), and the empty-queue test then gives it one.
 */

const PHONE = { width: 390, height: 844 }
const DESKTOP = { width: 1440, height: 900 }

function home(page: Page) {
  return {
    queue: page.getByRole("region", { name: "Ready for review" }),
    campaigns: page.getByRole("region", { name: "Open campaigns" }),
    gettingStarted: page.getByRole("region", { name: /^(Get .+ ready|Getting started)$/ }),
  }
}

async function openHome(page: Page): Promise<void> {
  await page.goto("/")
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
}

/** axe in both themes at desktop width, then again at 390 px with no horizontal scroll. */
async function checkHome(page: Page, testInfo: TestInfo, name: string): Promise<void> {
  await checkScreen(page, testInfo, name)
  await page.setViewportSize(PHONE)
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  const width = await page.evaluate(() => document.documentElement.scrollWidth)
  expect(width, "Home scrolls sideways at 390 px").toBeLessThanOrEqual(PHONE.width)
  await checkScreen(page, testInfo, `${name}-390`)
  await page.setViewportSize(DESKTOP)
}

/** A resume that scores 100 against EXTRACTED_SKILLS (hero-data.ts has the rules): a strong match. */
function strongResume(runId: string, name: string) {
  const email = `${name.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`
  return {
    name: `${name.toLowerCase().replace(/\s+/g, "-")}-${runId}.pdf`,
    mimeType: "application/pdf",
    buffer: textPdf([
      name,
      email,
      "Staff Software Engineer",
      "9 years of experience building APIs with Python, FastAPI, PostgreSQL, Docker and AWS.",
      "B.Tech in Computer Science",
      "Project: Billing platform on AWS with Python and PostgreSQL",
      "Project: Search service with FastAPI and Docker",
      "Project: Data pipeline in Python",
    ]),
  }
}

/** A resume that scores 40 (2 of 5 skills): an unlikely match, which the queue does not list. */
function weakResume(runId: string, name: string) {
  return {
    name: `${name.toLowerCase().replace(/\s+/g, "-")}-${runId}.pdf`,
    mimeType: "application/pdf",
    buffer: textPdf([
      name,
      `${name.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`,
      "Junior Data Analyst",
      "2 years of experience with Python, PostgreSQL and spreadsheet reporting.",
      "Bachelor of Commerce",
    ]),
  }
}

/** Creates an active campaign through the API as `email`; returns its title. */
async function createCampaign(email: string, title: string): Promise<string> {
  const { api, csrfToken } = await apiSession(email)
  const created = await api.post("campaigns", {
    data: { title, role: "Senior Python Engineer", required_skills: EXTRACTED_SKILLS },
    headers: { "X-CSRF-Token": csrfToken },
  })
  expect(created.status(), await created.text()).toBe(201)
  await api.dispose()
  return title
}

test.describe("Northbank, from fresh to a first upload", () => {
  test.use({ storageState: STATE.northbankAdmin })

  test("a fresh agency: Getting started leads Home", async ({ page }, testInfo) => {
    const { api } = await apiSession(USERS.northbankOwner)
    const campaigns = (await (await api.get("campaigns?page_size=1")).json()) as { items: unknown[] }
    await api.dispose()
    test.skip(campaigns.items.length > 0, "Northbank already has campaigns (a kept stack): it is not fresh")

    await openHome(page)
    await expect(page.getByText("Four steps to your first ranked shortlist").first()).toBeVisible()
    const steps = home(page).gettingStarted
    await expect(steps.getByRole("heading", { name: "Get Northbank Talent ready" })).toBeVisible()
    // The seed gives Northbank its General client and teammates: two of four done.
    await expect(steps).toContainText("2 of 4 done")
    await expect(steps.getByRole("link", { name: "Create campaign" })).toBeVisible()
    // Nothing to upload to yet.
    await expect(steps.getByRole("button", { name: "Upload resumes" })).toBeDisabled()
    // The header's New campaign gives way to the step.
    await expect(page.getByRole("main").getByRole("link", { name: "New campaign" })).toHaveCount(0)
    await expect(home(page).queue).toContainText("Strong and possible matches show up here")
    await checkHome(page, testInfo, "home-01-fresh")
  })

  test("an empty queue: Home says what is next", async ({ page }, testInfo) => {
    const runId = newRunId()
    const title = await createCampaign(USERS.northbankOwner, `E2E ${runId} Home empty queue`)

    await openHome(page)
    // Upload from the campaign's card on Home: an unlikely match, which the queue does not list.
    const card = home(page).campaigns.getByRole("listitem").filter({ hasText: title })
    await expect(card.getByRole("link", { name: title })).toBeVisible()
    await card.getByLabel(`PDF resumes for ${title}`).setInputFiles(weakResume(runId, "Ivo Petrov"))
    await expect(page.getByText(`Uploading 1 resume to ${title}`)).toBeVisible()

    // Home polls while resumes are processing; the card then counts the applicant.
    await expect(card).toContainText("1 applicant", { timeout: 60_000 })
    await expect(card).toContainText("1 new")
    const processing = page.getByRole("group", { name: "Processing" })
    await expect(processing).toContainText("All uploads processed", { timeout: 60_000 })

    const queue = home(page).queue
    await expect(queue).toContainText("Every strong and possible match has had a first look. Here is what is next.")
    const unlikely = queue.getByRole("listitem").filter({ hasText: /unlikely match(es)? (hasn't|haven't) had a first look/ })
    await expect(unlikely).toBeVisible()
    // Getting started moves aside once there is a campaign with a resume.
    await expect(page.getByRole("heading", { name: "Get Northbank Talent ready" })).toHaveCount(0)
    await checkHome(page, testInfo, "home-02-empty-queue")

    // The next step links to the campaign's unlikely and low matches.
    await unlikely.getByRole("link").click()
    await expect(page).toHaveURL(/\/campaigns\/[0-9a-f-]{36}\?cat=weak,low$/)
  })
})

test("a busy agency: the queue grows live, Shortlist and Undo, the pipeline by campaign", async ({ page }, testInfo) => {
  const runId = newRunId()
  // The fake reads a name only without digits, so the run id goes in the campaign's title instead.
  const person = "Lena Okafor"
  const title = await createCampaign(USERS.recruiter, `E2E ${runId} Home busy`)

  await openHome(page)
  const { queue, campaigns } = home(page)
  await expect(queue.getByRole("listitem").first()).toBeVisible()
  await expect(page.getByRole("region", { name: "Pipeline" })).toBeVisible()
  await expect(page.getByText(/waiting for a first look/)).toBeVisible()
  await checkHome(page, testInfo, "home-03-busy")

  await test.step("a strong match scored while Home is open waits behind the pill", async () => {
    const card = campaigns.getByRole("listitem").filter({ hasText: title })
    await card.getByLabel(`PDF resumes for ${title}`).setInputFiles(strongResume(runId, person))
    const pill = queue.getByRole("button", { name: "1 new match, show" })
    await expect(pill).toBeVisible({ timeout: 60_000 })
    await expect(queue.getByRole("listitem").filter({ hasText: title })).toHaveCount(0)
    await pill.click()
    const row = queue.getByRole("listitem").filter({ hasText: title })
    await expect(row).toContainText("New")
    await expect(row).toContainText("100")
    await expect(row.getByRole("link", { name: person })).toBeVisible()
    await checkScreen(page, testInfo, "home-04-busy-new-match")
  })

  await test.step("Shortlist moves them to Screened, and Undo brings them back", async () => {
    const row = queue.getByRole("listitem").filter({ hasText: title })
    await row.getByRole("button", { name: "Shortlist", exact: true }).click()
    await expect(page.getByText(`${person} is shortlisted (Screened)`)).toBeVisible()
    await expect(row).toHaveCount(0)
    await page.getByRole("button", { name: "Undo" }).click()
    await expect(page.getByText(`${person} is back in Ready for review`)).toBeVisible()
    await expect(queue.getByRole("listitem").filter({ hasText: title })).toBeVisible()
  })

  await test.step("the keyboard: J/K move, S opens Move stage, Not a fit (with a reason) leaves the queue", async () => {
    const row = queue.getByRole("listitem").filter({ hasText: title })
    await row.getByRole("link", { name: person }).focus()
    await expect(row).toHaveAttribute("data-active", "true")
    await page.keyboard.press("j")
    await expect(row).not.toHaveAttribute("data-active", "true")
    await page.keyboard.press("k")
    await expect(row).toHaveAttribute("data-active", "true")
    await page.keyboard.press("s")
    // No axe while it is open: the modal menu hides the rest of the page (aria-hidden),
    // which axe reports; the other specs close their menus before checking too.
    const menu = page.getByRole("menu", { name: "Move stage" })
    await expect(menu).toBeVisible()
    await menu.getByRole("menuitem", { name: "Not a fit" }).click()
    // "Not a fit" needs a reason first (E7-06): the row stays until it is given.
    const form = page.getByRole("dialog", { name: `Not a fit: ${person}` })
    await form.getByRole("radio", { name: "Overqualified" }).click()
    await form.getByRole("button", { name: "Mark not a fit" }).click()
    await expect(page.getByText(`${person} is marked not a fit`)).toBeVisible()
    await expect(queue.getByRole("listitem").filter({ hasText: title })).toHaveCount(0)
  })

  await test.step("the pipeline breaks a stage down by campaign, linking to its candidates", async () => {
    const pipeline = page.getByRole("region", { name: "Pipeline" })
    await pipeline.getByRole("button", { name: /not a fit$/ }).click()
    const detail = pipeline.getByRole("region", { name: "Not a fit by campaign" })
    const link = detail.getByRole("link", { name: new RegExp(title) })
    await expect(link).toContainText("1")
    await link.click()
    await expect(page).toHaveURL(/\/campaigns\/[0-9a-f-]{36}\?stage=rejected_manual$/)
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible()
  })
})
