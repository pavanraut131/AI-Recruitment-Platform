import { mkdir } from "node:fs/promises"
import path from "node:path"

import { expect, test as setup } from "@playwright/test"

import { signIn, STATE, USERS } from "./support/users"

/*
 * Signs in once per role the specs start as, through the real login page
 * (EPIC-02 §11.4), and saves each browser state (the session and CSRF
 * cookies). The specs start from one (`storageState`: the recruiter by
 * default in playwright.config.ts), so they run signed in without signing in
 * again:
 *
 * - the Default agency's recruiter: the hero flow (§11.4);
 * - the Default agency's viewer: the read-only screens (team.spec);
 * - Northbank Talent's admin: agency B of the isolation checks
 *   (isolation.spec), whose agency A is the seeded Default agency.
 */
const ROLES = [
  { who: "the recruiter", email: USERS.recruiter, agency: "Default agency", state: STATE.recruiter },
  { who: "the viewer", email: USERS.defaultViewer, agency: "Default agency", state: STATE.viewer },
  { who: "Northbank's admin", email: USERS.northbankAdmin, agency: "Northbank Talent", state: STATE.northbankAdmin },
] as const

for (const { who, email, agency, state } of ROLES) {
  setup(`sign in as ${who}`, async ({ page }) => {
    await page.goto("/")
    await expect(page).toHaveURL(/\/login$/)
    await signIn(page, email)
    await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible()
    await expect(page.getByRole("button", { name: /change the agency or client/ })).toContainText(agency)

    await mkdir(path.dirname(state), { recursive: true })
    await page.context().storageState({ path: state })
  })
}
