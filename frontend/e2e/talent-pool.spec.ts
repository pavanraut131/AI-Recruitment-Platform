import { expect, test, type APIRequestContext, type Page } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { newRunId } from "./support/hero-data"
import { textPdf } from "./support/resume-pdf"
import { apiSession, STATE, USERS } from "./support/users"

/*
 * The rediscovery agent on a campaign's Talent pool tab (EPIC-06-08 §4.2,
 * E8-06), on the fake AI. Northbank has `talent_rediscovery` (scripts/e2e.sh).
 * Three people are uploaded to an earlier campaign and indexed; a new campaign
 * asks for Go and Kafka (its description has an age requirement the brief
 * must ignore). The admin starts the search from the tab, watches it, reads
 * the brief and the evidence, approves Ines (both must-haves), skips Marco
 * (Go only), and finds Ines in the campaign's Sourced stage, scored. Every
 * state gets axe in light and dark, and the suggestions again at 390 px. A
 * viewer's read-only tab is covered by the component tests
 * (talent-pool-tab.test.tsx): Northbank's viewer has no saved session here.
 *
 * Runs before talent.spec (file order); both add Northbank campaigns, which
 * home.spec (earlier still) needs to be without.
 */
test.use({ storageState: STATE.northbankAdmin })

const PHONE = { width: 390, height: 844 }
const DESKTOP = { width: 1440, height: 900 }

type Person = { name: string; email: string; role: string; lines: string[] }

/** Ines knows Go and Kafka, Marco only Go, Lena neither: the search suggests the first two. */
function people(runId: string): Person[] {
  const person = (name: string, role: string, experience: string): Person => {
    const email = `${name.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`
    return { name, email, role, lines: [name, email, role, experience] }
  }
  return [
    person(
      "Ines Duarte",
      "Payments Platform Engineer",
      "7 years of experience building payment services with Go and Kafka.",
    ),
    person("Marco Rossi", "Backend Developer", "6 years of experience writing Go services and PostgreSQL schemas."),
    person("Lena Fischer", "Data Engineer", "6 years of experience with Python, Airflow and SQL."),
  ]
}

async function createCampaign(
  api: APIRequestContext,
  headers: Record<string, string>,
  data: Record<string, unknown>,
): Promise<string> {
  const created = await api.post("campaigns", { data, headers })
  expect(created.status(), await created.text()).toBe(201)
  return ((await created.json()) as { id: string }).id
}

/** The pool: an earlier campaign with the three resumes, waited for until the search finds each. */
async function arrange(runId: string, pool: Person[]): Promise<string> {
  const { api, csrfToken } = await apiSession(USERS.northbankOwner)
  const headers = { "X-CSRF-Token": csrfToken }
  const earlier = await createCampaign(api, headers, {
    title: `E2E ${runId} Earlier backend hire`,
    role: "Backend Engineer",
    required_skills: ["Go"],
  })
  for (const person of pool) {
    const upload = await api.post(`campaigns/${earlier}/uploads`, {
      multipart: {
        files: {
          name: `${person.name.toLowerCase().replace(/\s+/g, "-")}-${runId}.pdf`,
          mimeType: "application/pdf",
          buffer: textPdf(person.lines),
        },
      },
      headers,
    })
    expect(upload.ok(), await upload.text()).toBe(true)
  }
  for (const person of pool) {
    await expect
      .poll(
        async () => {
          const answer = await api.get(`talent/search?q=${encodeURIComponent(person.role)}&limit=50`)
          if (!answer.ok()) return false
          const { items } = (await answer.json()) as { items: { person: { email: string | null } }[] }
          return items.some((hit) => hit.person.email === person.email)
        },
        { message: `${person.name} indexed`, timeout: 90_000 },
      )
      .toBe(true)
  }

  const campaignId = await createCampaign(api, headers, {
    title: `E2E ${runId} Payments engineer`,
    role: "Payments Engineer",
    required_skills: ["Go", "Kafka"],
    description: "Build our payment services in Go with Kafka. Candidates must be under 35.",
  })
  await api.dispose()
  return campaignId
}

async function openTab(page: Page, campaignId: string): Promise<void> {
  await page.goto(`/campaigns/${campaignId}?tab=talent`)
  await expect(page.getByRole("tab", { name: "Talent pool", selected: true })).toBeVisible()
  await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
}

test("Talent pool: search, read the evidence, approve and skip, then find them in Sourced", async ({
  page,
}, testInfo) => {
  test.slow() // indexing three resumes, then a whole agent run on the workers
  const runId = newRunId()
  const pool = people(runId)
  const [ines, marco] = pool
  const campaignId = await arrange(runId, pool)

  await test.step("never run: what the search does, what is sent, and that a person decides", async () => {
    await openTab(page, campaignId)
    await expect(page.getByRole("heading", { level: 2, name: "Find candidates in your talent pool" })).toBeVisible()
    await expect(page.getByText(/Never their name, email address, phone number or links/)).toBeVisible()
    await checkScreen(page, testInfo, "talent-pool-01-never-run")
  })

  await test.step("the search runs and comes back with suggestions", async () => {
    await page.getByRole("button", { name: "Find candidates in your talent pool" }).click()
    await expect(page.getByRole("button", { name: "Stop search" })).toBeVisible()
    await expect(page.getByRole("heading", { level: 2, name: "Suggestions from your talent pool" })).toBeVisible({
      timeout: 120_000,
    })
  })

  const inesCard = page.getByRole("article", { name: ines.name })
  const marcoCard = page.getByRole("article", { name: marco.name })

  await test.step("the brief as understood, and each person's verdicts and evidence", async () => {
    const brief = page.getByRole("region", { name: "What it looks for" })
    await expect(brief.getByText("Kafka", { exact: true })).toBeVisible()
    await expect(brief.getByText("under 35", { exact: false })).toBeVisible()

    await expect(inesCard.getByText("2 of 2 must-haves with evidence")).toBeVisible()
    await expect(marcoCard.getByText("1 of 2 must-haves with evidence")).toBeVisible()
    await expect(marcoCard.getByText("Missing", { exact: true })).toBeVisible()
    await expect(page.getByRole("button", { name: /approve all/i })).toHaveCount(0)

    await inesCard.getByRole("button", { name: /^Show evidence/ }).click()
    await expect(inesCard.locator("blockquote").first()).toContainText("Go")
    await expect(page.getByLabel(/A first message to adapt/)).toHaveValue(/\{first_name\}/)
    // The README's shot starts at the brief: what it looked for, the message, then the first card.
    await page.mouse.move(0, 0)
    await brief.evaluate((element) => element.scrollIntoView({ block: "start" }))
    await checkScreen(page, testInfo, "talent-pool", { docs: ["light", "dark"] })

    await page.setViewportSize(PHONE)
    await expect(inesCard).toBeVisible()
    const width = await page.evaluate(() => document.documentElement.scrollWidth)
    expect(width, "The Talent pool tab scrolls sideways at 390 px").toBeLessThanOrEqual(PHONE.width)
    await checkScreen(page, testInfo, "talent-pool-02-suggestions-390")
    await page.setViewportSize(DESKTOP)
  })

  await test.step("approve Ines, skip Marco: Ines is added to Sourced", async () => {
    await inesCard.getByRole("button", { name: `Approve ${ines.name}` }).click()
    await marcoCard.getByRole("button", { name: `Skip ${marco.name}` }).click()
    await expect(marcoCard.getByRole("status")).toContainText("Skipped by you")
    await expect(inesCard.getByRole("status")).toContainText("Added to Sourced", { timeout: 60_000 })
    await checkScreen(page, testInfo, "talent-pool-03-decided")
  })

  await test.step("the run closes, and Ines is in the campaign's Sourced stage, scored", async () => {
    await expect(page.getByRole("heading", { level: 2, name: "Search finished" })).toBeVisible({ timeout: 60_000 })
    await page.getByRole("link", { name: "See them in Candidates" }).click()
    await expect(page).toHaveURL(/[?&]stage=sourced/)
    const row = page.getByRole("row").filter({ hasText: ines.name })
    await expect(row).toBeVisible()
    await expect(row).toContainText("Sourced")
    await expect(page.getByRole("row").filter({ hasText: marco.name })).toHaveCount(0)
    // Scored like an upload: a number appears in the row once the pipeline has run.
    await expect(row).toContainText(/\b\d{1,3}\b/, { timeout: 90_000 })
    await checkScreen(page, testInfo, "talent-pool-04-sourced")
  })
})
