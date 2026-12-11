import { expect, test } from "@playwright/test"

/*
 * Build once, deploy anywhere (E5-02; EPIC-05 §4.2): one production web image,
 * served on several hostnames by scripts/web-image-check.sh, which passes them
 * in WEB_CHECK_ORIGINS. Skipped otherwise (the release check's own journey is
 * release.spec.ts).
 *
 * On each origin, signed out: a product page goes to the login page on that
 * same origin, the page renders, its own API calls (`/auth/csrf`, `/me`) go to
 * `/api/v2/…` on that origin and are answered by the backend, and no request
 * leaves the origin.
 */
const ORIGINS = (process.env.WEB_CHECK_ORIGINS ?? "").split(/\s+/).filter(Boolean)

test.describe("one web image on several hostnames", () => {
  test.skip(ORIGINS.length === 0, "run by scripts/web-image-check.sh (WEB_CHECK_ORIGINS)")
  test.use({ storageState: { cookies: [], origins: [] } })

  for (const origin of ORIGINS) {
    test(`pages and the API on ${origin}`, async ({ page }) => {
      const requested: string[] = []
      page.on("request", (request) => {
        if (/^https?:/.test(request.url())) requested.push(request.url())
      })
      const csrf = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v2/auth/csrf")

      await page.goto(`${origin}/campaigns`)
      await expect(page).toHaveURL(`${origin}/login?next=%2Fcampaigns`)
      await expect(page.getByRole("heading", { name: "Sign in to HireFlow AI" })).toBeVisible()

      const response = await csrf
      expect(new URL(response.url()).origin).toBe(origin)
      expect(response.status()).toBe(200)
      expect(await response.json()).toHaveProperty("csrf_token")
      expect(requested.filter((url) => new URL(url).origin !== origin)).toEqual([])
    })
  }
})
