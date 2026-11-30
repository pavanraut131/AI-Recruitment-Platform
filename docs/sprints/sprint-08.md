# Sprint 8 · Roles, team and sign-in screens; `/api/v1` removed

**Epic:** [E2 · Identity & tenancy](../specs/EPIC-02-identity-tenancy.md)  ·  **Dates:** 2026-11-27 → 2026-12-04 (closed 2026-11-30)  ·  **Status:** done

## Sprint goal

> Each role can do exactly what the permission matrix allows, limited to its clients. An agency owner can:
> - invite the team by email;
> - manage roles and clients;
> - reset passwords;
> - sign in with email and password, Google or Microsoft.
>
> HireFlow AI has the login, invitation and reset pages, the agency and client switchers, and Settings → Team, all in the D1 design. Playwright covers sign-in, invitations, roles and isolation, and the security checklist is reviewed. The dev-only `AUTH_REQUIRED=false` bridge is gone, `/api/v1` is removed, and **E2 closes** (spec §13).

## Board

| Ticket | Title | Size | Status |
|---|---|---|---|
| E2-06 | Authorization: permission matrix on every v2 route, client scoping, clients API, campaigns get a client | M | done ([#63](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/63)) |
| E2-07 | Invitations, team management API, password reset, email (Mailpit), session purge | M | done ([#62](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/62)) |
| E2-08 | Sign in with Google and Microsoft (OIDC + PKCE) | M | done ([#64](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/64)) |
| E2-09 | Frontend auth: login, forgot and reset password, accept invite, auth gate, credentials + CSRF, 401 handling, user menu | M | done ([#65](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/65)) |
| E2-10 | Frontend tenancy and team: agency and client switchers, client on campaigns, Settings → Profile, Team, Clients, Agency | L | done ([#67](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/67)) |
| E2-11 | E2E and security pass: Playwright auth, invitations, roles and isolation; ASVS review; runbook; `AUTH_REQUIRED` removed | M | done ([#68](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/68)) |
| E2-12 | Remove `/api/v1` | S | done ([#66](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/66)) |

**Order** (spec §12):
- **Wave 1:** E2-06 and E2-07 in parallel, both backend.
  - **E2-06** owns `app.modules.identity.permissions` (the §5.2 matrix and `require_permission`), client scoping, the clients API, and `client_id` on campaign create. That last part fixes "a second agency can't create campaigns" from E2-05.
  - **E2-07** owns invitations, the team endpoints, password reset, `app.platform.email` with Mailpit in Compose, and the first Celery beat task (`identity.purge_expired`). It keeps its team permission checks in one small function, which the merge with E2-06 swaps for `require_permission`.
  - **Merge:** E2-07 merges E2-06's branch before its PR opens (the Sprint 7 pattern). Their migrations are chained the same way.
- **Wave 2:** E2-08 (OIDC, needs E2-07's invitations) and E2-09 (frontend auth, needs E2-07's accept and reset endpoints) in parallel. E2-09 is frontend-only.
- **Wave 3:** E2-10, after E2-06 and E2-09.
- **Wave 4:**
  - **E2-11:** the E2E suite signs in for real, so `AUTH_REQUIRED` and its dev fallback are deleted here.
  - **E2-12:** removing v1. It touches no frontend, and merges last.

**Working agreements** (from the [Sprint 7 retro](sprint-07.md#sprint-review--retro)):
- **Only a sprint docs PR edits the board, the roadmap and other tickets' sections.** A ticket PR ticks its own criteria in spec §12, may add notes under its own section here, and adds backlog items next to related ones.
- **Each agent runs E2E under its own project and ports:** `E2E_PROJECT=hireflow-e2e<ticket>`. The default `hireflow-e2e` project is for the owner and CI.
- **The second of two parallel tickets merges the first's branch before its PR opens**, and re-points its migration so Alembic keeps one head.
- **After a merge with a migration or a new dependency, the coordinator upgrades the local stack** with the runbook and checks it for real (a sign-in, an API call).
- **The test suite runs as `hireflow_app` under row-level security.** Anything that writes across agencies uses `maintenance.owner_session()`.
- **Security changes are checked against spec §10.** The PR says which items it covers. **Frontend tickets follow `docs/design/README.md`** (tokens, voice), and the owner reviews them in the running app.

---

### E2-06 · Authorization and clients
**Status:** done  ·  **Size:** M  ·  **Branch:** `e2-06-rbac-clients`

Goal and acceptance criteria: [spec §12, E2-06](../specs/EPIC-02-identity-tenancy.md#e2-06--authorization-and-clients). Design: spec §5 (roles, matrix, client scoping, enforcement) and §8.

---

### E2-07 · Invitations, team and password reset
**Status:** done  ·  **Size:** M  ·  **Branch:** `e2-07-invitations-team`

Goal and acceptance criteria: [spec §12, E2-07](../specs/EPIC-02-identity-tenancy.md#e2-07--invitations-team-and-password-reset). Design: spec §4.3 (invitation, reset), §4.4 (email), §4.6–4.7, §8.

---

### E2-08 · Sign in with Google and Microsoft
**Status:** done  ·  **Size:** M  ·  **Branch:** `e2-08-oidc`

[Spec §12, E2-08](../specs/EPIC-02-identity-tenancy.md#e2-08--sign-in-with-google-and-microsoft); design §4.3 (OIDC). Microsoft: work and school accounts only (§15 Q5).

**Notes** (the full notes are in the spec, under E2-08):
- Built and tested against fake Google and Microsoft providers only (no credentials here; spec §11.4 keeps OIDC out of E2E). Both providers are hidden until their credentials are set, so the dev and E2E stacks behave as before. A first sign-in with real accounts is in the backlog ("Try Google and Microsoft sign-in against real accounts").
- For E2-09's login and accept-invite pages: `listAuthProviders` gives the buttons; `startOidcLogin {next, invitation_token?}` returns `authorization_url` (navigate the window there); the callback comes back to `FRONTEND_URL + next` signed in, or to `/login?error=<OidcLoginError>&provider=<google|microsoft>`. The error codes are a schema in the generated client (`components["schemas"]["OidcLoginError"]`), so the copy can be typed.
- Two refinements of §4.3 and one of §4.6, explained in the spec notes: an invitation links an *existing* account only when the provider vouches for the invited address (`account_exists` otherwise); an address the provider does not vouch for is `email_not_verified`, not `no_account`; and an over-limit callback redirects with `error=rate_limited` instead of a 429 page.

---

### E2-09 · Frontend authentication
**Status:** done  ·  **Size:** M  ·  **Branch:** `e2-09-frontend-auth`

[Spec §12, E2-09](../specs/EPIC-02-identity-tenancy.md#e2-09--frontend-authentication); design §9.

**Notes** (details in the spec's notes):
- **Frontend only**, as planned. The app signs in at `/login`; the product's pages are behind `AuthGate` (`GET /me`) and an optimistic `proxy.ts` redirect. Every request carries the session (credentials, the CSRF header with one retry, a 401 → `/login?next=…&reason=expired`), the upload XHR and the event stream included.
- **Merged with E2-08** (its PR merges first, then this one): the Google and Microsoft buttons are `features/auth/sign-in-providers.tsx`, on `/login` and `/accept-invite`, hidden when no provider is configured; `/login` words every `OidcLoginError` the callback sends back.
- **For E2-10:** `useSignedInUser()` (`lib/auth/session.ts`) reads the signed-in `Me` (with `permissions`) without a request; `startSession()` is the cache reset an agency switch needs; the user menu leaves the sidebar header to the switcher.
- **For E2-11:** the E2E stack already runs with `AUTH_REQUIRED=true` and signs in through the UI (`e2e/auth.setup.ts`, `e2e/support/users.ts`, `e2e/support/mailpit.ts`); removing the setting from the backend is what is left. `e2e/auth.spec.ts` covers sign-in and sign-out, a wrong password, `next`, a reset and an invitation through Mailpit.
- **After pulling:** nothing to install. Restart `next dev` (new route groups and `proxy.ts`), open the app on `localhost` (not `127.0.0.1`) and sign in with a seeded account (README, "Signing in locally"). `FRONTEND_URL` in `.env` should be the address your `next dev` serves, so emailed links open your frontend.

---

### E2-10 · Frontend tenancy and team
**Status:** done  ·  **Size:** L  ·  **Branch:** `e2-10-frontend-tenancy`

[Spec §12, E2-10](../specs/EPIC-02-identity-tenancy.md#e2-10--frontend-tenancy-and-team); design §9. The sidebar header slot D1 left for the agency switcher is where it goes.

**Notes** (details in the spec's notes):
- **Frontend only.** The sidebar header is the agency and client switcher; campaigns show and take a client; `/settings` has Profile, Team, Clients and Agency; every screen hides what the role can't do (`usePermissions()`), and a page a role can't use shows a no-access state.
- **For E2-11:** `e2e/team.spec.ts` covers an invitation through Settings → Team for a recruiter limited to one client, the agency switcher (the invitee joins a second agency) and a viewer's read-only screens, so the roles and isolation suite can build on it. In Vitest, `meAs(role)` (`src/test/auth.ts`) gives a signed-in `Me` with each role's permissions, and the shared renders cache an owner by default.
- **After pulling:** nothing to install. Restart `next dev` (new routes under `/settings`). The client choice is remembered per agency in the browser's `localStorage`.

---

### E2-11 · E2E and security pass
**Status:** done  ·  **Size:** M  ·  **Branch:** `e2-11-e2e-security`

[Spec §12, E2-11](../specs/EPIC-02-identity-tenancy.md#e2-11--e2e-and-security-pass). It also removes `AUTH_REQUIRED` and its dev fallback (E2-05).

**Notes** (details in the spec's notes):
- **No anonymous access any more.** `AUTH_REQUIRED` and `DEV_FALLBACK` are gone from the settings, `identity.dependencies`, Compose, `.env.example` and the docs: every `/api/v2` route but the public sign-in endpoints answers 401 without a session, in every environment (an OpenAPI sweep in development, test and production proves it). A `Principal` is always a signed-in member (its `user_id`, `membership_id` and `session` are no longer optional). The backend tests' `client` fixture acts as `tests.principals.signed_in_principal()`, a stand-in member.
- **E2E (spec §11.4):** the setup project signs in once per role (the recruiter, the viewer, Northbank's admin); new: the wrong password then the right one, the back button after signing out, an admin's invitation, another client's campaign URL as a client-limited recruiter, and `e2e/isolation.spec.ts` (another agency's campaign, candidate and Person URLs are not-found pages; no API answer to the browser holds the other agency's data).
- **§10 reviewed item by item** in the spec, each with its tests or a review note. Fixed here: a wildcard `CORS_ORIGINS`, the security headers on a 500, the OIDC callback's `code` and `state` in uvicorn's access log, and a retried invitation or reset email shown whole (link included) in Flower. To the backlog: the SSE stream's 60-second session re-check (already there, with why it can wait until just before E5) and search terms in the access log. The E5 note names the default credentials that must not ship.
- **Dependencies:** `pip-audit` finds nothing; `npm audit fix` (lockfile only, dev tooling) took `npm audit` from 1 high and 10 moderate to 0. CI runs both, not blocking.
- **For E2-12** (it merges `master` after this): `identity/dependencies.py` no longer has `DEV_FALLBACK` (drop E2-12's `_FALLBACK_AGENCY`), `problems._unhandled` now passes the security headers (keep them with E2-12's path-only log), `tests/conftest.py`'s `client` fixture and `tests/principals.py` take `DEFAULT_AGENCY_ID` from `app.platform.tenancy` (E2-12's `tests.default_agency`), and the runbook's global-tables lines and `test_tenancy_writes.py`'s v1 case meet E2-12's edits.
- **After pulling:** the local stack always needs a sign-in now: an API request without a session is a 401, `curl` included (README "Signing in locally"; Mailpit at http://localhost:8025 for invitation and reset emails). An `AUTH_REQUIRED=false` line left in `.env` is ignored; delete it when convenient. No rebuild, migration or new Python dependency; restart once so every process runs the new code: `docker compose up -d` (it recreates the backend, whose Compose environment lost `AUTH_REQUIRED`) and `docker compose restart worker_extract worker_ai worker_default celery_beat` (Celery does not reload code; `worker_default` now keeps a retried email's link out of Flower). In `frontend/`, `npm ci` picks up the refreshed lockfile (dev tooling only); restart `next dev` afterwards.

---

### E2-12 · Remove `/api/v1`
**Status:** done  ·  **Size:** S  ·  **Branch:** `e2-12-remove-v1`

[Spec §12, E2-12](../specs/EPIC-02-identity-tenancy.md#e2-12--remove-apiv1). It closes backlog bugs B5 and B7–B10 for v1 and removes `legacy_candidate_map`. It decides the "merged legacy candidate ids" backlog item; old links already predate any customer.

**Notes** (the full notes are in the spec, under E2-12):
- **Backend only.** v1's routers, schemas, use cases and characterization tests are gone; `/api/v1/*` answers 404 and the root app serves only the health checks. No v2 snapshot, no OpenAPI byte and no generated-client byte changed; the frontend is untouched.
- **The default agency is an ordinary agency:** the fixed ids left `app.platform.tenancy`; the seed, `identity.cli create-owner` and the tenancy backfill find it by its slug `default`. The backfill is kept (it is how a pre-E2 database still reaches `head`); `capture_api` / `compare_api` went with v1.
- **Merged with E2-11:** its removal of `AUTH_REQUIRED` took the last fixed agency id out of `app/`; its stand-in test principal takes the id from `tests.default_agency`.
- **After pulling:** `docker compose exec backend alembic upgrade head` (migration `e2f12a6c9d40` drops `legacy_candidate_map`), then `docker compose restart backend worker_extract worker_ai worker_default`. No new dependency, no `.env` change.

---

## Sprint review & retro

**Goal met:** yes, four days early (closed 2026-11-30, planned 12-04). **E2 is closed** ([spec §13](../specs/EPIC-02-identity-tenancy.md#13-definition-of-done-for-the-epic)).
- Eight PRs merged: the seven tickets (#62–#68) and the docs PR that opened the sprint (#60).
- CI is green on `master` (`e49fd9a`).
- The local dev stack is at the last E2 migration (`e2f12a6c9d40`). `check_rls` is OK, the services connect as `hireflow_app`, `/api/v1` answers 404, and a real sign-in works.

### Demo

- **Roles and clients** ([#63](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/63)):
  - owner, admin, recruiter and viewer, from one permission matrix that the spec and the code are tested against;
  - every v2 route declares its permission, and the app refuses to start if one forgets;
  - recruiters and viewers can be limited to some clients, and other clients' campaigns are a 404.
- **The team** ([#62](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/62)):
  - invitations by email (Mailpit locally), with a role and client access;
  - password reset;
  - guard rails: the last owner can't be removed, you can't change yourself, only owners manage owners and admins.
- **Sign in with Google and Microsoft** ([#64](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/64)): OIDC with PKCE, accounts linked by provider subject and never by an unverified email, tested against a fake identity provider. The buttons appear once credentials are set.
- **The screens** ([#65](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/65), [#67](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/67)):
  - sign-in, forgot and reset password, and accept invitation, in the D1 design;
  - the agency and client switchers;
  - Settings → Profile, Team, Clients and Agency;
  - write actions hidden for roles without them, and a no-access page for direct URLs.
- **Proven end to end** ([#68](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/68)):
  - Playwright signs in per role: sign-out and the back button, invitation and reset through Mailpit, the viewer, client scoping, and a second agency that gets not-found for the first one's campaigns, candidates and people;
  - the security checklist (§10) reviewed item by item, which found and fixed four real gaps: `CORS_ORIGINS=*`, headers on a 500, OIDC codes in the access log, and email links in Flower on a retry;
  - `pip-audit` and `npm audit` at 0;
  - the `AUTH_REQUIRED` development fallback is deleted.
- **One API** ([#66](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/66)): `/api/v1` and `legacy_candidate_map` are gone. That removed about 13,000 lines, and the v2 contract snapshots are unchanged.

### Keep

- **Waves with an explicit merge order.** Two backend tickets, then two in parallel (backend and frontend), then one, then the E2E pass, and E2-12 held as a green draft until last. It merged `master` once, at the end, with a conflict list the E2-11 agent had written for it.
- **Private E2E projects and ports per agent** (the Sprint 7 "try"). No more false failures from agents tearing down each other's stacks.
- **A security review that verifies rather than ticks.** Reading the real responses, logs and Flower on a running stack found four gaps that the unit tests did not.
- **Handover notes from one ticket to the next** ("For E2-11" under E2-09 and E2-10). The next agent started from what already existed instead of duplicating it.

### Drop

- **Running a Compose command that starts every service on the 5.7 GB Docker VM.** `docker compose up -d` after a Compose change also started the Docker frontend, which the owner doesn't use. That briefly took the memory the backend's file watcher needed, and the reloader crashed. Name the services instead (CONTRIBUTING).

### Try

- **Make `e2e` a required check.** It has been green on every merge this sprint, and both E2E flakes seen this sprint are now in the backlog with traces.
- **A production-like local run before any deploy.** Production build, `APP_ENV=production` settings, HTTPS on one origin, curated demo data: the Sprint 9 release check.

Next: [Sprint 9](sprint-09.md).
