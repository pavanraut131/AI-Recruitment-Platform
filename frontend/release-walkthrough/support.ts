import { appendFileSync, mkdirSync } from "node:fs"
import path from "node:path"

import AxeBuilder from "@axe-core/playwright"
import { expect, test, type Browser, type BrowserContext, type Locator, type Page } from "@playwright/test"

import { settled } from "../e2e/support/checks"
import { signIn } from "../e2e/support/users"

/*
 * The walkthrough's helpers (docs/release/walkthrough.md): signing in as a
 * demo account, a screenshot of a screen in both themes, and the record of
 * what each screen showed (axe violations of every impact, console errors,
 * failed API calls). Nothing here fails the run on a finding: the walkthrough
 * is a review aid, and its findings are triaged by hand (fixed in a small PR
 * or added to the backlog). A step that cannot be done does fail it.
 */

export const ORIGIN = (process.env.RELEASE_ORIGIN ?? "https://hireflow.localhost").replace(/\/+$/, "")
export const PASSWORD = process.env.RELEASE_PASSWORD ?? ""
export const RESULTS_DIR = path.join(__dirname, "..", "walkthrough-results")
export const SCREENSHOT_DIR = path.join(RESULTS_DIR, "screenshots")
/** One JSON line per screenshot taken: the index the run's teardown turns into index.html. */
export const SCREENS_FILE = path.join(RESULTS_DIR, "screens.jsonl")
/** One JSON line per finding the browser reported (axe, console, a failed request). */
export const FINDINGS_FILE = path.join(RESULTS_DIR, "findings.jsonl")

/** The demo accounts (seed_users and seed_demo; README "Demo data"). */
export const ACCOUNTS = {
  owner: "owner@default.example",
  admin: "admin@default.example",
  recruiter: "recruiter@default.example",
  clientRecruiter: "client.recruiter@default.example",
  viewer: "viewer@default.example",
  northbankOwner: "owner@northbank.example",
} as const

/** A phone (iPhone 12-15 size), for the narrow-width screens. */
export const PHONE = { width: 390, height: 844 } as const

export type Theme = "light" | "dark"

function record(file: string, entry: Record<string, unknown>): void {
  mkdirSync(path.dirname(file), { recursive: true })
  appendFileSync(file, `${JSON.stringify(entry)}\n`)
}

/**
 * Records the console errors and failed same-origin requests of a page as
 * findings, tagged with the screen it was on. 401s before sign-in and the
 * expected 404 of a campaign outside a client-limited recruiter's clients are
 * the app working; the caller lists such paths in `expected`.
 */
export function watch(page: Page, who: string, expected: RegExp[] = []): void {
  page.on("console", (message) => {
    if (message.type() !== "error") return
    const text = message.text()
    if (expected.some((pattern) => pattern.test(text))) return
    record(FINDINGS_FILE, { kind: "console", who, url: page.url(), text })
  })
  page.on("response", (response) => {
    const url = response.url()
    if (!url.startsWith(`${ORIGIN}/`) || response.status() < 400) return
    if (expected.some((pattern) => pattern.test(url))) return
    record(FINDINGS_FILE, {
      kind: "http",
      who,
      page: page.url(),
      url,
      status: response.status(),
      method: response.request().method(),
    })
  })
}

/** A new browser context signed in as `email` through the login page, on Home. */
export async function signedIn(
  browser: Browser,
  email: string,
  { password = PASSWORD, viewport }: { password?: string; viewport?: { width: number; height: number } } = {},
): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN, ...(viewport ? { viewport } : {}) })
  const page = await context.newPage()
  watch(page, email, [/\/api\/v2\/me$/, /Failed to load resource: the server responded with a status of 401/])
  await page.goto("/login")
  await signIn(page, email, password)
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
  return { context, page }
}

/**
 * A screen, as the owner reviews it: once settled, axe in each theme (every
 * violation recorded, none failing the run) and a screenshot of the viewport
 * (or the full page) per theme, named `<name>-<theme>.png`. Leaves the page
 * in the light theme.
 */
export async function shoot(
  page: Page,
  name: string,
  title: string,
  { fullPage = false, who = "", themes = ["light", "dark"] as Theme[] }: { fullPage?: boolean; who?: string; themes?: Theme[] } = {},
): Promise<void> {
  await settled(page)
  for (const theme of themes) {
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" })
    await expect(page.locator("html")).toHaveClass(new RegExp(`(^|\\s)${theme}(\\s|$)`))
    await expect(page.locator("[data-sonner-toast][data-mounted='false']")).toHaveCount(0)
    const results = await new AxeBuilder({ page }).analyze()
    for (const violation of results.violations) {
      record(FINDINGS_FILE, {
        kind: "axe",
        screen: name,
        theme,
        id: violation.id,
        impact: violation.impact,
        help: violation.help,
        nodes: violation.nodes.slice(0, 5).map((node) => node.target.join(" ")),
      })
    }
    const file = `${name}-${theme}.png`
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, file),
      fullPage,
      animations: "disabled",
      caret: "hide",
      style: "[data-sonner-toaster] { display: none !important; }",
    })
    record(SCREENS_FILE, { name, title, theme, file, who, path: new URL(page.url()).pathname + new URL(page.url()).search })
  }
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" })
}

/**
 * Opens a candidate's review panel from the table and returns it. Retried: a
 * click while the table first renders (its columns follow the permissions
 * from /me) can land on a row that is being replaced.
 */
export async function openReview(page: Page, row: Locator): Promise<Locator> {
  const panel = page.getByRole("dialog")
  await expect(async () => {
    await row.getByRole("cell").nth(2).click()
    await expect(panel).toBeVisible({ timeout: 2_000 })
  }).toPass({ timeout: 15_000 })
  return panel
}

/** Opens a campaign from the campaign list by its title; returns its id (from the URL). */
export async function openCampaign(page: Page, title: string): Promise<string> {
  await page.goto("/campaigns")
  await expect(page.getByRole("heading", { level: 1, name: "Campaigns" })).toBeVisible()
  await page.getByRole("main").getByRole("link", { name: title, exact: true }).click()
  await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible()
  return new URL(page.url()).pathname.split("/").pop() ?? ""
}

/**
 * The review panel's Resume tab, open: its two links, and the PDF they point
 * at answering 200 `application/pdf` (fetched in the browser, with the
 * session; Node cannot resolve `*.localhost`). At phone width the tab shows
 * the links only. Wider, it embeds the PDF where the browser has an in-page
 * viewer (`navigator.pdfViewerEnabled`); which one it was is noted on the test.
 */
export async function resumePdfAnswers(page: Page, panel: Locator, width: "wide" | "phone"): Promise<void> {
  const open = panel.getByRole("link", { name: "Open in new tab" })
  const download = panel.getByRole("link", { name: "Download PDF" })
  await expect(open).toBeVisible()
  await expect(download).toBeVisible()
  const pdf = panel.locator("object[type='application/pdf']")
  const viewer = await page.evaluate(() => navigator.pdfViewerEnabled)
  if (width === "phone" || !viewer) await expect(pdf).toHaveCount(0)
  else await expect(pdf).toHaveCount(1)

  const answers = await page.evaluate(
    async (urls) =>
      Promise.all(
        urls.map(async (url) => {
          const response = await fetch(url, { credentials: "include" })
          const head = new Uint8Array(await response.arrayBuffer()).slice(0, 5)
          return {
            status: response.status,
            type: response.headers.get("content-type") ?? "",
            disposition: response.headers.get("content-disposition") ?? "",
            magic: String.fromCharCode(...head),
          }
        }),
      ),
    [(await open.getAttribute("href")) ?? "", (await download.getAttribute("href")) ?? ""],
  )
  for (const answer of answers) {
    expect(answer.status).toBe(200)
    expect(answer.type).toMatch(/^application\/pdf/)
    expect(answer.magic).toBe("%PDF-")
  }
  expect(answers[1].disposition).toMatch(/^attachment/)
  test.info().annotations.push({
    type: "resume PDF",
    description: `${width}: 200 application/pdf; ${width === "phone" ? "links only" : viewer ? "embedded" : "links only (no in-page PDF viewer in this browser)"}`,
  })
}
