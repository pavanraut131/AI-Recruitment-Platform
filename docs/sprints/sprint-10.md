# Sprint 10 · E5 stages 1–2: a laptop demo over a tunnel, the Oracle VM

**Epic:** [E5 · Infrastructure & delivery](../specs/EPIC-05-infrastructure.md)  ·  **Dates:** 2026-12-11 → 2026-12-18  ·  **Status:** in progress

## Sprint goal

> The laptop demo works over a tunnel, and the Oracle VM serves HireFlow on a public HTTPS URL with nightly backups.

From [E5 spec §11](../specs/EPIC-05-infrastructure.md#11-plan-sprints-1011). Free hosting first: stage 1 is R1's release stack on the owner's laptop behind a tunnel, stage 2 the same Compose stack on an Oracle Always Free VM (spec §1). **Fictional data only** on both (spec §13, decision 8).

## Board

| Ticket | Title | Size | Status |
|---|---|---|---|
| E5-01 | Backend ready for any host: client IP, `DEBUG`, pool sizes, visibility timeout, upload 413, log severity, access log, non-root image | L | in progress |
| E5-02 | Frontend on one origin, uploads batched by size, production web image | S | in progress |
| E5-03 | SSE streams re-check the session every 60 s | M | in progress |
| E5-04 | Stage 1: laptop demo over a tunnel (`make demo-up`) | S | todo (after E5-02) |
| E5-05 | Multi-arch images on GHCR from CI (native amd64 and arm64) | M | in progress |
| E5-06 | Stage 2: the Oracle VM (cloud-init, bootstrap, hardening, hostname, TLS, stack up) | L | todo (needs O1's Oracle account and E5-05's images) |
| E5-07 | Stage 2: pull-based deploy and encrypted off-provider backups, with a restore drill | M | todo (after E5-06) |
| O1 | Owner tasks: the R3 walkthrough, accounts and decisions that E5-04 and E5-06 need | — | todo |

**Order** (spec §11):
- **Wave 1, from day one** (code and CI, no cloud account): E5-01, E5-02, E5-03 and E5-05 in parallel.
  - **E5-01** owns the backend: settings, `celery_app`, logging and `backend/Dockerfile` (non-root, a builder stage).
  - **E5-02** owns the frontend: the same-origin mode, uploads split by size and the production web image.
  - **E5-03** owns the event stream (`tests/tenancy/test_sse_tenant`) and removes its backlog item.
  - **E5-05** owns `.github/workflows/images.yml`. It can start before E5-01 and E5-02 and build the Dockerfiles as they are; it merges their branches (or `master` after them) before its PR opens, so the published images are the hardened ones.
- **Wave 2:** E5-04, after E5-02 (R1 is merged).
- **Wave 3:** E5-06, once the owner has the Oracle account and region (O1) and E5-05's images are on GHCR; then E5-07.

**Working agreements** (from the [Sprint 9 retro](sprint-09.md#sprint-review--retro); Sprint 8's and 9's still apply):
- **One private E2E project per agent, with its own ports** (`E2E_PROJECT=hireflow-e2e<ticket>`). The default `hireflow-e2e` project is for the owner and CI.
- **At most two local E2E (or release) stacks at once.** The Docker VM is 5.7 GB and the owner's dev stack runs next to them.
- **Name the Compose services you start.** The Docker frontend stays stopped (CONTRIBUTING).
- **Test-merge parallel branches before opening a PR,** and run the affected tests after the merge, even when Git reports it clean.
- **Agents create nothing in Oracle Cloud, Tailscale or Cloudflare** (nor any other account). The owner creates the accounts and resources; tickets write the scripts and the steps.
- **Images are pushed only by CI** (E5-05's workflow), never from a laptop.
- **Only a sprint docs PR edits the board, the roadmap and other tickets' sections.** A ticket PR ticks its own criteria here and in spec §11, and may add notes under its own section.

---

### O1 · Owner tasks
**Status:** todo

Only the owner can do these; E5-04 and E5-06 wait on some of them (spec [§13](../specs/EPIC-05-infrastructure.md#13-decisions-for-the-owner)).
- [ ] **The R3 walkthrough in the browser** (carried over from Sprint 9): [docs/release/walkthrough.md](../release/walkthrough.md#owners-walkthrough) on https://hireflow.localhost, with the Playwright run's screenshots next to it; add what you find to its findings table.
- [ ] **A Tailscale account** (free) for E5-04's Funnel (§13, decision 1).
- [ ] **An Oracle Cloud account, Always Free only,** with a dedicated email address and 2-step verification, and its **home region** (permanent; §13, decisions 2 and 3). Needed by E5-06.
- [ ] **The domain decision** (§13, decision 4): a domain at Cloudflare Registrar (about $10 a year), or DuckDNS. E5-06 can start with either.
- [ ] **For E5-07, later in the sprint:** the backup destination (decision 6; Cloudflare R2 recommended) and a healthchecks.io account (decision 9).
- [ ] *Optional:* **make `e2e` a required check** in the branch protection rule (CONTRIBUTING, "Branch protection").
- [ ] **Docker Desktop starts at sign-in** (Settings → General), so the dev stack comes back after a restart. The dev services are `restart: unless-stopped` since the docs PR that opened this sprint; containers made before it get the policy when they are recreated (`docker compose up -d` with the service names, CONTRIBUTING).

---

### E5-01 · Backend ready for any host
**Status:** in progress  ·  **Size:** L  ·  **Branch:** `e5-01-backend-any-host`  ·  **Depends on:** — (R1 findings 2, 5, 6, 9)

From [spec §11, E5-01](../specs/EPIC-05-infrastructure.md#e5-01--backend-ready-for-any-host).

**Goal:** The backend behaves correctly behind Caddy, tunnels and, later, cloud load balancers, and its image is fit to deploy.

**Acceptance criteria**
- [ ] Client IP taken from `X-Forwarded-For` at `TRUSTED_PROXY_HOPS` from the right (default 0 in development) and used by the rate limiter and the audit events; tests with forged headers.
- [ ] `DEBUG=true` and the `.env.example` database and SMTP values are refused outside development; pool sizes are settings; tests.
- [ ] `broker_transport_options.visibility_timeout` set from the measured longest task and retry countdown (or the countdowns capped), and documented in `celery_app`.
- [ ] A request body over `MAX_UPLOAD_REQUEST_MB` gets a 413 problem before it is read.
- [ ] Log lines carry `severity`; `test_secrets_in_logs` still passes.
- [ ] `backend/Dockerfile` has a non-root user and a compiler only in a builder stage. The release stack runs uvicorn with `--no-access-log` and the proxy settings above.
- [ ] Compose (development), CI and the E2E stack are unchanged and green.

**Concept to learn:** trust chains of proxy headers; twelve-factor configuration; why task queues redeliver.

---

### E5-02 · Frontend on one origin
**Status:** in progress  ·  **Size:** S  ·  **Branch:** `e5-02-frontend-one-origin`  ·  **Depends on:** — (R1 findings 3, 9, 12)

From [spec §11, E5-02](../specs/EPIC-05-infrastructure.md#e5-02--frontend-on-one-origin).

**Goal:** One `web` image serves any hostname and never sends an upload a proxy would refuse.

**Acceptance criteria**
- [ ] A same-origin mode: requests go to relative `/api/v2/…`, `proxy.ts` treats the API as being on the page's host, and the `/api` rewrite exists only for an absolute API URL. Tests for both modes; development unchanged.
- [ ] Drops are split by total size (≤ `MAX_UPLOAD_REQUEST_MB`) as well as by count; the dropzone text says so; tests.
- [ ] The production web image (R1's, or `Dockerfile.e2e` hardened to run as non-root) builds without environment-specific arguments, and a test serves it on two hostnames.

**Concept to learn:** build-time vs run-time configuration in Next.js; "build once, deploy anywhere".

---

### E5-03 · SSE streams re-check the session
**Status:** in progress  ·  **Size:** M  ·  **Branch:** `e5-03-sse-recheck`  ·  **Depends on:** —

From [spec §11, E5-03](../specs/EPIC-05-infrastructure.md#e5-03--sse-streams-re-check-the-session).

**Goal:** An open event stream ends within a minute of its session ending, its membership being deactivated or its campaign leaving the user's scope (E2 spec §6.3; backlog).

**Acceptance criteria**
- [ ] Every 60 s, on the keep-alive tick, the stream re-authenticates the session and re-checks the campaign's scope, holding a pooled connection only for that check, and closes when either fails.
- [ ] `tests/tenancy/test_sse_tenant`: logout, idle expiry, deactivation and a client-scope change each close an open stream at the next check; no connection is held between checks.
- [ ] The backlog item is removed, and E2 spec §10's gap note points here.

**Concept to learn:** authorization for long-lived connections; cancelling async generators.

---

### E5-04 · Stage 1: laptop demo over a tunnel
**Status:** todo  ·  **Size:** S  ·  **Branch:** `e5-04-laptop-tunnel`  ·  **Depends on:** R1 merged (finding 1), E5-02

From [spec §11, E5-04](../specs/EPIC-05-infrastructure.md#e5-04--stage-1-laptop-demo-over-a-tunnel).

**Goal:** One command publishes the release stack on a public HTTPS URL for a demo.

**Acceptance criteria**
- [ ] Caddy's tunnel-only site on `127.0.0.1:8088`, done with R1.
- [ ] `make demo-up TUNNEL=funnel|quick` and `make demo-down` (spec §5.3), including `.env.demo` with the three origin settings and the restart of the backend services.
- [ ] Shown working from a phone on mobile data: a password sign-in, a campaign, and an upload with live progress (Funnel). The quick tunnel's missing live progress is noted.
- [ ] A README section "Demo from your laptop", with the Windows steps (installing Tailscale, power settings).

**Concept to learn:** reverse tunnels; where TLS ends; why the `Origin` must match.

---

### E5-05 · Multi-arch images on GHCR
**Status:** in progress  ·  **Size:** M  ·  **Branch:** `e5-05-multiarch-images`  ·  **Depends on:** E5-01 and E5-02 for the hardened Dockerfiles (it can start before them)

From [spec §11, E5-05](../specs/EPIC-05-infrastructure.md#e5-05--multi-arch-images-on-ghcr).

**Goal:** Every merge to `master` publishes amd64 and arm64 images of the backend and the web app that any stage can pull.

**Acceptance criteria**
- [ ] `.github/workflows/images.yml`:
  - native builds on `ubuntu-latest` and `ubuntu-24.04-arm`, pushed by digest;
  - the digests merged into one multi-arch tag `sha-<sha>`, and `stage2` moved;
  - BuildKit cache; actions pinned to commit SHAs; `permissions: packages: write` only in this workflow.
- [ ] The images are public on `ghcr.io` and contain no secrets: a check greps the image's environment and filesystem for known secret names.
- [ ] On the arm64 runner, CI runs `docker run --platform linux/arm64 … python -c "import fitz, argon2, cryptography, asyncpg"` and `tesseract --version`, and both pass.
- [ ] A scheduled cleanup keeps the last 30 `sha-` versions.

**Concept to learn:** multi-architecture images and manifests; native vs emulated builds.

---

### E5-06 · Stage 2: the Oracle VM
**Status:** todo  ·  **Size:** L  ·  **Branch:** `e5-06-oracle-vm`  ·  **Depends on:** E5-05; owner decisions, spec §13 (2) the account, (3) the region, (4) a domain or DuckDNS

From [spec §11, E5-06](../specs/EPIC-05-infrastructure.md#e5-06--stage-2-the-oracle-vm).

**Goal:** HireFlow runs on the Oracle Always Free VM at a public HTTPS URL, hardened, with fictional demo data.

**Acceptance criteria**
- [ ] `infra/vm/cloud-init.yaml` and `infra/vm/bootstrap.sh` (idempotent; the PR shows two runs) set up:
  - a `hireflow` user, Docker and the Compose plugin;
  - the firewall rules of spec §6.6;
  - unattended upgrades and fail2ban;
  - Tailscale with SSH, and hardened SSH;
  - Docker log rotation and a swap file.
- [ ] `infra/vm/README.md` lists the console steps in order: the VCN wizard, a security list with only 80 and 443, a reserved IP, A1 with 2 OCPU and 12 GB, Ubuntu 24.04, a 100 GB boot volume, cloud-init. It also says what to do on "out of host capacity".
- [ ] DNS (DuckDNS, or `staging.<domain>` on Cloudflare as DNS-only) and Caddy with Let's Encrypt; SSL Labs grade A; HSTS set.
- [ ] The release stack runs from GHCR images (`HIREFLOW_TAG`), with `.env.release` generated on the VM; `make db-roles` and `migrate` run; `check_rls` is OK; R2's `seed_demo` is loaded.
- [ ] An external port scan shows only 80 and 443 open, and `ss -tlnp` on the VM shows only Caddy and `tailscaled` on public interfaces.
- [ ] A sign-in, an upload processed with live progress, and a logout all work from a phone.

**Concept to learn:** cloud-init; host firewalls vs Docker; ACME HTTP-01; what an Always Free tenancy contains.

---

### E5-07 · Stage 2: deploy and backups
**Status:** todo  ·  **Size:** M  ·  **Branch:** `e5-07-vm-deploy-backups`  ·  **Depends on:** E5-06

From [spec §11, E5-07](../specs/EPIC-05-infrastructure.md#e5-07--stage-2-deploy-and-backups).

**Goal:** New `master` builds reach the VM by themselves, a bad one rolls back, and every night an encrypted backup leaves Oracle.

**Acceptance criteria**
- [ ] `hireflow-deploy` (a script and a systemd timer) does the steps of spec §6.7: pull, a dump before migrating, migrate, start, health check, and an automatic return to the previous digest on failure. It also takes `--to <tag>` and `--follow`. Demonstrated with a deliberately failing release.
- [ ] `hireflow-backup` (a script and a timer) sends `pg_dump` and MinIO's data to a restic repository on Cloudflare R2 (or OCI Object Storage), applies the `forget --prune` policy, and pings healthchecks.io.
- [ ] **Restore drill** on the laptop from the VM's backup, checked with `check_rls`, `verify_people_applications` and a sign-in; the time taken is recorded.
- [ ] Runbook `docs/runbooks/vm-operations.md`: deploy, pin and roll back, restore, rotate a secret, and where the restic password lives.

**Concept to learn:** pull-based deployment; encrypted, deduplicated backups; an RPO and RTO you have actually measured.

---

## Next sprint (rough)

Sprint 11 (spec §11): E5-08 (email for real), E5-09 (Google and Microsoft sign-in with real accounts) and E5-10 (operations on one VM) in parallel; E5-11 (the rebuild drill and stage 2 launch check, closing stages 1–2) after them; E5-12 (the real-data gate and the stage 2b plan) alongside. Refined at the end of this sprint.

## Sprint review & retro

*(To be filled in at the end of the sprint.)*
