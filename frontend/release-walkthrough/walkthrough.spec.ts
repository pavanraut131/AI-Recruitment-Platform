import { readFile } from "node:fs/promises"

import { expect, test, type Page } from "@playwright/test"

import { heroCandidates, JOB_DESCRIPTION, newRunId } from "../e2e/support/hero-data"
import { latestEmailId, waitForLink } from "../e2e/support/mailpit"
import { signIn } from "../e2e/support/users"
import { ACCOUNTS, openCampaign, openReview, ORIGIN, PASSWORD, PHONE, resumePdfAnswers, shoot, signedIn, watch } from "./support"

/*
 * The release walkthrough (sprint 9, R3): docs/release/walkthrough.md's
 * checklist, step by step, on the release stack with the demo data
 * (`make release-demo`). Each test is one section of the checklist and its
 * screenshots are numbered like the doc's steps (`03-…`). Steps that change
 * data use their own run id (a new user, a campaign for the demo's
 * Harbourline Logistics client, which `make release-demo DEMO_FLAGS=--reset`
 * removes), so the demo campaigns stay as they were and the walkthrough can
 * run again on the same stack.
 *
 * Run it with `make release-walkthrough`; screenshots and findings in
 * frontend/walkthrough-results/ (index.html shows them all).
 */

const DEMO_CAMPAIGN = "Senior Backend Engineer"
const LIMITED_CLIENT_CAMPAIGN = "DevOps Engineer"
const WALKTHROUGH_CLIENT = "Harbourline Logistics"
const runId = newRunId()
const NEW_USER = `walkthrough-${runId}@example.com`
const NEW_USER_NAME = "Wren Talbot"
const FIRST_PASSWORD = `walkthrough ${runId} first`
const NEW_PASSWORD = `walkthrough ${runId} second`

test.beforeAll(() => {
  expect(PASSWORD, "RELEASE_PASSWORD (SEED_USERS_PASSWORD from .env.release)").not.toBe("")
})

function candidateRows(page: Page) {
  return page.getByRole("table", { name: "Candidates" }).locator("tbody").getByRole("row")
}

test("01 · sign-in by password", async ({ page }) => {
  // The wrong password's 401 is the app working, like the signed-out /me.
  watch(page, "signed out", [/\/api\/v2\/me$/, /\/api\/v2\/auth\/login$/, /status of 401/])
  await page.goto("/campaigns")
  await expect(page).toHaveURL(`${ORIGIN}/login?next=%2Fcampaigns`)
  await expect(page.getByRole("heading", { level: 1, name: "Sign in to HireFlow AI" })).toBeVisible()
  await shoot(page, "01a-login", "Login page (a signed-out visit to /campaigns)")

  await signIn(page, ACCOUNTS.owner, "not the password")
  await expect(page.getByRole("form", { name: "Sign in" }).getByRole("alert")).toContainText("Invalid email or password")
  await shoot(page, "01b-login-wrong-password", "A wrong password")

  await page.getByRole("form", { name: "Sign in" }).getByLabel("Password", { exact: true }).fill(PASSWORD)
  await page.getByRole("form", { name: "Sign in" }).getByRole("button", { name: "Sign in" }).click()
  await expect(page).toHaveURL(`${ORIGIN}/campaigns`)
  await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
  await shoot(page, "01c-campaigns-after-sign-in", "Back on the page asked for, signed in as the owner", { who: ACCOUNTS.owner })
})

test.describe.serial("02–03 · a new member", () => {
test("02 · an invitation and a password reset, through Mailpit", async ({ browser }) => {
  const { context, page } = await signedIn(browser, ACCOUNTS.owner)
  await page.goto("/settings/team")
  await expect(page.getByRole("heading", { level: 2, name: "Members" })).toBeVisible()
  await page.getByRole("button", { name: "Invite a teammate" }).click()
  const dialog = page.getByRole("dialog", { name: "Invite a teammate" })
  await dialog.getByRole("textbox", { name: "Email" }).fill(NEW_USER)
  await dialog.getByRole("radio", { name: "Recruiter" }).check()
  await shoot(page, "02a-invite-dialog", "Settings → Team: inviting a recruiter", { who: ACCOUNTS.owner })
  await dialog.getByRole("button", { name: "Send invitation" }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole("list", { name: "Pending invitations" })).toContainText(NEW_USER)
  await context.close()

  const invited = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN })
  const newcomer = await invited.newPage()
  watch(newcomer, NEW_USER, [/\/api\/v2\/me$/, /status of 401/])
  const invitation = await waitForLink(NEW_USER, "/accept-invite", null)
  expect(invitation.startsWith(`${ORIGIN}/accept-invite#token=`)).toBe(true)
  await newcomer.goto(invitation)
  await expect(newcomer.getByRole("heading", { level: 1, name: "Join Default agency" })).toBeVisible()
  await shoot(newcomer, "02b-accept-invitation", "The invitation link: create an account")
  await newcomer.getByLabel("Your name").fill(NEW_USER_NAME)
  await newcomer.getByLabel("Password", { exact: true }).fill(FIRST_PASSWORD)
  await newcomer.getByRole("button", { name: "Join Default agency" }).click()
  await expect(newcomer.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  await shoot(newcomer, "02c-home-new-recruiter", "Home for the new recruiter", { who: NEW_USER })
  await invited.close()

  const forgetful = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN })
  const reset = await forgetful.newPage()
  watch(reset, NEW_USER, [/\/api\/v2\/me$/, /status of 401/])
  await reset.goto("/login")
  await reset.getByRole("link", { name: "Forgot password?" }).click()
  await expect(reset.getByRole("heading", { level: 1, name: "Reset your password" })).toBeVisible()
  const before = await latestEmailId(NEW_USER)
  await reset.getByLabel("Email").fill(NEW_USER)
  await reset.getByRole("button", { name: "Email me a link" }).click()
  await expect(reset.getByRole("heading", { level: 1, name: "Check your email" })).toBeVisible()
  await shoot(reset, "02d-reset-sent", "Forgot password: the link is on its way")
  const link = await waitForLink(NEW_USER, "/reset-password", before)
  expect(link.startsWith(`${ORIGIN}/reset-password#token=`)).toBe(true)
  await reset.goto(link)
  await expect(reset.getByRole("heading", { level: 1, name: "Choose a new password" })).toBeVisible()
  await shoot(reset, "02e-reset-password", "The reset link: choose a new password")
  await reset.getByLabel("New password", { exact: true }).fill(NEW_PASSWORD)
  await reset.getByLabel("New password, again", { exact: true }).fill(NEW_PASSWORD)
  await reset.getByRole("button", { name: "Change password" }).click()
  await expect(reset).toHaveURL(/\/login\?reason=password_changed$/)
  await shoot(reset, "02f-password-changed", "Back on the login page after the reset")
  await signIn(reset, NEW_USER, NEW_PASSWORD)
  await expect(reset.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  await forgetful.close()
})

test("03 · the agency switch (a member of two agencies)", async ({ browser }) => {
  // Northbank's owner invites the same person as a viewer, who joins while signed in.
  const northbank = await signedIn(browser, ACCOUNTS.northbankOwner)
  await northbank.page.goto("/settings/team")
  await expect(northbank.page.getByRole("heading", { level: 2, name: "Members" })).toBeVisible()
  const before = await latestEmailId(NEW_USER)
  await northbank.page.getByRole("button", { name: "Invite a teammate" }).click()
  const dialog = northbank.page.getByRole("dialog", { name: "Invite a teammate" })
  await dialog.getByRole("textbox", { name: "Email" }).fill(NEW_USER)
  await dialog.getByRole("radio", { name: "Viewer" }).check()
  await dialog.getByRole("button", { name: "Send invitation" }).click()
  await expect(dialog).toBeHidden()
  await northbank.context.close()
  const link = await waitForLink(NEW_USER, "/accept-invite", before)

  const { context, page } = await signedIn(browser, NEW_USER, { password: NEW_PASSWORD })
  await page.goto(link)
  await expect(page.getByRole("heading", { level: 1, name: "Join Northbank Talent" })).toBeVisible()
  await shoot(page, "03a-join-second-agency", "An invitation to a second agency, signed in", { who: NEW_USER })
  await page.getByRole("button", { name: "Join Northbank Talent" }).click()
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()

  const switcher = page.getByRole("button", { name: /change the agency or client/ })
  await switcher.click()
  await expect(page.getByRole("menu")).toContainText("Default agency")
  await expect(page.getByRole("menu")).toContainText("Northbank Talent")
  await shoot(page, "03b-agency-switcher", "The sidebar's agency and client menu", { who: NEW_USER })
  const other = (await switcher.textContent())?.includes("Northbank") ? "Default agency" : "Northbank Talent"
  await page.getByRole("menu").getByRole("menuitemradio", { name: new RegExp(other) }).click()
  await expect(page.getByRole("button", { name: /change the agency or client/ })).toContainText(other)
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  await shoot(page, "03c-home-after-switch", `Home after switching to ${other}`, { who: NEW_USER })

  // Signing in again with two agencies: the agency picker (or the last one used).
  await context.clearCookies()
  await page.goto("/login")
  await signIn(page, NEW_USER, NEW_PASSWORD)
  await page.waitForURL((url) => url.pathname === "/" || url.pathname === "/select-agency")
  await shoot(page, "03d-after-sign-in-two-agencies", "Signing in again with two agencies", { who: NEW_USER })
  await context.close()
})

})

test("04 · the owner's tour: Home, campaigns, a demo campaign, Talent, Settings", async ({ browser }) => {
  const { context, page } = await signedIn(browser, ACCOUNTS.owner)
  const who = ACCOUNTS.owner
  await shoot(page, "04a-home", "Home (owner, demo data)", { who, fullPage: true })

  await page.getByRole("list", { name: "Main" }).getByRole("link", { name: "Campaigns" }).click()
  await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
  await shoot(page, "04b-campaigns", "Campaigns", { who, fullPage: true })

  await openCampaign(page, DEMO_CAMPAIGN)
  await expect(candidateRows(page).first()).toBeVisible()
  await shoot(page, "04c-campaign-candidates", `${DEMO_CAMPAIGN}: the ranked candidates`, { who })

  const panel = await openReview(page, candidateRows(page).first())
  const name = (await panel.getByRole("heading").first().textContent())?.trim() ?? ""
  await shoot(page, "04d-review-panel", `The review panel (${name})`, { who })

  await test.step("the resume's PDF: the panel's Resume tab", async () => {
    await panel.getByRole("tab", { name: "Resume" }).click()
    await resumePdfAnswers(page, panel, "wide")
    await shoot(page, "04e-review-panel-resume", `The review panel's Resume tab (${name})`, { who })
    await panel.getByRole("tab", { name: "Review" }).click()
  })

  await panel.getByRole("link", { name: "Open full profile" }).click()
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible()
  await shoot(page, "04f-person-profile", `The Person profile (${name})`, { who, fullPage: true })

  await page.goBack()
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click()
  for (const [tab, step] of [
    ["Uploads", "04g-campaign-uploads"],
    ["Insights", "04h-campaign-insights"],
    ["Brief", "04i-campaign-brief"],
  ] as const) {
    await page.getByRole("tab", { name: tab }).click()
    await shoot(page, step, `${DEMO_CAMPAIGN}: ${tab}`, { who, fullPage: true })
  }

  await page.getByRole("list", { name: "Main" }).getByRole("link", { name: "Talent" }).click()
  await expect(page.getByRole("heading", { level: 1, name: "Talent" })).toBeVisible()
  await shoot(page, "04j-talent", "Talent", { who, fullPage: true })
  await page.getByRole("searchbox", { name: "Search people by name or email" }).fill("python")
  await expect(page).toHaveURL(/q=python/)
  await shoot(page, "04k-talent-search", "Talent, searched for “python”", { who, fullPage: true })

  await page.goto("/settings")
  const sections = page.getByRole("navigation", { name: "Settings sections" })
  for (const [section, step] of [
    ["Profile", "04l-settings-profile"],
    ["Agency", "04m-settings-agency"],
    ["Clients", "04n-settings-clients"],
    ["Team", "04o-settings-team"],
  ] as const) {
    await sections.getByRole("link", { name: section }).click()
    await expect(sections.getByRole("link", { name: section })).toHaveAttribute("aria-current", "page")
    await shoot(page, step, `Settings → ${section}`, { who, fullPage: true })
  }

  await page.keyboard.press("Control+K")
  await expect(page.getByRole("dialog")).toBeVisible()
  await shoot(page, "04p-command-palette", "The ⌘K / Ctrl+K command palette", { who })
  await page.keyboard.press("Escape")
  await context.close()
})

test("05 · a campaign from brief to shortlist (recruiter)", async ({ browser }) => {
  const who = ACCOUNTS.recruiter
  const { context, page } = await signedIn(browser, who)
  const title = `Walkthrough ${runId} Python platform`
  const [strong, moderate, weak] = heroCandidates(runId)

  await page.getByRole("main").getByRole("link", { name: "New campaign" }).first().click()
  await expect(page.getByRole("heading", { level: 1, name: "New campaign" })).toBeVisible()
  await page.getByRole("textbox", { name: "Job description" }).fill(JOB_DESCRIPTION)
  await page.getByRole("button", { name: "Extract with AI" }).click()
  await expect(page.getByText(/^Filled in the role, 5 skills and the description\./)).toBeVisible()
  const form = page.getByRole("form", { name: "New campaign" })
  await form.getByRole("combobox", { name: "Client" }).click()
  await page.getByRole("option", { name: WALKTHROUGH_CLIENT, exact: true }).click()
  await form.getByRole("textbox", { name: "Title" }).fill(title)
  await shoot(page, "05a-new-campaign", "A new campaign from a job description", { who, fullPage: true })
  await form.getByRole("button", { name: "Create campaign" }).click()
  await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible()
  await shoot(page, "05b-new-campaign-empty", "The new campaign, before any upload", { who })

  await page.getByRole("tab", { name: "Uploads" }).click()
  await page.getByLabel("PDF resumes").setInputFiles(
    [strong, moderate, weak].map((c) => ({ name: c.filename, mimeType: "application/pdf", buffer: c.pdf })),
  )
  const resumes = page.getByRole("list", { name: "Resumes of this campaign" })
  for (const c of [strong, moderate, weak]) {
    await expect(resumes.getByRole("listitem").filter({ hasText: c.filename }).getByText("Done", { exact: true })).toBeVisible({
      timeout: 90_000,
    })
  }
  await shoot(page, "05c-uploads-done", "Three resumes uploaded and processed (live, over SSE)", { who })

  await page.getByRole("tab", { name: "Candidates" }).click()
  await expect(candidateRows(page)).toHaveCount(3)
  await expect(candidateRows(page).first()).toContainText(strong.name)
  await shoot(page, "05d-ranked", "Ranked: strong, possible, unlikely", { who })

  const panel = await openReview(page, candidateRows(page).filter({ hasText: strong.name }))
  await expect(panel).toHaveAccessibleName(strong.name)
  await panel.getByRole("combobox", { name: "Stage" }).click()
  await page.getByRole("option", { name: "Phone screen" }).click()
  await expect(panel.getByRole("combobox", { name: "Stage" })).toHaveText(/Phone screen/)
  await shoot(page, "05e-review-stage", "Reviewing the strong match: moved to Phone screen", { who })
  await panel.getByRole("button", { name: "Close" }).click()

  const second = await openReview(page, candidateRows(page).filter({ hasText: moderate.name }))
  await expect(second).toHaveAccessibleName(moderate.name)
  await second.getByRole("button", { name: "Mark as screened" }).click()
  await expect(second.getByRole("combobox", { name: "Stage" })).toHaveText(/Screened/)
  await second.getByRole("button", { name: "Close" }).click()

  await page.getByRole("button", { name: "Match" }).click()
  await page.getByRole("menuitemcheckbox", { name: "Strong match" }).click()
  await page.getByRole("menuitemcheckbox", { name: "Possible match" }).click()
  await page.keyboard.press("Escape")
  await expect(candidateRows(page)).toHaveCount(2)
  await shoot(page, "05f-shortlist", "The shortlist: strong and possible matches, with their stages", { who })

  const download = page.waitForEvent("download")
  await page.getByRole("button", { name: "Export CSV" }).click()
  const file = await download
  const csv = await readFile(await file.path(), "utf-8")
  const lines = csv.trim().split(/\r?\n/)
  expect(lines[0]).toMatch(/^Name,Email,Phone,Score,Category,Pipeline Stage,/)
  test.info().annotations.push({ type: "export", description: `${file.suggestedFilename()}: ${lines.length - 1} rows` })

  await page.getByRole("tab", { name: "Insights" }).click()
  await expect(page.getByRole("region", { name: "Category distribution" })).toBeVisible()
  await shoot(page, "05g-insights", "Insights of the new campaign", { who, fullPage: true })
  await context.close()
})

test("06 · admin: the team they manage", async ({ browser }) => {
  const who = ACCOUNTS.admin
  const { context, page } = await signedIn(browser, who)
  await shoot(page, "06a-home-admin", "Home (admin)", { who })
  await page.goto("/settings/team")
  await expect(page.getByRole("heading", { level: 2, name: "Members" })).toBeVisible()
  await shoot(page, "06b-team-admin", "Settings → Team as an admin (owners and admins are not theirs to manage)", {
    who,
    fullPage: true,
  })
  await page.goto("/settings/agency")
  await shoot(page, "06c-agency-admin", "Settings → Agency as an admin (renaming is the owner's)", { who })
  await context.close()
})

test("07 · recruiter: campaigns, no settings beyond their profile", async ({ browser }) => {
  const who = ACCOUNTS.recruiter
  const { context, page } = await signedIn(browser, who)
  await shoot(page, "07a-home-recruiter", "Home (recruiter)", { who })
  await openCampaign(page, DEMO_CAMPAIGN)
  await page.getByRole("tab", { name: "Brief" }).click()
  await shoot(page, "07b-brief-recruiter", "A campaign's Brief as a recruiter (no delete)", { who, fullPage: true })
  await page.goto("/settings")
  await shoot(page, "07c-settings-recruiter", "Settings as a recruiter", { who })
  await page.goto("/settings/clients")
  await shoot(page, "07d-clients-recruiter", "Settings → Clients by URL as a recruiter", { who })
  await context.close()
})

test("08 · recruiter limited to one client", async ({ browser }) => {
  const who = ACCOUNTS.clientRecruiter
  const { context, page } = await signedIn(browser, who)
  await shoot(page, "08a-home-client-recruiter", "Home (recruiter limited to Quillfield Health)", { who })
  await page.goto("/campaigns")
  await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
  const table = page.getByRole("main").getByRole("table")
  await expect(table.getByRole("link", { name: LIMITED_CLIENT_CAMPAIGN, exact: true })).toBeVisible()
  await expect(table.getByRole("link", { name: DEMO_CAMPAIGN, exact: true })).toHaveCount(0)
  await shoot(page, "08b-campaigns-client-recruiter", "Campaigns: only Quillfield Health's", { who })

  const owner = await signedIn(browser, ACCOUNTS.owner)
  const outside = await openCampaign(owner.page, DEMO_CAMPAIGN)
  await owner.context.close()
  const limited = await context.newPage()
  watch(limited, who, [new RegExp(`/api/v2/campaigns/${outside}`), /status of 404/])
  await limited.goto(`/campaigns/${outside}`)
  await expect(limited.getByRole("heading", { name: "Campaign not found" })).toBeVisible()
  await shoot(limited, "08c-outside-campaign", "Another client's campaign by URL: not found", { who })
  await context.close()
})

test("09 · viewer: read-only", async ({ browser }) => {
  const who = ACCOUNTS.viewer
  const { context, page } = await signedIn(browser, who)
  await shoot(page, "09a-home-viewer", "Home (viewer)", { who })
  await page.goto("/campaigns")
  await expect(page.getByRole("main").getByRole("link", { name: "New campaign" })).toHaveCount(0)
  await shoot(page, "09b-campaigns-viewer", "Campaigns (no New campaign)", { who })
  await page.getByRole("main").getByRole("link", { name: DEMO_CAMPAIGN, exact: true }).click()
  await expect(page.getByRole("heading", { level: 1, name: DEMO_CAMPAIGN })).toBeVisible()
  await openReview(page, candidateRows(page).first())
  await shoot(page, "09c-review-panel-viewer", "The review panel, read-only", { who })
  await page.goto("/settings/team")
  await shoot(page, "09d-team-viewer", "Settings → Team by URL as a viewer", { who })
  await context.close()
})

test("10 · the other agency: Northbank Talent's owner sees only its own", async ({ browser }) => {
  const who = ACCOUNTS.northbankOwner
  const { context, page } = await signedIn(browser, who)
  await shoot(page, "10a-home-northbank", "Home (Northbank Talent)", { who, fullPage: true })
  await page.goto("/campaigns")
  await expect(page.getByRole("main").getByRole("link", { name: DEMO_CAMPAIGN, exact: true })).toHaveCount(0)
  await shoot(page, "10b-campaigns-northbank", "Campaigns (Northbank Talent)", { who })
  await context.close()
})

test("11 · phone width, light and dark", async ({ browser }) => {
  const who = ACCOUNTS.owner
  const signedOut = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN, viewport: PHONE, isMobile: true, hasTouch: true })
  const login = await signedOut.newPage()
  await login.goto("/login")
  await shoot(login, "11a-phone-login", "Login at phone width")
  await signedOut.close()

  const { context, page } = await signedIn(browser, who, { viewport: PHONE })
  await shoot(page, "11b-phone-home", "Home at phone width", { who, fullPage: true })
  await page.getByRole("button", { name: "Toggle Sidebar" }).click()
  await shoot(page, "11c-phone-menu", "The navigation at phone width", { who })
  await page.keyboard.press("Escape")
  await page.goto("/campaigns")
  await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
  await shoot(page, "11d-phone-campaigns", "Campaigns at phone width", { who, fullPage: true })
  await page.getByRole("main").getByRole("link", { name: DEMO_CAMPAIGN, exact: true }).click()
  await expect(page.getByRole("heading", { level: 1, name: DEMO_CAMPAIGN })).toBeVisible()
  await expect(candidateRows(page).first()).toBeVisible()
  await shoot(page, "11e-phone-campaign", "A campaign's candidates at phone width", { who, fullPage: true })
  const panel = await openReview(page, candidateRows(page).first())
  await shoot(page, "11f-phone-review-panel", "The review panel at phone width", { who })
  await panel.getByRole("tab", { name: "Resume" }).click()
  await resumePdfAnswers(page, panel, "phone")
  await shoot(page, "11g-phone-resume", "The Resume tab at phone width: links only", { who })
  await page.goto("/talent")
  await shoot(page, "11h-phone-talent", "Talent at phone width", { who, fullPage: true })
  await page.goto("/settings/team")
  await shoot(page, "11i-phone-team", "Settings → Team at phone width", { who, fullPage: true })
  await context.close()
})
