import { expect, test } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { EXTRACTED_SKILLS, newRunId } from "./support/hero-data"
import { textPdf } from "./support/resume-pdf"
import { apiSession, signIn, STATE, USERS } from "./support/users"

/*
 * The decision log (EPIC-07 §4.5, E7-07). A recruiter scores a strong match
 * and marks them not a fit with a reason, through the API; the default
 * agency's owner then reads both in Settings → Decision log, the rejection
 * marked as going against the AI, and opens the candidate's timeline. A
 * recruiter has no such tab, and its URL says why. Each screen gets axe in
 * light and dark (`checkScreen`).
 */

type Item = { id: string; score: number | null }

/** A campaign with one strong match, marked not a fit by the recruiter; its title and the note. */
async function arrange(runId: string, person: string): Promise<{ title: string; note: string }> {
  const { api, csrfToken } = await apiSession(USERS.recruiter)
  const headers = { "X-CSRF-Token": csrfToken }
  const title = `E2E ${runId} Decision log`
  const created = await api.post("campaigns", {
    data: { title, role: "Senior Python Engineer", required_skills: EXTRACTED_SKILLS },
    headers,
  })
  expect(created.status(), await created.text()).toBe(201)
  const { id: campaignId } = (await created.json()) as { id: string }

  const email = `${person.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`
  const upload = await api.post(`campaigns/${campaignId}/uploads`, {
    multipart: {
      files: {
        name: `decision-log-${runId}.pdf`,
        mimeType: "application/pdf",
        buffer: textPdf([
          person,
          email,
          "Staff Software Engineer",
          "9 years of experience building APIs with Python, FastAPI, PostgreSQL, Docker and AWS.",
          "B.Tech in Computer Science",
        ]),
      },
    },
    headers,
  })
  expect(upload.ok(), await upload.text()).toBe(true)

  let applicationId = ""
  await expect
    .poll(
      async () => {
        const answer = await api.get(`campaigns/${campaignId}/applications`)
        const { items } = (await answer.json()) as { items: Item[] }
        applicationId = items[0]?.id ?? ""
        return items[0]?.score ?? null
      },
      { message: "the resume scored", timeout: 90_000 },
    )
    .not.toBeNull()

  const note = `Wants a lead role (${runId}).`
  const rejected = await api.patch(`applications/${applicationId}`, {
    data: { pipeline_stage: "rejected_manual", rejection: { reason: "overqualified", must_haves: [], note } },
    headers,
  })
  expect(rejected.ok(), await rejected.text()).toBe(true)
  await api.dispose()
  return { title, note }
}

test.describe("a recruiter", () => {
  test.use({ storageState: STATE.recruiter })

  test("has no decision log, and its URL says why", async ({ page }) => {
    await page.goto("/settings/profile")
    const sections = page.getByRole("navigation", { name: "Settings sections" })
    await expect(sections.getByRole("link", { name: "Profile" })).toBeVisible()
    await expect(sections.getByRole("link", { name: "Decision log" })).toHaveCount(0)

    await page.goto("/settings/decision-log")
    await expect(page.getByText("You don't have access to this page")).toBeVisible()
  })
})

test.describe("an owner", () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test("reads the score and the decision against the AI, and the candidate's timeline", async ({ page }, testInfo) => {
    const runId = newRunId()
    // The fake reads a name only without digits, so the run id goes in the title and the note.
    const person = "Ines Moreau"
    const { title, note } = await arrange(runId, person)

    await page.goto("/login")
    await signIn(page, USERS.defaultOwner)
    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()

    await test.step("Settings → Decision log, filtered to the campaign", async () => {
      await page.goto("/settings/profile")
      await page
        .getByRole("navigation", { name: "Settings sections" })
        .getByRole("link", { name: "Decision log" })
        .click()
      await expect(page.getByRole("heading", { name: "Decisions against the AI" })).toBeVisible()
      await page.getByRole("combobox", { name: "Campaign" }).click()
      await page.getByRole("option", { name: title }).click()
      await expect(page).toHaveURL(/[?&]campaign=[0-9a-f-]{36}/)

      const log = page.getByRole("list", { name: "Decision log" })
      const rejected = log.locator(":scope > li").filter({ hasText: "Marked not a fit: Overqualified" })
      await expect(rejected).toContainText("Against the AI")
      await expect(rejected).toContainText(note)
      await expect(rejected).toContainText(`${person} · ${title}`)
      await expect(log.locator(":scope > li").filter({ hasText: "Scored on upload" })).toContainText("HireFlow AI")
      await expect(page.getByText(`Last 30 days, ${title}`)).toBeVisible()
      await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
      await checkScreen(page, testInfo, "decision-log-01-list")
    })

    await test.step("the candidate's timeline, oldest first", async () => {
      await page
        .getByRole("button", { name: `${person} · ${title}` })
        .first()
        .click()
      await expect(page.getByRole("heading", { name: `Timeline: ${person}` })).toBeVisible()
      const timeline = page.getByRole("list", { name: "Timeline" }).locator(":scope > li")
      await expect(timeline.first()).toContainText("Scored on upload")
      await expect(timeline.last()).toContainText("Marked not a fit: Overqualified")
      await checkScreen(page, testInfo, "decision-log-02-timeline")
      await page.getByRole("button", { name: "Back to the log" }).click()
      await expect(page.getByRole("heading", { name: "Every score and action" })).toBeVisible()
    })
  })
})
