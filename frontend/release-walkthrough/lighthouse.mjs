// Lighthouse on the release stack's production build (sprint 9, R3; docs/release/walkthrough.md):
// performance, accessibility and best practices for Home, a demo campaign and its review panel,
// signed in as the demo owner, with the desktop preset and the default (mobile, throttled) one.
//
// Run by `make release-lighthouse` (scripts/release.sh lighthouse), which passes RELEASE_ORIGIN
// and RELEASE_PASSWORD. It signs in through the login page in Playwright's Chromium, hands the
// session to Lighthouse as a Cookie header, and runs
// `npx lighthouse` in Playwright's Chromium. Reports: walkthrough-results/lighthouse/ (gitignored);
// the summary is printed. The session cookie is never printed. Arguments name the pages to measure
// (`home`, `campaign`, `review-panel`; all by default); summary.json keeps the others' last results.
import { execFileSync } from "node:child_process"
import { mkdirSync, readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

import { chromium } from "@playwright/test"

const here = path.dirname(fileURLToPath(import.meta.url))
const ORIGIN = (process.env.RELEASE_ORIGIN ?? "https://hireflow.localhost").replace(/\/+$/, "")
const PASSWORD = process.env.RELEASE_PASSWORD ?? ""
const EMAIL = process.env.RELEASE_USER_EMAIL ?? "owner@default.example"
const CAMPAIGN = "Senior Backend Engineer"
const LIGHTHOUSE = "lighthouse@13.7.0"
const OUT = path.join(here, "..", "walkthrough-results", "lighthouse")
const CATEGORIES = ["performance", "accessibility", "best-practices"]

if (!PASSWORD) {
  console.error("RELEASE_PASSWORD is missing (SEED_USERS_PASSWORD from .env.release; use make release-lighthouse)")
  process.exit(2)
}

// Signs in through the login page in Chromium (Node cannot resolve *.localhost; Chromium does),
// then finds the demo campaign and its best candidate through the API from the page.
const browser = await chromium.launch()
const context = await browser.newContext({ ignoreHTTPSErrors: true, baseURL: ORIGIN })
const page = await context.newPage()
await page.goto("/login")
const form = page.getByRole("form", { name: "Sign in" })
await form.getByLabel("Email").fill(EMAIL)
await form.getByLabel("Password", { exact: true }).fill(PASSWORD)
await form.getByRole("button", { name: "Sign in" }).click()
await page.getByRole("heading", { level: 1, name: "Home" }).waitFor()
const { campaign, top } = await page.evaluate(async (title) => {
  const get = async (path) => (await fetch(`/api/v2/${path}`, { credentials: "include" })).json()
  const campaigns = await get(`campaigns?q=${encodeURIComponent(title)}`)
  const found = campaigns.items.find((c) => c.title === title)
  if (!found) return { campaign: null, top: null }
  const applications = await get(`campaigns/${found.id}/applications?page_size=1`)
  return { campaign: found, top: applications.items[0] }
}, CAMPAIGN)
if (!campaign) throw new Error(`no "${CAMPAIGN}" campaign: load the demo data (make release-demo)`)
const cookies = (await context.cookies()).filter((c) => c.name.startsWith("__Host-hf_"))
await browser.close()

mkdirSync(OUT, { recursive: true })
const headersFile = path.join(OUT, ".headers.json")
writeFileSync(headersFile, JSON.stringify({ Cookie: cookies.map((c) => `${c.name}=${c.value}`).join("; ") }), { mode: 0o600 })

const allPages = [
  ["home", "Home", `${ORIGIN}/`],
  ["campaign", `Campaign (${CAMPAIGN})`, `${ORIGIN}/campaigns/${campaign.id}`],
  ["review-panel", `Review panel (${top.person.name})`, `${ORIGIN}/campaigns/${campaign.id}?open=${top.id}`],
]
const only = process.argv.slice(2)
const unknown = only.filter((key) => !allPages.some(([k]) => k === key))
if (unknown.length) throw new Error(`Unknown page ${unknown.join(", ")}: one of ${allPages.map(([k]) => k).join(", ")}`)
const pages = only.length ? allPages.filter(([key]) => only.includes(key)) : allPages
const presets = [
  ["desktop", ["--preset=desktop"]],
  ["mobile", []],
]

const summary = []
try {
  for (const [key, label, url] of pages) {
    for (const [preset, flags] of presets) {
      const report = path.join(OUT, `${key}-${preset}.json`)
      process.stdout.write(`▶ ${label}, ${preset} … `)
      execFileSync(
        "npx",
        [
          "--yes",
          LIGHTHOUSE,
          url,
          ...flags,
          `--only-categories=${CATEGORIES.join(",")}`,
          "--output=json",
          "--output=html",
          `--output-path=${report.replace(/\.json$/, "")}`,
          `--extra-headers=${headersFile}`,
          `--chrome-path=${chromium.executablePath()}`,
          // One argument: on Windows npx runs through the shell, which would split it at the spaces.
          '--chrome-flags="--headless=new --ignore-certificate-errors --no-first-run"',
          "--quiet",
        ],
        { stdio: ["ignore", "ignore", "inherit"], shell: process.platform === "win32" },
      )
      const lhr = JSON.parse(readFileSync(report.replace(/\.json$/, ".report.json"), "utf-8"))
      const scores = Object.fromEntries(CATEGORIES.map((c) => [c, Math.round((lhr.categories[c]?.score ?? 0) * 100)]))
      const metric = (id) => lhr.audits[id]?.displayValue ?? ""
      const failing = Object.values(lhr.audits)
        .filter((a) => a.score !== null && a.score < 0.9 && a.scoreDisplayMode !== "informative" && a.scoreDisplayMode !== "notApplicable")
        .sort((a, b) => (a.score ?? 0) - (b.score ?? 0))
        .slice(0, 8)
        .map((a) => `${a.id} (${Math.round((a.score ?? 0) * 100)}${a.displayValue ? `, ${a.displayValue}` : ""})`)
      summary.push({
        key,
        page: label,
        preset,
        ...scores,
        fcp: metric("first-contentful-paint"),
        lcp: metric("largest-contentful-paint"),
        tbt: metric("total-blocking-time"),
        cls: metric("cumulative-layout-shift"),
        failing,
      })
      console.log(CATEGORIES.map((c) => `${c} ${scores[c]}`).join(" · "))
    }
  }
} finally {
  writeFileSync(headersFile, "{}")
}

const summaryFile = path.join(OUT, "summary.json")
let earlier = []
try {
  earlier = JSON.parse(readFileSync(summaryFile, "utf-8"))
} catch {
  // No earlier run.
}
const measured = new Set(pages.map(([key]) => key))
const kept = earlier.filter((row) => row.key && !measured.has(row.key))
writeFileSync(summaryFile, JSON.stringify([...kept, ...summary], null, 2))
console.log("\n| Page | Preset | Performance | Accessibility | Best practices | FCP | LCP | TBT | CLS |")
console.log("|---|---|---|---|---|---|---|---|---|")
for (const s of summary) {
  console.log(`| ${s.page} | ${s.preset} | ${s.performance} | ${s.accessibility} | ${s["best-practices"]} | ${s.fcp} | ${s.lcp} | ${s.tbt} | ${s.cls} |`)
}
console.log("\nBelow 90:")
for (const s of summary) console.log(`- ${s.page}, ${s.preset}: ${s.failing.join("; ") || "none"}`)
console.log(`\nReports: ${path.relative(process.cwd(), OUT)}/*.report.html`)
