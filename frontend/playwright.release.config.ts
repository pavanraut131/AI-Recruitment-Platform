import { defineConfig, devices } from "@playwright/test"

/*
 * The release check's browser part (sprint 9, R1): Chromium against the release
 * stack on its one HTTPS origin (docker-compose.release.yml). Run by
 * `make release-check` (scripts/release-check.sh), which passes
 * RELEASE_ORIGIN, RELEASE_PASSWORD (the seeded accounts' generated password)
 * and the Mailpit URL. Not part of `make e2e` (that config's testDir is e2e/).
 *
 * ignoreHTTPSErrors: the certificate is from Caddy's local CA, which this
 * browser does not trust; the check shows the Secure `__Host-` cookies work
 * anyway, as they do in a browser where the owner accepted the warning.
 */
export default defineConfig({
  testDir: "./release-check",
  outputDir: "./release-check-results/artifacts",
  workers: 1,
  fullyParallel: false,
  retries: 0,
  // Builds a campaign and waits for the workers to process an upload.
  timeout: 180_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { outputFolder: "./release-check-results/report", open: "never" }]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.RELEASE_ORIGIN ?? "https://hireflow.localhost",
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    viewport: { width: 1440, height: 900 },
    locale: "en-GB",
    timezoneId: "UTC",
    colorScheme: "light",
  },
})
