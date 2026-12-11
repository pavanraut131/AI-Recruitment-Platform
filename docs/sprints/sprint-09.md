# Sprint 9 · Release check, locally; the E5 spec

**Epic:** none (between [E2](../specs/EPIC-02-identity-tenancy.md) and E5)  ·  **Dates:** 2026-11-30 → 2026-12-04 (closed 2026-12-11)  ·  **Status:** done

## Sprint goal

> HireFlow AI runs on this machine **the way it will run in the cloud**:
> - a production build;
> - `APP_ENV` settings that are not development, so every production check applies;
> - one HTTPS origin with `/api` routed to the backend;
> - non-default credentials everywhere.
>
> It holds two believable demo agencies, and the owner has walked through every screen and role on it, with the fixes merged. The E5 spec (deploy to GCP) is written and reviewed, so Sprint 10 can start building infrastructure.

Why now: the owner decided to test locally before deploying (2026-11-24). Everything so far ran under development settings: `next dev`, uvicorn `--reload`, the console email backend, `hf_session` instead of `__Host-hf_session`, plain HTTP. This sprint finds what breaks without them, while it is still cheap.

## Board

| Ticket | Title | Size | Status |
|---|---|---|---|
| R1 | Production-like local stack: production images, `APP_ENV=staging`, one HTTPS origin (Caddy), generated secrets, `make release-up` | M | done ([#72](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/72)) |
| R2 | Demo data: two agencies with clients, campaigns, real PDF resumes through the pipeline, one user per role | M | done ([#73](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/73)) |
| R3 | Release walkthrough: a scripted checklist over every screen and role, the owner's review, Lighthouse; fixes as small PRs | M | done ([#75](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/75); fixes [#74](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/74), [#76](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/76), [#77](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/77), [#78](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/78), [#79](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/79), [#80](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/80)) |
| E5-00 | E5 spec: GCP architecture, Terraform, CI/CD, environments, costs; ADRs; tickets for Sprints 10–11 | M | done ([#70](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/70), revised in [#71](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/71)) |

**Order:**
- **Wave 1:** R1 and E5-00 in parallel.
  - **R1** is Docker-heavy.
  - **E5-00** is documents only, with no Docker. What R1 learns about running on one origin under production settings feeds E5-00's design.
- **Wave 2:** R2, after R1. The Docker VM (5.7 GB) can't hold two private stacks plus the owner's dev stack.
- **Wave 3:** R3, on R1's stack with R2's data. Fixes go in small PRs, the D1–D3 pattern.

**Working agreements** (from the [Sprint 8 retro](sprint-08.md#sprint-review--retro); all of Sprint 8's still apply):
- **Name the Compose services you start** after a Compose change. The Docker frontend stays stopped; see CONTRIBUTING.
- **The release stack is its own Compose project** (`hireflow-release`) with its own volumes and ports, so it can never touch the dev stack's data.
- **Nothing is created in Google Cloud this sprint.** E5-00 is a design. Creating resources starts after the owner approves it, on the owner's GCP account and billing.

---

### R1 · Production-like local stack
**Status:** done  ·  **Size:** M  ·  **Branch:** `r1-release-stack`

**Goal:** One command starts HireFlow under production settings on `https://hireflow.localhost`, so the release check and E5 rehearse the real setup.

**Acceptance criteria**
- [x] `docker-compose.release.yml` (project `hireflow-release`, its own volumes and ports) runs:
  - the backend image without `--reload`;
  - the three workers and beat;
  - the frontend's standalone production build (the `Dockerfile.e2e` approach);
  - Postgres with the owner and app roles;
  - Redis, MinIO, and Mailpit as the SMTP server.
- [x] `APP_ENV=staging`: not development, so every production check of the settings applies: `SECRET_KEY`, the SMTP backend, `__Host-` cookies, CORS. It still allows the demo seed (R2), which is refused only in `production`.
- [x] **Caddy in front, on one origin:** `https://hireflow.localhost` with `/api/*` going to the backend and everything else to Next. Caddy's local CA is used, and the trust step is documented for Windows. The frontend is built for that same origin. This is the layout E5 must keep (roadmap note, spec §4.1).
- [x] Secrets are generated on first `make release-up`: `SECRET_KEY`, the database role passwords, MinIO's and Flower's credentials. They go into a gitignored `.env.release`, so no default credential is left.
- [x] `make release-up`, `release-down` and `release-reset` exist, and README has a "Release check" section.
- [x] **A check script** shows the stack behaves like production:
  - the session cookie is `__Host-hf_session` with `Secure`;
  - the security headers are present;
  - a foreign origin is refused;
  - `check_rls` is OK;
  - the services run as `hireflow_app`;
  - a sign-in, an upload processed by the workers, and an invitation email in Mailpit all work.
- [x] Startup and memory are measured: what the stack needs on the 5.7 GB Docker VM next to the dev stack, and what can stay stopped.

---

### R2 · Demo data
**Status:** done  ·  **Size:** M  ·  **Branch:** `r2-demo-data`  ·  **Depends on:** R1

**Goal:** A pitch-ready dataset, made through the real pipeline rather than inserted, in two agencies, so every screen has something true to show.

**Acceptance criteria**
- [x] `python -m app.devtools.seed_demo` (refused when `APP_ENV=production`) creates two agencies, each with:
  - 2–3 clients;
  - 3–4 campaigns with realistic job descriptions;
  - one user per role, one recruiter limited to a client, and a pending invitation.
- [x] About 40 fictional candidates. Each has a generated PDF resume, uploaded **through the API and processed by the workers**, so storage, extraction, scoring, matching and the review panel's PDF are all real. Some people apply to two campaigns, and one is a near-duplicate. *(The PDFs are stored in object storage; since #74 the review panel's Resume tab shows them.)*
- [x] Candidates are spread over stages, with notes, so Home, Insights and Talent have something to show. Names, emails and companies are clearly fictional (`.example` domains).
- [ ] Runs with `AI_PROVIDER=fake` by default (deterministic, no key). With `AI_PROVIDER=gemini` and the owner's key it uses the real model. The owner runs that one; agents never read `.env`. *(The fake run is verified on the release stack. The Gemini run is the owner's and was not done in Sprint 9; it is optional, since stages 1–2 can demo with the fake provider.)*
- [x] Idempotent (`--if-empty`, `--reset`). It prints the sign-in accounts. README gets a "Demo data" section.

---

### R3 · Release walkthrough
**Status:** done  ·  **Size:** M  ·  **Branch:** `r3-walkthrough` (plus one branch per fix)  ·  **Depends on:** R1, R2

**Goal:** Every screen and role has been looked at on the production-like stack, and what felt wrong is fixed or in the backlog.

**Acceptance criteria**
- [x] `docs/release/walkthrough.md`: a scripted checklist covering:
  - sign-in (password, reset, invitation);
  - every role (owner, admin, recruiter, client-limited recruiter, viewer);
  - the agency switch;
  - a campaign from brief to shortlist: uploads, review, stages, export;
  - Talent search, Insights and Settings;
  - light and dark themes, at phone width.
- [ ] A Playwright run of the checklist against the release stack saves screenshots for the owner's review. The owner then walks through it in the browser. *(The run is done: `make release-walkthrough`, 11 sections, 61 screens in light and dark, `frontend/walkthrough-results/index.html`. The owner's walkthrough is theirs: carried into Sprint 10 (owner).)*
- [x] Lighthouse on the production build: performance, accessibility and best practices for Home, a campaign and the review panel, with the results recorded. *(`make release-lighthouse`; desktop and mobile, in the walkthrough doc.)*
- [x] Every finding is either fixed in a small PR, the D1–D3 pattern, or added to the backlog with a reason. *(22 findings: 5 fixed on their own branches, `r3-fix-home-closed-campaigns`, `r3-fix-command-palette-a11y`, `r3-fix-talent-breadcrumb`, `r3-fix-lazy-insights`, `r3-fix-talent-latest-role`; 12 in the backlog; the resume PDF fixed in #74, which the walkthrough now checks; the rest existing items or not bugs.)*

**Fix branches:**
- `r3-resume-pdf` ([#74](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/74)): a resume's original PDF in the review panel (a Resume tab; `GET /resumes/{id}/pdf`), the backlog's "No screen shows a resume's PDF" (found in R2).
- `r3-fix-home-closed-campaigns` ([#76](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/76)): Home's "Ready for review" lists strong matches of active campaigns only (finding 1).
- `r3-fix-command-palette-a11y` ([#77](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/77)): no separator inside the listbox, the title inside the dialog (finding 2, axe critical).
- `r3-fix-talent-breadcrumb` ([#78](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/78)): a person's page is under Talent, not People (finding 3).
- `r3-fix-lazy-insights` ([#79](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/79)): the Insights tab and Recharts load when the tab opens (finding 4).
- `r3-fix-talent-latest-role` ([#80](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/80)): Talent's Latest role reads the extracted `role` (finding 5).

---

### E5-00 · E5 spec: deploy to GCP
**Status:** done  ·  **Size:** M  ·  **Branch:** `e5-00-spec`, then `e5-00-free-hosting`

**Goal:** A reviewed design for running HireFlow on Google Cloud, with staging and production, before any resource is created.

**Acceptance criteria**
- [x] `docs/specs/EPIC-05-infrastructure.md`, in the format of the earlier specs, covering:
  - **The architecture:** where the API, the frontend and the Celery workers and beat run (Cloud Run services and worker pools, or alternatives, with the trade-offs); Cloud SQL Postgres 16 with pgvector and the two roles; Memorystore Redis; GCS in place of MinIO; Secret Manager; one HTTPS load balancer and domain with `/api` routed to the backend.
  - **Delivery:** Terraform and its state, environments (staging and production), CI/CD from GitHub Actions with Workload Identity Federation (no keys), migrations as a job before the deploy, and rollback.
  - **Operations:** backups and point-in-time recovery, logs, metrics, alerts, the email provider for production, and the Google and Microsoft OIDC app registrations.
  - **A monthly cost estimate** for staging and for a first customer.
  - **E2's carry-overs:** the SSE session re-check, no default Flower or MinIO credentials, and the real-provider OIDC check.

  *(Written for Google Cloud in [#70](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/70). On 2026-11-30 the owner chose free hosting first, and [#71](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/71) revised the spec: stage 1 a laptop tunnel, stage 2 an Oracle Always Free VM, stage 2b a small paid VM, with the managed GCP design kept as Appendix A for stage 3. Costs are in §9, the carry-overs in §8.1.)*
- [x] ADRs for the hosting choice and for infrastructure as code. *(0011 and 0012, both still `proposed`; E5-11 accepts them.)*
- [x] Tickets for Sprints 10–11. **The owner approves the spec before anything is created in GCP.** *(Spec §11: twelve tickets, E5-01…E5-12, over two sprints. The owner merged the revision, and nothing is created in GCP before stage 3.)*

---

## Sprint review & retro

**Goal met:** mostly, a week late (closed 2026-12-11, planned 12-04). HireFlow AI runs on this machine under production settings on one HTTPS origin, with two demo agencies, a scripted walkthrough of every screen and role, and its fixes merged. The E5 spec is written and revised. **Not done:** the owner's own walkthrough in the browser, carried into [Sprint 10](sprint-10.md) (O1).
- **What slipped:** planned for 2026-11-30 → 12-04, it ran to 12-11, one week over: waiting on merges, and two machine restarts after which the dev stack stayed down until it was started by hand.
- Twelve PRs merged: the four tickets and their revision or fixes (#70–#80) and the docs PR that opened the sprint (#69).
- CI is green on `master` (`25fb60f`).

### Demo

- **The release stack** ([#72](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/72)): `make release-up` serves HireFlow at https://hireflow.localhost under `APP_ENV=staging`:
  - production images, Caddy in front, `/api` on the same origin;
  - `__Host-` cookies, generated secrets in `.env.release`, no default credential;
  - `make release-check` proves it behaves like production, and the stack fits next to the dev stack (about 1.05 GB idle).
- **The demo data** ([#73](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/73)): two agencies, clients, campaigns and about 40 fictional people, each with a generated PDF resume that went through the real upload pipeline and the workers.
- **The walkthrough** ([#75](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/75)): [docs/release/walkthrough.md](../release/walkthrough.md), a Playwright run of every screen and role in light and dark and at phone width, with [screenshots](../release/screenshots/) and Lighthouse. It found 22 things; five were fixed in their own PRs (#76–#80), twelve went to the backlog.
- **The Resume tab** ([#74](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/74)): the review panel shows the resume's original PDF, served through the API under the campaign's client scope.
- **The E5 spec** ([#70](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/70), [#71](https://github.com/pavanraut131/AI-Recruitment-Platform/pull/71)): [free hosting first](../specs/EPIC-05-infrastructure.md), a laptop tunnel and then an Oracle Always Free VM, with a paid VM and Google Cloud as later stages; twelve tickets for Sprints 10–11.

### Keep

- **Test-merging parallel branches before opening PRs.** Parallel branches were merged together locally and tested before their PRs opened, so conflicts showed up on a branch, not on `master`.
- **The walkthrough as a reviewer.** Reading every screen on real-looking data found real bugs the unit and E2E tests had not: Talent's Latest role was empty for everyone (the API read `title`, the extraction writes `role`), and Home queued closed campaigns' candidates for review.
- **Private E2E projects and ports per agent** (the Sprint 7 "try"): still how agents run E2E next to each other and next to the owner's dev stack.

### Drop

- **Assuming a clean merge or revert is safe without the tests.** The walkthrough (#75) depends on #74's Resume tab: a merge or revert that Git reports as clean can still break that dependency. Run the affected tests after it, before pushing.

### Try

- **Make `e2e` a required check.** Still the Sprint 8 "try"; now an owner task in Sprint 10 (O1), a setting in branch protection.
- **The dev stack comes back by itself.** It was down twice after the machine restarted. Docker Desktop starts at sign-in (O1), and the dev services are `restart: unless-stopped`, the frontend excepted (the docs PR that opened Sprint 10).
- **Root-cause flakes instead of re-running them.** The nuqs URL-write race that R1 fixed had been a CI flake for months, logged as "the host is busy".

Next: [Sprint 10](sprint-10.md).
