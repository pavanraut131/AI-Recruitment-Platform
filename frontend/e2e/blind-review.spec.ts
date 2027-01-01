import { expect, test } from "@playwright/test"

import { checkScreen } from "./support/checks"
import { EXTRACTED_SKILLS, newRunId } from "./support/hero-data"
import { textPdf } from "./support/resume-pdf"
import { apiSession, STATE, USERS } from "./support/users"

/*
 * Blind review (EPIC-07 §4.6, E7-08). A recruiter's blind campaign gets one
 * resume, through the API. In the app its candidate is "Candidate " and four
 * characters of the application, in the table, the review panel and the
 * uploads, with no email, resume file or link to the Person; "Show identity"
 * reveals the name to that recruiter, and it stays revealed. Each screen gets
 * axe in light and dark (`checkScreen`).
 */

type Item = { id: string; score: number | null; person: { name: string | null; identity_hidden: boolean } }

/** A blind campaign with one scored resume: its id and the application's. */
async function arrange(runId: string, person: string): Promise<{ campaignId: string; applicationId: string }> {
  const { api, csrfToken } = await apiSession(USERS.recruiter)
  const headers = { "X-CSRF-Token": csrfToken }
  const created = await api.post("campaigns", {
    data: {
      title: `E2E ${runId} Blind review`,
      role: "Senior Python Engineer",
      required_skills: EXTRACTED_SKILLS,
      blind_review: true,
    },
    headers,
  })
  expect(created.status(), await created.text()).toBe(201)
  const { id: campaignId, blind_review } = (await created.json()) as { id: string; blind_review: boolean }
  expect(blind_review).toBe(true)

  const email = `${person.toLowerCase().replace(/\s+/g, ".")}.${runId}@example.com`
  const upload = await api.post(`campaigns/${campaignId}/uploads`, {
    multipart: {
      files: {
        name: `${person.replace(/\s+/g, "_")}_CV.pdf`,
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
  await api.dispose()
  return { campaignId, applicationId }
}

test.describe("a recruiter", () => {
  test.use({ storageState: STATE.recruiter })

  test("reviews a blind campaign by label, then shows who it is", async ({ page }, testInfo) => {
    const runId = newRunId()
    // The fake reads a name only without digits.
    const person = "Ines Moreau"
    const { campaignId, applicationId } = await arrange(runId, person)
    const label = `Candidate ${applicationId.replace(/-/g, "").slice(0, 4).toUpperCase()}`

    await test.step("the table and the panel show a label", async () => {
      await page.goto(`/campaigns/${campaignId}?open=${applicationId}`)
      const panel = page.getByRole("dialog")
      await expect(panel.getByRole("heading", { name: label })).toBeVisible()
      await expect(panel.getByRole("note", { name: "Blind review" })).toBeVisible()
      await expect(panel.getByRole("link", { name: /Open full profile/ })).toHaveCount(0)
      const table = page.locator("[data-slot='candidates-table']")
      await expect(table.getByText(label)).toBeVisible()
      await expect(page.getByText(person)).toHaveCount(0)
      await expect(page.getByText(/@example\.com/)).toHaveCount(0)
      await expect(page.locator("[aria-busy='true']")).toHaveCount(0)
      await checkScreen(page, testInfo, "blind-review-01-panel")

      await panel.getByRole("tab", { name: "Resume" }).click()
      await expect(panel.getByText(/The resume file stays hidden in blind review/)).toBeVisible()
      await panel.getByRole("tab", { name: "Review" }).click()
    })

    await test.step("the uploads show no file name", async () => {
      await page.goto(`/campaigns/${campaignId}?tab=uploads`)
      await expect(page.getByText("Resume.pdf").first()).toBeVisible()
      await expect(page.getByText(`${person.replace(/\s+/g, "_")}_CV.pdf`)).toHaveCount(0)
    })

    await test.step("Show identity reveals the name, to this recruiter, for good", async () => {
      await page.goto(`/campaigns/${campaignId}?open=${applicationId}`)
      const panel = page.getByRole("dialog")
      await panel.getByRole("button", { name: "Show identity" }).click()
      await expect(panel.getByRole("heading", { name: person })).toBeVisible()
      await expect(panel.getByRole("link", { name: /Open full profile/ })).toBeVisible()
      await expect(page.locator("[data-slot='candidates-table']").getByText(person)).toBeVisible()
      await checkScreen(page, testInfo, "blind-review-02-revealed")

      await page.reload()
      await expect(page.getByRole("dialog").getByRole("heading", { name: person })).toBeVisible()
    })
  })
})
