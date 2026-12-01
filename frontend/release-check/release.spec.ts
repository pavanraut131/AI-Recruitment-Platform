import path from "node:path"

import { expect, test, type Page } from "@playwright/test"

import { settled } from "../e2e/support/checks"
import { newRunId } from "../e2e/support/hero-data"
import { waitForLink } from "../e2e/support/mailpit"
import { textPdf } from "../e2e/support/resume-pdf"
import { signIn } from "../e2e/support/users"

/*
 * The release check in a real browser (sprint 9, R1; scripts/release-check.sh
 * runs it after its curl checks). One journey on the release stack's single
 * HTTPS origin, as a user does it: sign in through the login page, create a
 * campaign, upload a resume and watch the workers score it (live updates over
 * SSE), invite a teammate and open the emailed link. Along the way it checks
 * what only a browser shows: the Secure `__Host-` cookies are kept although
 * the certificate is not trusted (ignoreHTTPSErrors), the page can read the
 * CSRF cookie, and no request leaves the origin (the frontend is built with
 * NEXT_PUBLIC_API_URL=/). It creates new data on every run (a run id), so it
 * can run again on the same stack.
 */

const ORIGIN = (process.env.RELEASE_ORIGIN ?? "https://hireflow.localhost").replace(/\/+$/, "")
const EMAIL = process.env.RELEASE_USER_EMAIL ?? "owner@default.example"
const PASSWORD = process.env.RELEASE_PASSWORD ?? ""
const SCREENSHOT_DIR = path.join(__dirname, "..", "release-check-results", "screenshots")

const JOB_DESCRIPTION =
  "Senior Python Engineer. 5+ years building APIs with Python, FastAPI, PostgreSQL, Docker and AWS. " +
  "You will own the data platform behind our hiring products."

async function screenshots(page: Page, name: string): Promise<void> {
  await settled(page)
  for (const theme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" })
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^|\\s)${theme}(\\s|$)`))
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, `${name}-${theme}.png`),
      animations: "disabled",
      caret: "hide",
      style: "[data-sonner-toaster] { display: none !important; }",
    })
  }
  await page.emulateMedia({ colorScheme: "light" })
}

test("the release stack in Chromium: __Host- cookies, a scored upload, an invitation email", async ({ page, browser }) => {
  expect(PASSWORD, "RELEASE_PASSWORD (SEED_USERS_PASSWORD from .env.release)").not.toBe("")
  const runId = newRunId()
  const offOrigin: string[] = []
  page.on("request", (request) => {
    const url = request.url()
    if (!url.startsWith(`${ORIGIN}/`) && !url.startsWith("data:") && !url.startsWith("blob:")) offOrigin.push(url)
  })

  await test.step("a signed-out visit goes to the login page; signing in keeps the __Host- cookies", async () => {
    await page.goto("/")
    await expect(page).toHaveURL(`${ORIGIN}/login`)
    await signIn(page, EMAIL, PASSWORD)
    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()

    const cookies = await page.context().cookies()
    const host = new URL(ORIGIN).hostname
    const session = cookies.find((cookie) => cookie.name === "__Host-hf_session")
    expect(session, "the session cookie").toMatchObject({
      domain: host,
      path: "/",
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    })
    const csrf = cookies.find((cookie) => cookie.name === "__Host-hf_csrf")
    expect(csrf, "the CSRF cookie").toMatchObject({ domain: host, path: "/", secure: true, httpOnly: false, sameSite: "Strict" })
    expect(cookies.map((cookie) => cookie.name).filter((name) => name.startsWith("hf_"))).toEqual([])
    // One origin: the page reads the CSRF cookie itself (no token from a response body needed).
    expect(await page.evaluate(() => document.cookie)).toContain("__Host-hf_csrf=")
    expect(await page.evaluate(() => document.cookie)).not.toContain("hf_session")

    await screenshots(page, "01-home")
  })

  const title = `Release check ${runId}`
  await test.step("a campaign from a job description (the AI provider through the API)", async () => {
    await page.goto("/campaigns/new")
    await expect(page.getByRole("heading", { level: 1, name: "New campaign" })).toBeVisible()
    await page.getByRole("textbox", { name: "Job description" }).fill(JOB_DESCRIPTION)
    await page.getByRole("button", { name: "Extract with AI" }).click()
    await expect(page.getByText(/^Filled in the role, 5 skills and the description\./)).toBeVisible()
    const form = page.getByRole("form", { name: "New campaign" })
    // With the demo data loaded (make release-demo) the agency has several clients and the form
    // asks which one; with only "General" it is preselected. Choosing it works either way.
    await form.getByRole("combobox", { name: "Client" }).click()
    await page.getByRole("option", { name: "General", exact: true }).click()
    await form.getByRole("textbox", { name: "Title" }).fill(title)
    await form.getByRole("button", { name: "Create campaign" }).click()
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible()
  })

  const name = "Asha Verma"
  const filename = `asha-verma-${runId}.pdf`
  await test.step("an upload, processed by the workers to a scored candidate, seen live", async () => {
    await page.getByRole("tab", { name: "Uploads" }).click()
    const email = `asha.verma.${runId}@example.com`
    const pdf = textPdf([
      name,
      email,
      "Senior Software Engineer",
      "8 years of experience building APIs with Python, FastAPI, PostgreSQL, Docker and AWS.",
      "B.Tech in Computer Science",
      "Project: Hiring analytics platform on AWS with Python and PostgreSQL",
      "Project: Event pipeline with FastAPI and Docker",
    ])
    await page.getByLabel("PDF resumes").setInputFiles({ name: filename, mimeType: "application/pdf", buffer: pdf })
    const row = page.getByRole("list", { name: "Resumes of this campaign" }).getByRole("listitem").filter({ hasText: filename })
    // Without a reload: the row turns Done through the event stream (SSE through Caddy).
    await expect(row.getByText("Done", { exact: true })).toBeVisible({ timeout: 90_000 })

    await page.getByRole("tab", { name: "Candidates" }).click()
    const candidate = page.getByRole("table", { name: "Candidates" }).locator("tbody").getByRole("row").first()
    // The fake AI provider's score for this resume (see e2e/support/hero-data.ts).
    await expect(candidate).toContainText(name)
    await expect(candidate).toContainText("90")
    await expect(candidate).toContainText("Strong match")
    await screenshots(page, "02-campaign-candidates")
  })

  const invitee = `release-${runId}@example.com`
  await test.step("an invitation: the email arrives in Mailpit with an https link that opens it", async () => {
    await page.goto("/settings/team")
    await expect(page.getByRole("heading", { level: 2, name: "Members" })).toBeVisible()
    await page.getByRole("button", { name: "Invite a teammate" }).click()
    const dialog = page.getByRole("dialog", { name: "Invite a teammate" })
    await dialog.getByRole("textbox", { name: "Email" }).fill(invitee)
    await dialog.getByRole("radio", { name: "Recruiter" }).check()
    await dialog.getByRole("button", { name: "Send invitation" }).click()
    await expect(dialog).toBeHidden()
    await screenshots(page, "03-settings-team")

    const link = await waitForLink(invitee, "/accept-invite", null)
    expect(link.startsWith(`${ORIGIN}/accept-invite#token=`), "the link is on the release origin").toBe(true)

    const context = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN })
    const invited = await context.newPage()
    await invited.goto(link)
    await expect(invited.getByRole("heading", { level: 1, name: /^Join / })).toBeVisible()
    await expect(invited.getByLabel("Email")).toHaveValue(invitee)
    await context.close()
  })

  expect(offOrigin, "requests that left the origin").toEqual([])
})
