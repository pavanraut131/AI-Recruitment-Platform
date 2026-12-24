import { expect, test, type Page } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { newRunId } from "./support/hero-data"
import { textPdf } from "./support/resume-pdf"
import { apiSession, STATE, USERS } from "./support/users"

/*
 * Talent search on the Talent page (EPIC-06-08 §4.1, E6-06). Northbank has the
 * `semantic_search` flag (scripts/e2e.sh turns it on; the Default agency keeps
 * the search on names, the hero flow's). The test uploads three resumes to a
 * new Northbank campaign, waits until the pipeline has indexed them (fake
 * embeddings), then searches the pool by skill on the page: the people come
 * back with the sections that matched and the query's words marked. "Search
 * by: Name or email" goes back to the name search. Every state gets axe in
 * light and dark, and the results again at 390 px, where the page must not
 * scroll sideways.
 *
 * Runs after home.spec (file order), which needs Northbank without campaigns.
 */
test.use({ storageState: STATE.northbankAdmin })

const PHONE = { width: 390, height: 844 }
const DESKTOP = { width: 1440, height: 900 }

type Person = { name: string; email: string; role: string; lines: string[] }

/** Three people the fake reads as a role, vocabulary skills and years; only Priya knows Kafka. */
function people(runId: string): Person[] {
  const person = (name: string, role: string, experience: string): Person => {
    const email = `${name.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`
    return { name, email, role, lines: [name, email, role, experience] }
  }
  return [
    person(
      "Priya Raman",
      "Payments Backend Engineer",
      "8 years of experience building payment ledgers with Go, Kafka and PostgreSQL.",
    ),
    person("Tomas Berg", "Frontend Developer", "5 years of experience with React and TypeScript."),
    person("Lena Fischer", "Data Engineer", "6 years of experience with Python, Airflow and SQL."),
  ]
}

type Hit = { person: { email: string | null } }

/** Uploads the resumes to a new Northbank campaign and waits until the search finds every one. */
async function arrangePool(runId: string, pool: Person[]): Promise<void> {
  const { api, csrfToken } = await apiSession(USERS.northbankOwner)
  const headers = { "X-CSRF-Token": csrfToken }
  const created = await api.post("campaigns", {
    data: { title: `E2E ${runId} Talent search`, role: "Backend Engineer", required_skills: ["Go", "Kafka"] },
    headers,
  })
  expect(created.status(), await created.text()).toBe(201)
  const { id: campaignId } = (await created.json()) as { id: string }

  for (const person of pool) {
    const upload = await api.post(`campaigns/${campaignId}/uploads`, {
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

  // Extraction, matching, then indexing (E6-03) run in the workers; the search is the check.
  for (const person of pool) {
    await expect
      .poll(
        async () => {
          // By the role line: the index holds no names (spec §6.1).
          const answer = await api.get(`talent/search?q=${encodeURIComponent(person.role)}&limit=50`)
          if (!answer.ok()) return false
          const { items } = (await answer.json()) as { items: Hit[] }
          return items.some((hit) => hit.person.email === person.email)
        },
        { message: `${person.name} indexed`, timeout: 90_000 },
      )
      .toBe(true)
  }
  await api.dispose()
}

async function openTalent(page: Page, query = ""): Promise<void> {
  await page.goto(query ? `/talent?${query}` : "/talent")
  await expect(page.getByRole("heading", { level: 1, name: "Talent" })).toBeVisible()
  await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
}

test("Talent searched by meaning: matched sections, highlights, and the name search", async ({ page }, testInfo) => {
  const runId = newRunId()
  const pool = people(runId)
  const [priya] = pool
  await arrangePool(runId, pool)

  await test.step("search by skill: the people with the sections that matched", async () => {
    await openTalent(page)
    const searchBy = page.getByRole("group", { name: "Search by" })
    await expect(searchBy.getByRole("button", { name: "Skills and experience" })).toHaveAttribute("aria-pressed", "true")

    await page.getByRole("searchbox", { name: "Search people by skills, role or experience" }).fill("Kafka payments")
    await expect(page).toHaveURL(/[?&]q=Kafka/)
    const results = page.getByRole("list", { name: "Best matches, best first" })
    await expect(results).toBeVisible()
    await expect(page.locator("[aria-busy='true']")).toHaveCount(0)

    const row = results.locator(":scope > li").filter({ hasText: priya.email })
    await expect(row.getByRole("link", { name: priya.name })).toBeVisible()
    await expect(row).toContainText("Payments Backend Engineer")
    const why = row.getByRole("list", { name: "Why they match" })
    await expect(why).toBeVisible()
    await expect(why.locator("mark").filter({ hasText: /^kafka$/i }).first()).toBeVisible()
    await checkScreen(page, testInfo, "talent-01-search")

    await page.setViewportSize(PHONE)
    await expect(results).toBeVisible()
    const width = await page.evaluate(() => document.documentElement.scrollWidth)
    expect(width, "Talent search scrolls sideways at 390 px").toBeLessThanOrEqual(PHONE.width)
    await checkScreen(page, testInfo, "talent-01-search-390")
    await page.setViewportSize(DESKTOP)

    await row.getByRole("link", { name: priya.name }).click()
    await expect(page).toHaveURL(/\/people\/[0-9a-f-]{36}$/)
    await expect(page.getByRole("heading", { level: 1, name: priya.name })).toBeVisible()
  })

  await test.step("an email keeps the name and contact search", async () => {
    await openTalent(page, `q=${encodeURIComponent(priya.email)}`)
    const rows = page.getByRole("table", { name: /^People/ }).locator("tbody").getByRole("row")
    await expect(rows).toHaveCount(1)
    await expect(rows).toContainText(priya.name)
  })

  await test.step("Search by: Name or email, in the URL", async () => {
    await openTalent(page, `q=${runId}`)
    await page.getByRole("group", { name: "Search by" }).getByRole("button", { name: "Name or email" }).click()
    await expect(page).toHaveURL(/[?&]by=name/)
    await expect(page.getByRole("searchbox", { name: "Search people by name or email" })).toHaveValue(runId)
    const rows = page.getByRole("table", { name: /^People/ }).locator("tbody").getByRole("row")
    await expect(rows).toHaveCount(3)
    await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
    await checkScreen(page, testInfo, "talent-02-by-name")
  })
})
