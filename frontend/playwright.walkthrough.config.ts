import { defineConfig, devices } from "@playwright/test"

/*
 * The release walkthrough (sprint 9, R3; docs/release/walkthrough.md): the
 * scripted checklist over every screen and role, run in Chromium against the
 * release stack with the demo data, saving a screenshot of each screen in
 * light and dark (and at phone width) for the owner to review. Run by
 * `make release-walkthrough` (scripts/release.sh walkthrough), which passes
 * RELEASE_ORIGIN, RELEASE_PASSWORD (the seeded accounts' generated password)
 * and the Mailpit URL. Separate from the release check
 * (playwright.release.config.ts), which stays a quick pass/fail gate.
 *
 * Screenshots go to walkthrough-results/screenshots/ (gitignored), with an
 * index of every screen and the axe and console findings next to them.
 */
export default defineConfig({
  testDir: "./release-walkthrough",
  outputDir: "./walkthrough-results/artifacts",
  workers: 1,
  fullyParallel: false,
  retries: 0,
  // A section signs in several roles and screenshots each screen twice (light, dark).
  timeout: 300_000,
  expect: { timeout: 15_000 },
  globalSetup: "./release-walkthrough/global-setup.ts",
  globalTeardown: "./release-walkthrough/global-teardown.ts",
  reporter: [["list"], ["html", { outputFolder: "./walkthrough-results/report", open: "never" }]],
  use: {
    ...devices["Desktop Chrome"],
    // Chromium's new headless mode, not the headless shell: it has the PDF viewer, so the
    // review panel's Resume tab (04e) embeds the PDF as a desktop browser does.
    channel: "chromium",
    baseURL: process.env.RELEASE_ORIGIN ?? "https://hireflow.localhost",
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    viewport: { width: 1440, height: 900 },
    locale: "en-GB",
    timezoneId: "UTC",
    colorScheme: "light",
    acceptDownloads: true,
  },
})
