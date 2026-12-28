# E5 · Infrastructure & delivery: Design Spec

**Status:** proposed, **revised 2026-11-30: free hosting first.** The first version (managed Google Cloud, about $300 a month, merged in #70) is now [Appendix A](#appendix-a-stage-3-managed-google-cloud-when-revenue-pays-for-it), the stage we move to when revenue pays for it.  ·  **Date:** 2026-11-30  ·  **Roadmap:** [roadmap.md](../roadmap.md)  ·  **Depends on:** E2 closed; R1 (the production-like local stack) for everything in §10  ·  **ADRs:** [0011 Host on one VM with Docker Compose](../adr/0011-hosting-on-one-vm-with-compose.md), [0012 Infrastructure as code, by stage](../adr/0012-infrastructure-as-code-by-stage.md) (both proposed, revised 2026-11-30)

## 1. Goal

Put HireFlow AI in front of people **for $0 a month**, without giving up the habits that make a later paid move easy. E5 now has two stages in scope and two planned:

| Stage | What | Cost | For | In E5? |
|---|---|---|---|---|
| **1 · Laptop + tunnel** | R1's release stack on the owner's laptop, published on a public HTTPS URL through a tunnel | $0 | Live demos and pitches, scheduled | **Yes** (Sprint 10) |
| **2 · Oracle Always Free VM** | The same Compose stack on an always-on Ampere (arm64) VM in Oracle Cloud's free tier, Caddy with Let's Encrypt, nightly encrypted backups to another provider | $0 (+ ~$10/year for a domain, recommended) | An always-on demo and staging environment with fictional data | **Yes** (Sprints 10–11) |
| 2b · First paid VM | The same stack on a small paid VM (e.g. Hetzner CX33, about €11/month with backups) | ~€11–15/month | The first pilot agency with **real candidate data** | Planned (§7), built when a pilot signs |
| 3 · Managed Google Cloud | Cloud Run, Cloud SQL, Memorystore, GCS, Terraform | ~$300/month | Paying customers who need managed backups, scaling and an SLA | Planned ([Appendix A](#appendix-a-stage-3-managed-google-cloud-when-revenue-pays-for-it)) |

After E5 (stages 1 and 2):

1. **A demo URL on demand** from the laptop, and **an always-on URL** on the free VM. Both are one HTTPS origin with `/api` routed to the backend, as E2's session cookie requires (E2 spec §4.1).
2. **The same images everywhere.** CI builds multi-architecture images (amd64 for laptops and most paid VMs, arm64 for the Oracle VM) and pushes them to GitHub's container registry. The VM deploys them by tag, and rolling back means choosing the previous tag.
3. **Recoverable.** Every night an encrypted backup of the database and the resume files goes to another provider. A restore has been rehearsed, and the VM can be rebuilt from a script.
4. **Hardened and watched.** Only ports 80 and 443 are open, SSH is not exposed to the internet, security updates install themselves, and an uptime monitor and a backup "dead man's switch" email the owner.
5. **E2's promises are kept:** no default credentials, the SSE stream re-checks the session, and Google and Microsoft sign-in are tried with real accounts.

**What stages 1 and 2 are not for: real candidates' personal data.** The free tiers we rely on come without the guarantees, contracts or data terms a customer's CVs need: Oracle Always Free, Gemini's free tier, and free monitoring and email plans. **Real data starts on stage 2b, with a paid AI key** (§6.11, §7, §8.3).

**Learning focus:**
- running a production stack on one Linux server: systemd, Docker Compose, Caddy and ACME, firewalls, unattended upgrades;
- tunnels and reverse proxies: what headers and limits each hop adds;
- multi-architecture container images and pull-based deployment;
- backup and restore with encryption (restic), and monitoring with free external services;
- being honest about free-tier risk.

## 2. Non-goals

- **High availability.** One VM is one point of failure. We plan for recovery, not for staying up (§6.8).
- **Kubernetes, Nomad or self-hosted PaaS layers** (Coolify and the like). Compose is enough for one VM; a platform layer would be one more thing to operate.
- **Terraform for stages 1–2.** One VM is created by hand once, with cloud-init and a bootstrap script that make it repeatable (ADR 0012). Terraform comes with stage 3.
- **Real candidate data, real customers or an SLA** on stages 1–2 (§1).
- **Autoscaling, a CDN or a WAF.** Cloudflare's free proxy is an option once there is a domain (§6.5), not a requirement.
- **The AI gateway, Vertex AI and per-tenant AI cost logging.** These belong to E3.
- **Data-protection features:** a retention policy, erasure of a Person, data export, an audit-log viewer. These are E7 and later. E5 lists what must exist before real data (§8.3).

## 3. When to move from one stage to the next

| Move | Trigger | What changes |
|---|---|---|
| 1 → 2 | Sprint 10 (planned): demos need a URL that is up when the laptop is closed | A VM, a hostname and backups; same stack |
| 2 → 2b | **A pilot agency will upload real CVs**, or the Oracle VM proves unreliable (reclaimed, no capacity, account trouble) | A paid VM (amd64 images), a paid Gemini key, a domain with authenticated email, and the real-data checklist (§8.3) done |
| 2b → 3 | Revenue covers ~$300/month, or a customer contract needs managed backups with point-in-time recovery, an SLA, or scaling beyond one VM | Appendix A |

**Each move is a restore** of the previous stage's backup onto the new host. That is also why backups and the restore drill are in Sprint 10, not later (§6.8).

## 4. What every stage shares

### 4.1 The stack

R1 builds `docker-compose.release.yml`, Compose project `hireflow-release`:
- production images;
- `APP_ENV=staging`;
- generated secrets in a gitignored `.env.release`;
- Caddy on one HTTPS origin.

Stages 1, 2 and 2b all run **that stack**. Only a few environment variables change between them: the hostname, the TLS mode and where the images come from. The services we expect are below (to confirm against R1, §10):

| Service | Image | Published ports | Memory (first guess; R1 measures) |
|---|---|---|---|
| `caddy` | `caddy:2` | **80, 443**, the only service that publishes | ~50 MB |
| `web` | `ghcr.io/<owner>/hireflow-web:<tag>` (Next.js standalone) | none | ~200 MB |
| `backend` | `ghcr.io/<owner>/hireflow-backend:<tag>` | none | ~400 MB |
| `worker_extract`, `worker_ai`, `worker_default` | the backend image | none | ~1.5 GB together (OCR peaks) |
| `worker_agent` (E8-02: agent runs, `agent_queue`) | the backend image | none | ~300 MB (EPIC-06-08 §12.3) |
| `celery_beat` | the backend image | none | ~100 MB |
| `postgres` | `pgvector/pgvector:pg16` | none | ~0.5–1 GB |
| `redis` | `redis:7-alpine` | none | ≤ 256 MB (`maxmemory`) |
| `minio` | `pgsty/minio:<release>` | none | ~300 MB |
| `migrate` | the backend image, `alembic upgrade head` as `hireflow_owner`, before every deploy | none | one-off |
| Mailpit (stage 1 only) | `axllent/mailpit` | none | ~50 MB |

The total is about 4–5 GB:
- It fits the Oracle VM's 12 GB with room to spare.
- It fits a 4 GB paid VM only tightly, so the recommended paid size is 8 GB (§7).

**Flower is not part of the release stack.** That settles E2's carry-over about its default credentials, and the stuck-resume check (§6.9) replaces what it was used for.

### 4.2 Code changes that apply on any host

The first version of this spec found these while designing for Google Cloud, but none of them is specific to it. Tickets E5-01 to E5-03.

| Change | Why | Limit it answers, per stage |
|---|---|---|
| **Client IP from `X-Forwarded-For`**, taken at a configured position from the right (`TRUSTED_PROXY_HOPS`) | uvicorn 0.30 with `--forwarded-allow-ips='*'` takes the **left-most** entry, which the client controls, so anyone could pick their own rate-limit key. Each proxy appends the address it saw, so the trustworthy entry is a fixed number of hops from the right | Laptop: tunnel → Caddy (2). VM: Caddy (1), or Cloudflare's proxy → Caddy (2). GCP load balancer (2). Confirm per stage (§10) |
| **Uploads batched by size:** the frontend sends at most `MAX_UPLOAD_REQUEST_MB` (25 MB) per request, and the API answers a larger body with a 413 problem before reading it | Today the upload screen can send 50 × 10 MB in one request | Cloudflare's free plan accepts 100 MB per request [F6]; Cloud Run accepts 32 MiB (Appendix A); Caddy has no limit unless one is set. 25 MB fits all of them, so one build works everywhere |
| **Same-origin frontend build:** the client calls relative `/api/v2/…`, and `proxy.ts` treats the API as being on the page's host | Today the API URL is baked into the bundle at build time (`NEXT_PUBLIC_API_URL`), and `proxy.ts` parses it as an absolute URL, so an image only works on the hostname it was built for | Stage 1's hostname can change with every quick tunnel, and one image must serve the laptop, the VM and later GCP |
| **SSE streams re-check the session every 60 s** | E2 carry-over (backlog): an open stream doesn't notice a logout, an expired session or a deactivated membership | Needed from stage 1, the first public URL |
| **`DEBUG` refused outside development** | It defaults to `true`, which echoes SQL and formats logs for a console | Every deployed stage |
| **Pool sizes as settings** (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, and the same for the workers) | The API engine allows 30 connections per process today | On one VM, the Postgres container's default `max_connections` (100) is enough; Cloud SQL's small tiers are not (Appendix A) |
| **Celery `visibility_timeout` set on purpose**, longer than the longest task and retry countdown | With the Redis broker, a task left unacknowledged when a worker restarts mid-task comes back only after the visibility timeout (default one hour), and countdown retries (AI quota, email) can come back twice | Every deploy restarts the workers. On Compose, `stop_grace_period: 60s` on the workers also lets running tasks finish |
| **Log lines carry `severity`** (next to `level`) | Log tools read severity from that field | Cheap now; Cloud Logging needs it in stage 3 |
| **Non-root backend image**, no compiler in the final layer | The backend image runs as root today | Every deployed stage |
| **uvicorn access log off in deployed stages** | It prints query strings, and search terms (`q=`) are personal data (E2 carry-over) | Logs stay on the host and rotate (§6.9); Caddy writes no access lines unless asked |

### 4.3 Hostnames, cookies and the `Origin` check

Three settings carry the public origin. All three must equal **the URL the browser shows**:

- `FRONTEND_URL`: the links in invitation and password-reset emails, and where sign-in returns to.
- `CORS_ORIGINS`: the `Origin` values the CSRF check allows (E2 §4.5). It can list several, e.g. `https://hireflow.localhost,https://<demo-host>`.
- `API_PUBLIC_URL`: the base of the Google and Microsoft redirect URIs. On one origin it equals `FRONTEND_URL`.

The session and CSRF cookies are `__Host-` cookies: host-only, `Secure`, `Path=/` and no `Domain`. They need no configuration for a new hostname, as long as the browser sees HTTPS, which it does on every tunnel and on Caddy.
- **A changing hostname** (a Cloudflare quick tunnel) therefore needs only the three settings rewritten and the backend and workers restarted.
- The frontend needs nothing, once it is built for "same origin" (§4.2).
- Sessions made under a previous hostname simply don't apply to the new one.

## 5. Stage 1: demos from the owner's laptop

### 5.1 The path

```
Browser ──HTTPS──▶ tunnel edge (Tailscale Funnel relay / Cloudflare)
                        │  encrypted tunnel, opened outbound from the laptop
                        ▼
              tunnel agent on the laptop (tailscaled / cloudflared)
                        │  plain HTTP, loopback only
                        ▼
              Caddy  http://127.0.0.1:8088  (a second, tunnel-only site block)
                 ├─ /api/*  → backend:8000
                 └─ /*      → web:3000
```

- **TLS ends at the tunnel**, not at Caddy.
  - Caddy's existing `https://hireflow.localhost` site (with Caddy's local CA) stays for local use.
  - For the tunnel, R1's Caddyfile gets a **plain-HTTP site block bound to `127.0.0.1`**, with the same routes. Only the laptop itself can reach it, so nothing on the local network can bypass the tunnel.
  - Pointing the tunnel at Caddy's HTTPS port instead would make the tunnel skip certificate checks and override the `Host` header. That is more fragile and no safer.
- **`X-Forwarded-Proto`:** Caddy sets it from what it sees (`http`) unless told to trust the tunnel agent's headers (`trusted_proxies 127.0.0.1/32`).
  - The app doesn't build URLs from the scheme: it uses `FRONTEND_URL` and `API_PUBLIC_URL`, and cookies are `Secure` by setting.
  - R1 must still check that no redirect points at `http://` (§10).
- **No inbound port is needed** on the router or in the Windows firewall: the tunnel agent connects out.

### 5.2 Tunnel options

| | **Tailscale Funnel** (recommended) | Cloudflare **quick** tunnel | Cloudflare **named** tunnel |
|---|---|---|---|
| Account | A free Tailscale account | **None** | A free Cloudflare account **and a domain on Cloudflare DNS** |
| Hostname | `<machine>.<tailnet>.ts.net`, **stable** | Random `*.trycloudflare.com`, **new on every start** | Your own, e.g. `demo.<domain>`, stable |
| TLS | Ends **on the laptop**: Tailscale gets a Let's Encrypt certificate for the `ts.net` name, and its relays can't read the traffic [F1] | Ends at Cloudflare's edge | Ends at Cloudflare's edge |
| **SSE (live progress)** | Works: a TCP relay, nothing buffers HTTP | **Not supported** [F2]. The campaign page shows "reconnecting" and only updates on refresh | Works |
| Concurrency | "Non-configurable bandwidth limits", no figure given [F1] | **200 in-flight requests**, then 429 [F2] | Cloudflare plan limits |
| Request body | No documented limit | Cloudflare edge: 100 MB on Free [F6] | 100 MB on Free [F6] |
| Response timeout | None documented | Cloudflare's proxy read timeout: 120 s on its connection-limits page, 100 s on some other pages [F6] | Same |
| Ports | 443, 8443 and 10000 only [F1] | Any local port | Any |
| Intended use | Sharing a local service publicly | "For testing and development", no uptime guarantee [F2] | Production-grade |

**Recommendation: Tailscale Funnel for stage 1.**
- It needs one free account and gives a stable URL that is written into the settings once.
- Live updates work, and there is no 100 MB or 200-request ceiling.

**The alternatives:**
- **Cloudflare named tunnel** (`demo.<domain>`): just as good, and looks better in a pitch, once the owner has a domain on Cloudflare (§13 decision 4).
- **Cloudflare quick tunnel:** the zero-account fallback for an emergency demo. Live progress doesn't work there (refresh to see processed resumes); everything else does.
- **ngrok's free plan:** not evaluated in depth. It shows an interstitial warning page to browser visitors, which is bad in a pitch.

### 5.3 Starting a demo

`make demo-up TUNNEL=funnel|quick` (E5-04) runs these steps:

1. Start the release stack (R1's `make release-up`) if it is down.
2. Start the tunnel to `127.0.0.1:8088`. For a quick tunnel, read the `https://….trycloudflare.com` URL that `cloudflared` prints.
3. Write `FRONTEND_URL`, `API_PUBLIC_URL` and `CORS_ORIGINS` (keeping `https://hireflow.localhost`) into a gitignored `.env.demo`, then recreate `backend` and the workers. With Funnel the hostname is stable, so this happens only on the first run.
4. Print the URL and the demo accounts (from R2's `seed_demo`).

`make demo-down` stops the tunnel and nothing else.

### 5.4 Limits and expectations

- **The laptop must stay awake** and on a decent connection: Windows sleep or a VPN client can cut the tunnel mid-demo. The runbook says to set the power plan to "never sleep" while presenting, and to test the URL from a phone on mobile data first.
- **Uploads** in a demo are a few resumes, and batching by size (§4.2) keeps each request under every tunnel's limits.
- **Email** in stage 1 goes to Mailpit, which stays on the laptop: show invitation and reset links from Mailpit's UI on `localhost` during a demo. Real delivery starts in stage 2 (§6.10).
- **Data:** R2's fictional demo agencies only.

## 6. Stage 2: Oracle Cloud Always Free VM

### 6.1 What is free (verified 2026-11-30)

| Resource | Always Free amount | Notes |
|---|---|---|
| Ampere A1 (arm64) compute | **2 OCPUs and 12 GB memory** in total (1,500 OCPU-hours and 9,000 GB-hours a month), in the **home region** only [F3] | Halved on 2026-06-15 from 4 OCPUs / 24 GB, with no announcement. Oracle support reportedly said by email that Pay-As-You-Go accounts keep 4/24 free, but the docs say "all tenancies" [F4] |
| AMD micro VMs | 2 × `VM.Standard.E2.1.Micro` (1/8 OCPU, 1 GB) [F3] | Too small for the stack, and not needed |
| Block storage | **200 GB** in total (boot and block volumes), and **5 volume backups** [F3] | |
| Object Storage | **20 GB** (Standard, Infrequent Access and Archive together), **50,000 API requests a month** [F3] | |
| Outbound data | **10 TB a month** [F3] | |
| Load balancers | 1 flexible load balancer (10 Mbps) and 1 network load balancer [F3] | Not needed: Caddy runs on the VM |
| Monitoring and notifications | 500 M ingestion data points; 1,000 email notifications a month [F3] | |
| Email Delivery | **3,000 emails a month** [F3] | |
| Vault | 150 secrets; software-protected keys free [F3] | |

**Idle reclamation.** Oracle may reclaim an Always Free instance that has been idle for **7 days** [F3]. It counts as idle only if *all* of these hold over that period:
- CPU at the 95th percentile is below 20 %;
- network use is below 20 %;
- for A1 shapes, memory use is below 20 %.

Our stack keeps about 4–5 GB of the 12 GB resident (Postgres, the workers, MinIO), which is above 20 %. On paper, then, even a quiet demo VM is **not** idle by Oracle's definition, because memory stays above the line. E5-10 checks the real figure on the running VM and alerts if it falls toward 20 %.

Whether upgrading to Pay-As-You-Go exempts an account from reclamation is **not stated** in Oracle's docs. Community reports say it does, but they are anecdotal [F4].

**Capacity.** "Out of host capacity" errors are common when creating A1 instances in popular regions [F3]. Oracle's advice: try another availability domain, retry later, or upgrade to Pay-As-You-Go. **The home region can't be changed after sign-up** (§13 decision 3).

### 6.2 The VM

| | Choice |
|---|---|
| Shape | `VM.Standard.A1.Flex`, **2 OCPU, 12 GB**: the whole free allowance in one VM |
| Image | Ubuntu 24.04 LTS, aarch64 (Oracle's platform image) |
| Boot volume | 100 GB of the 200 GB free, with a weekly boot-volume backup policy that stays within the 5 free backups |
| Network | A VCN with one public subnet (the console's wizard) and one **reserved** public IPv4, so a rebuilt VM keeps the same address and DNS |
| How it is created | Once, in the Oracle console, with `infra/vm/cloud-init.yaml` pasted as user data. Everything after that is done by `infra/vm/bootstrap.sh`, which is idempotent |

### 6.3 arm64: what runs on it

Checked on 2026-11-30 against the lock files and the registries' manifests [F5]:

| Piece | arm64? | Evidence |
|---|---|---|
| `python:3.11-slim`, `node:22-alpine`, `caddy:2`, `redis:7-alpine` | Yes | Docker Hub manifests list `linux/arm64/v8` |
| `pgvector/pgvector:pg16`, `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, `axllent/mailpit:v1.33.1`, `cloudflare/cloudflared` | Yes | Docker Hub manifests list `linux/arm64` |
| `ghcr.io/astral-sh/uv:0.12.23`, copied into the backend image | Yes | The GHCR manifest lists `arm64` |
| Debian packages `poppler-utils`, `tesseract-ocr`, `libmagic1`, `libpq-dev`, `gcc` | Yes | Debian builds them for arm64 |
| Python packages with compiled code in `uv.lock`: `argon2-cffi-bindings`, `cryptography`, `asyncpg`, `psycopg2-binary`, `pydantic-core`, `PyMuPDF` 1.24.5 with `PyMuPDFb`, `pypdfium2`, `pillow`, `grpcio`, `protobuf`, `uvloop`, `httptools`, `greenlet`, `sqlalchemy`, `cffi`, `markupsafe`, `pyyaml`, `charset-normalizer`, `websockets`, `watchfiles`, `wrapt`, `tornado` | **Yes.** Every one has a `manylinux … aarch64` wheel for CPython 3.11 (or `abi3`), so nothing builds from source | The wheel lists in `uv.lock`. `pywin32` has none, but it is Windows-only and never installed on Linux |
| Frontend native packages in `package-lock.json`, for `node:22-alpine` (musl) | Yes: `@next/swc-linux-arm64-musl`, `@img/sharp-linuxmusl-arm64`, `@tailwindcss/oxide-linux-arm64-musl`, `lightningcss-linux-arm64-musl` | Lock-file entries |

**Conclusion: nothing blocks arm64.** The images only have to be **built** for it.

**Multi-architecture builds in GitHub Actions** (E5-05):
- **Native arm64 builds are free here.** The repository is **public**, so GitHub's arm64 hosted runners (`ubuntu-24.04-arm`, 4 vCPUs) cost nothing. They have been generally available for public repositories since August 2025 [F7].
- **How:** each image is built natively on both architectures in parallel jobs and pushed by digest. A final job merges the two digests into one multi-architecture tag (`docker buildx imagetools create`).
- **Why not QEMU emulation:** it would also work on an amd64 runner, but it is several times slower (a Next.js build under emulation can take tens of minutes), and it isn't needed while native arm64 runners are free.
- **If the repository ever becomes private,** arm64 runners still exist there but count against the free minutes [F7], and QEMU becomes the cheaper fallback.

### 6.4 Images and registry

- **GitHub Container Registry (`ghcr.io`).** Public packages are free. Container image storage and bandwidth are "currently free", and GitHub promises a month's notice before changing that [F8]. Pulls from Actions with `GITHUB_TOKEN` are free.
- **The images are public:** `ghcr.io/<owner>/hireflow-backend` and `hireflow-web`.
  - The source is public already, and the images contain **no secrets**: configuration comes from `.env.release` at run time.
  - The VM pulls without a token. If the owner prefers private images, the VM gets a read-only token (`read:packages`).
- **Tags:**
  - `sha-<git sha>` for every build on `master`, immutable;
  - `stage2`, a moving tag the deploy follows;
  - `v<date>-<n>` when the owner marks a release.
- **Cleanup:** a scheduled workflow keeps the last 30 `sha-` versions.

### 6.5 Hostname and TLS

| | No domain: **DuckDNS** | **~$10/year domain** (recommended) |
|---|---|---|
| Hostname | `<name>.duckdns.org`: free, sign-in with GitHub or Google [F9] | `app.<domain>` / `staging.<domain>` |
| TLS | Caddy gets Let's Encrypt certificates by HTTP-01 on port 80 | Same, or behind Cloudflare's proxy |
| Reliability | A free hobby service with no SLA; it has had outages | That of the registrar and DNS host (Cloudflare DNS is free) |
| Email authentication (SPF, DKIM, DMARC) | **Impossible**: we don't control the domain's DNS records | Yes (§6.10) |
| Google and Microsoft sign-in | Redirect URIs on `duckdns.org` should register. Once the app is published, Google's consent screen must list a domain we own (unverified for `duckdns.org`) | Clean |
| Stage 1 named tunnel with live progress | No | Yes (`demo.<domain>`) |
| Impression in a pitch | "duckdns" in the address bar | Professional |

**Recommendation: buy a domain** at a registrar that sells at cost: about **$10.44/year for a `.com` at Cloudflare Registrar**, or about $11 at Porkbun [F10]. It is **the one spend this spec recommends**, because it unlocks a stable hostname, authenticated email, clean OIDC registrations and a named tunnel for stage 1.

How to set it up:
- Keep the DNS on Cloudflare (free).
- Point `staging.<domain>` at the VM's reserved IP as **DNS-only** (grey cloud) at first. Caddy then gets its certificates directly, and nothing sits between the browser and Caddy.
- Turning on Cloudflare's proxy later hides the VM's IP and adds free DDoS absorption. In exchange it brings the 100 MB body limit (fine, §4.2) and one more `X-Forwarded-For` hop: `TRUSTED_PROXY_HOPS=2`, with Caddy trusting Cloudflare's published IP ranges.

Until the domain exists, DuckDNS works for everything except authenticated email and a polished OIDC setup.

### 6.6 Networking and hardening

| Control | How |
|---|---|
| **Only 80 and 443 reachable** | **Two layers:** <br>1. The OCI security list allows TCP 80 and 443 from anywhere and **nothing else**, not even 22. <br>2. On the host, Oracle's Ubuntu images ship their own `iptables` rules; the bootstrap replaces them with an `nftables`/`ufw` policy that allows 80, 443 and the Tailscale interface only |
| **Docker doesn't punch holes** | Ports that Docker publishes bypass `ufw`. So only `caddy` publishes ports, and every other service uses `expose` or nothing. The bootstrap checks with `ss -tlnp` that only Caddy and `tailscaled` listen on public interfaces |
| **SSH not on the internet** | **Normal access:** Tailscale SSH (the same free account as stage 1), keys only, `PasswordAuthentication no`, `PermitRootLogin no`. **Break-glass:** the console connection (serial console) in Oracle's web console |
| **Automatic security updates** | `unattended-upgrades` for the security pockets, with an automatic reboot at 04:00 when a kernel update needs one. The stack has `restart: unless-stopped` |
| **fail2ban** | Installed for completeness, with a jail on Caddy's 429s from the auth endpoints if R1 logs them. SSH isn't exposed, so the classic SSH jail has little to do |
| **Secrets file** | `/opt/hireflow/.env.release`, owner `hireflow:hireflow`, mode `0600`. Generated on the VM by R1's generator; never in git or CI. A copy lives in the owner's password manager, because a restore needs it |
| **Non-root everywhere** | The backend and web images run as non-root (E5-01, E5-02). The stack runs under a dedicated `hireflow` user in the `docker` group. That group is effectively root-equivalent, and the runbook says so. Rootless Docker on arm64 Ubuntu is possible, but not worth the friction now |
| **Security headers** | Caddy adds HSTS (a short `max-age` at first), `X-Content-Type-Options` and `Referrer-Policy` to every response; the API's own headers stay (E2 §10) |
| **Rate limits** | The app's limiter (E2 §4.6; it fails open and logs a line). DuckDNS has no edge WAF; with a domain, Cloudflare's free proxy is the optional edge |

### 6.7 Deploy, migrations and rollback

Deploys are **pull-based**, so neither CI nor GitHub ever needs a way into the VM:

```
merge to master ─▶ CI checks ─▶ build amd64 + arm64 natively ─▶ push sha-<sha>, move tag "stage2"
VM: systemd timer every 5 min ─▶ hireflow-deploy:
      resolve ghcr.io/…:stage2 to a digest; same as running? stop
      docker compose pull
      docker compose run --rm migrate            (alembic as hireflow_owner; stop on failure)
      docker compose up -d                       (workers first get 60 s to finish tasks)
      wait for /health and an /api/v2/auth/providers 200 through Caddy
      healthy → record the digest in /opt/hireflow/deployed; ping healthchecks.io
      unhealthy → put the previous digest back, up -d, ping healthchecks.io /fail
```

- **Migrations run before the restart.** That is safe because migrations are expand-only per release (the practice since E0): the old containers keep working on the new schema while the migration runs.
- **Rollback:** `hireflow-deploy --to sha-<previous>` pins a version, and the VM stops following `stage2` until `--follow`. The database is **never** rolled back automatically: a bad migration is fixed forward, or the nightly backup is restored (§6.8).
- **Why not SSH from GitHub Actions:** it would need port 22 open to GitHub's changing IP ranges, or a Tailscale key stored in GitHub. With pulling, the only thing GitHub holds is permission to push images.
- **Promotion** between environments isn't needed yet, because stage 2 is one environment. Stage 2b's VM will follow a different tag (`pilot`), moved by hand when a release is approved.

### 6.8 Backups and restore

| What | How | When |
|---|---|---|
| Postgres | `pg_dump -Fc` as `hireflow_owner` from a one-off container, piped to restic | Nightly at 02:30, and before each migration (by the deploy script) |
| Resume PDFs | A restic backup of MinIO's data volume. The copy is consistent because MinIO writes each file once | Nightly, after the dump |
| `.env.release` | Not backed up by the script: the owner keeps it in a password manager | On change |
| Off-provider target | A **restic** repository on **Cloudflare R2**. Restic encrypts and deduplicates on the VM, and its password lives in the owner's password manager. R2 is free up to 10 GB-month, 1 M Class A and 10 M Class B operations, with free egress [F11] | — |
| On-provider extra | Oracle's boot-volume backup policy, within the 5 free backups | Weekly |

- **Why off-provider:** the biggest risk to a free Oracle account is the account itself: termination, reclamation or a locked login. Backups in the same account would go down with it.
  - R2 needs a Cloudflare account, which the domain brings anyway. Whether R2 asks for a payment method before it can be used is unverified.
  - OCI Object Storage (20 GB free, S3-compatible through a customer secret key) is the fallback target.
- **Retention:** `restic forget --keep-daily 7 --keep-weekly 4 --prune`.
  - With demo data this stays well under 1 GB.
  - At a real customer's 2,000 resumes a month (about 600 MB of PDFs) it would still fit in 10 GB for about a year, and stage 2b comes long before that.
- **Monitoring:** after a successful backup the script pings **healthchecks.io**. A missing ping emails the owner: this is the "dead man's switch", where no news means the backup failed.
- **Restore drill** (in E5-07, then quarterly):
  1. Restore last night's backup **on the laptop**, into a fresh `hireflow-release` project.
  2. Run `check_rls`, `verify_people_applications` and a sign-in.
  3. Record in the runbook how long it took.
- **RPO and RTO, honestly:**
  - **RPO: up to 24 hours** of data, back to the last nightly backup. That is acceptable for demo data. Before real data (stage 2b) it becomes every 6 hours.
  - **RTO: about 2–4 hours** if a new A1 VM can be created: cloud-init, then the bootstrap, then the restore.
  - **If there is no A1 capacity, or the account is gone, the RTO is "until another host exists".** That host is the laptop (stage 1, the same day) or a paid VM (stage 2b, about an hour after deciding to pay).

### 6.9 Monitoring (free)

| What | Tool | Free plan (re-check at sign-up) |
|---|---|---|
| Is the site up? | **UptimeRobot** or **Better Stack**: HTTPS checks on `/login` and `/api/v2/auth/providers`, with email alerts | UptimeRobot: 50 monitors at 5-minute intervals, but its terms reportedly limit the free plan to **non-commercial** use, and newer accounts may get fewer monitors. Better Stack: 10 monitors at 3 minutes, "for personal projects" [F12]. Both are fine for a demo, not for a paying customer |
| Did the backup and the deploy run? | **healthchecks.io**: one check per timer (backup, deploy, disk space) | 20 checks on the free plan (from memory, unverified) |
| The VM's CPU, memory and disk | OCI Monitoring (agent metrics), with an alarm to OCI Notifications email when memory falls toward the 20 % reclamation line or disk use passes 80 % | Free [F3] |
| Stuck resumes | A daily check unit that pings healthchecks.io `/fail` when resumes have sat in `processing` for over 30 minutes | — |
| Logs | `docker compose logs`. Docker's `json-file` driver rotates them (`max-size: 10m`, `max-file: 5` per container), so logs, search terms included, age out within days | — |
| Errors | For now, `docker compose logs backend` piped through `grep -i error`. Sentry's free plan is a later option; it would be another processor of personal data, so decide with E7 | — |

### 6.10 Email

| Option | Needs | Free | Notes |
|---|---|---|---|
| **Gmail SMTP** with an app password, from a dedicated Gmail account | No domain; 2-step verification on that account | Consumer Gmail's daily limit is commonly given as 500; not confirmed [F13] | **The only clean option with no domain:** the mail really comes from Google, so SPF, DKIM and DMARC pass for `@gmail.com`. The sender would look like "HireFlow demo <hireflow.demo@gmail.com>" |
| **Brevo** | A verified sender, and for deliverability a domain with SPF and DKIM | **300 emails/day**, no card [F13] | Good with a domain. Sending "from" a Gmail address through Brevo fails DMARC alignment |
| **Resend** | **A verified domain** to send to anyone; without one, only to your own address | 3,000/month, 100/day, 3 domains [F14] | Developer-friendly |
| **OCI Email Delivery** | An approved sender, and for deliverability a domain with SPF and DKIM | **3,000/month** in the Always Free tier [F3] | Same account as the VM, so it shares its fate |
| Postmark | A domain | 100/month | The best fit for transactional mail later (Appendix A) |

**Recommendation:**
- **Without a domain:** Gmail SMTP from a dedicated account.
- **With the domain:** Brevo (300 a day is plenty), with DKIM, SPF on its Return-Path, and DMARC at `p=none` with reports at first.

Either way, it is `EMAIL_BACKEND=smtp` and the `SMTP_*` settings, with no code change. Mailpit stays on the laptop for stage 1.

### 6.11 AI and personal data

**Gemini's free tier** is what the terms call "Unpaid Services" [F15]:
- Google may use prompts and responses "to provide, improve, and develop" its products, and human reviewers may read them.
- The terms say: **"Do not submit sensitive, confidential, or personal information to the Unpaid Services."**

So stages 1–2 use the free tier **only with R2's fictional demo data**. Even a "test" with a real CV breaks that rule.

**Users in the EEA, Switzerland and the UK:** the terms allow **only Paid Services** when an app is made available to users there [F15].
- A demo where a UK or EU agency's people sign in and upload a resume therefore needs a **paid key**, which is pay-per-use and costs cents for a demo.
- For those demos, the owner either switches the key or shows the already-processed demo data without uploading anything new.

**Before any real candidate data (stage 2b):** a paid-tier key in a billing-enabled project, or E3's gateway with a provider under a data-processing agreement.

### 6.12 Google and Microsoft sign-in

- Sign-in is possible on stage 2 once the hostname is stable.
  - **With a domain:** register `https://staging.<domain>/api/v2/auth/oidc/{google,microsoft}/callback`, as in the README section "Enable Google/Microsoft sign-in".
  - **With DuckDNS:** it works in the Google consent screen's **Testing** mode for listed test users. Publishing the app may not be possible (unverified).
- E5-09 runs the **real-provider check** (an E2 carry-over) with:
  - a Google account;
  - an Entra work account with `xms_edov`, and one without;
  - the invitation path.
- Many Microsoft tenants block consent to apps from unverified publishers. Publisher verification is a stage 2b or 3 concern (Appendix A).

## 7. Stage 2b: the first paid home

When a pilot agency is going to put **real candidates' CVs** in, move to a paid VM. It runs the same stack, the same image (the amd64 tag) and the same scripts, but with a contract and support behind it:

| Provider and plan (Germany/Finland) | vCPU / RAM / disk | €/month incl. IPv4, excl. VAT | Notes |
|---|---|---|---|
| **Hetzner CX33** (recommended) | 4 shared x86 / 8 GB / 80 GB | **€8.99** | Room for the stack and for growth. Automated backups add 20 % of the price, about €1.80 |
| Hetzner CX23 | 2 / 4 GB / 40 GB | €5.99 | Tight for the stack (§4.1) |
| Hetzner CAX21 (arm64) | 4 Ampere / 8 GB / 80 GB | €10.99 | Runs the same arm64 images as Oracle |

These prices come from a calculator page last updated on 2026-10-20, after Hetzner's April and June 2026 price rises. The cheap CX and CAX plans are listed for Germany and Finland only [F16]. Check hetzner.com when ordering.

All in (VM, backups and the domain) this is **about €11–15 a month**, against $0 for stage 2 and about $300 for stage 3. Hetzner is an EU company with EU data centres and a GDPR data-processing agreement, which suits real personal data. The real-data checklist (§8.3) gates the move.

## 8. Security

### 8.1 E2 carry-overs

| Carry-over | Where it is handled |
|---|---|
| SSE streams re-check the session every 60 s | E5-03, before stage 1 is shown to anyone |
| No default Flower credentials | Flower isn't in the release stack (§4.1) |
| No default MinIO or database credentials, no template `SECRET_KEY` | R1's generated `.env.release`; the settings refuse template values (E2-11, extended in E5-01) |
| Mailpit for development only | Stage 1 only, and local; stage 2 uses real SMTP (§6.10) |
| A real Google and Microsoft sign-in check | E5-09, on stage 2 |
| Search terms in the access log | The uvicorn access log is off, Docker rotates the logs, and no logs are shipped anywhere (§6.9) |
| Rate-limiter fail-open | Stays fail-open; the log line is watched (E5-10) |
| One origin; the proxy redirect needs one host | Caddy routes `/api`, and the frontend is built for the same origin (E5-02) |
| Client IP behind proxies | `TRUSTED_PROXY_HOPS` (E5-01) |
| Per-prefix bucket policies | Not applicable on MinIO with one app credential; revisit in stage 3 (Appendix A) |
| Undeliverable email | Bounce handling is decided with the provider, once there is a domain (E5-08) |

### 8.2 Secrets

- **One file per host,** `.env.release`, generated on that host and readable only by the `hireflow` user. It is never in git, CI or an image; a copy is kept in the owner's password manager.
- **The restic password and the R2 access key** are in that file too, and their copies in the password manager are the only way to read the backups. The runbook says so in bold.
- **Rotation:** regenerate one value and restart the services that use it. Database passwords also need `make db-roles` (R1's or E2's role script).

### 8.3 Before real candidate data (the stage 2b gate)

- [ ] A paid VM with a provider DPA (§7), with the data in a region the customer accepts.
- [ ] A paid AI key, or E3's gateway (§6.11).
- [ ] Our own domain with SPF, DKIM and DMARC (§6.10), and OIDC registrations for that domain.
- [ ] Backups every 6 hours, off-provider, with a restore rehearsed on that host.
- [ ] A privacy notice for the agency that states:
  - the processors used: host, email, AI, backup storage;
  - retention: backups keep 7 daily and 4 weekly copies, and logs rotate within days;
  - deletion: deleting a campaign or an application removes its PDFs, and backups keep them until they age out.
- [ ] TOTP MFA for agency users (a backlog item from E2 §15 Q3: required before the first paying customer).
- [ ] Monitoring on plans whose terms allow commercial use.

## 9. Cost

| Stage | Monthly | Yearly | What is included |
|---|---|---|---|
| 1 · Laptop + tunnel | **$0** | — | A free Tailscale account, or no account at all for a quick tunnel |
| 2 · Oracle Always Free | **$0** | **~$10.44** for a `.com` (recommended, optional) [F10] | **Oracle:** VM, storage, egress, Object Storage, monitoring, email. **Others' free tiers:** R2, GHCR, GitHub's arm64 runners (public repository), UptimeRobot or Better Stack, healthchecks.io, Brevo or Gmail |
| Gemini on stages 1–2 | $0: free tier, fictional data, users outside the EEA/UK | — | A paid key for EEA/UK demos costs cents per demo (not estimated) |
| 2b · Paid VM | **~€11–15**: Hetzner CX33 €8.99, backups ~€1.80, the domain [F16] | — | Plus a paid AI key at real volume: roughly $15–25/month for 2,000 resumes (Appendix A) |
| 3 · Managed GCP | **~$300–315** for staging and production, plus email and AI | — | Appendix A.5 |

**Ways "free" can still cost money:**
- **Upgrading Oracle to Pay-As-You-Go** makes anything outside Always Free billable. Create only the resources listed in §6.2, and if the account is ever upgraded, add a $1 budget alert at the same time.
- **Oracle's sign-up asks for a card** to verify identity. Always Free resources are not charged.
- **Cloudflare R2** bills above its free tier. Our backups are far below it.

## 10. To confirm with R1's findings

R1 (`r1-release-stack`) builds the stack that stages 1, 2 and 2b run. Before E5-04, E5-05 and E5-06 start, read its PR and confirm or adapt:

1. **Caddy:**
   - a second, plain-HTTP site block bound to `127.0.0.1:8088`, with the same routes, for tunnels (§5.1);
   - a TLS mode switchable by environment: the local CA for `hireflow.localhost`, ACME for a public hostname;
   - the site address as a variable.
2. **Proxy headers:** what `X-Forwarded-For` and `X-Forwarded-Proto` uvicorn receives behind Caddy, and behind a tunnel plus Caddy; and that no redirect points at `http://` (§5.1; `TRUSTED_PROXY_HOPS` in §4.2).
3. **The one-origin frontend build:** the `NEXT_PUBLIC_API_URL` value used, how `proxy.ts` behaves, and whether the image works on a second hostname without a rebuild (§4.2).
4. **Images from a registry:** can the release Compose file take `image: ghcr.io/…:${HIREFLOW_TAG}` instead of `build:`, so the VM pulls rather than builds (§6.4)?
5. **Memory per service,** idle and during a 50-resume upload: does the stack fit 12 GB (Oracle) and 8 GB (Hetzner CX33) with headroom (§4.1)?
6. **Ports and lifecycle:** only Caddy publishes ports (§6.6); the restart policies; `stop_grace_period` for the workers; the log-rotation options.
7. **The secret generator** also runs on Linux (the VM), not only from the Windows laptop; and the list of values it generates (§8.2).
8. **SSE through Caddy:** the pings, no buffering, reconnects; later, through the tunnel too.
9. **Upload body limits** through Caddy, and how a 50-file drop behaves (§4.2).
10. **Settings that broke under `APP_ENV=staging`,** and how email is switched from Mailpit to a real SMTP server.
11. **`seed_demo` (R2) and `make db-roles`** inside the release stack, since both run on the VM too.
12. **Non-root images,** and the production `web` image (§4.2).

## 11. Plan (Sprints 10–11)

| Ticket | Title | Size | Sprint |
|---|---|---|---|
| E5-01 | Backend ready for any host: client IP, `DEBUG`, pool sizes, visibility timeout, upload 413, log severity, access log, non-root image | L | 10 |
| E5-02 | Frontend on one origin, uploads batched by size, production web image | S | 10 |
| E5-03 | SSE streams re-check the session every 60 s | M | 10 |
| E5-04 | Stage 1: laptop demo over a tunnel (`make demo-up`) | S | 10 |
| E5-05 | Multi-arch images on GHCR from CI (native amd64 and arm64) | M | 10 |
| E5-06 | Stage 2: the Oracle VM (cloud-init, bootstrap, hardening, hostname, TLS, stack up) | L | 10 |
| E5-07 | Stage 2: pull-based deploy and encrypted off-provider backups, with a restore drill | M | 10 |
| E5-08 | Email for real: Gmail SMTP, or Brevo with domain authentication | S | 11 |
| E5-09 | Google and Microsoft sign-in with real accounts on stage 2 | S | 11 |
| E5-10 | Operations on one VM: monitoring, alarms, reclamation guard, runbook | M | 11 |
| E5-11 | Rebuild drill and stage 2 launch check; close stages 1–2 | M | 11 |
| E5-12 | The real-data gate and the stage 2b plan, ready to run | S | 11 |

**Sprint 10 goal:** the laptop demo works over a tunnel, and the Oracle VM serves HireFlow on a public HTTPS URL with nightly backups.
- E5-01, E5-02, E5-03 and E5-05 start on day one: code and CI.
- E5-04 follows R1.
- E5-06 needs the owner's Oracle account (§13 decisions 2 and 3) and E5-05's images.
- E5-07 follows E5-06.

**Sprint 11:**
- E5-08, E5-09 and E5-10 run in parallel.
- E5-11 comes after them.
- E5-12 can run alongside.

### E5-01 · Backend ready for any host
**Size:** L  ·  **Branch:** `e5-01-backend-any-host`  ·  **Depends on:** — (R1 findings 2, 5, 6, 9)

**Goal:** The backend behaves correctly behind Caddy, tunnels and, later, cloud load balancers, and its image is fit to deploy.

**Acceptance criteria**
- [x] Client IP taken from `X-Forwarded-For` at `TRUSTED_PROXY_HOPS` from the right (default 0 in development) and used by the rate limiter and the audit events; tests with forged headers.
- [x] `DEBUG=true` and the `.env.example` database and SMTP values are refused outside development; pool sizes are settings; tests.
- [x] `broker_transport_options.visibility_timeout` set from the measured longest task and retry countdown (or the countdowns capped), and documented in `celery_app`.
- [x] A request body over `MAX_UPLOAD_REQUEST_MB` gets a 413 problem before it is read.
- [x] Log lines carry `severity`; `test_secrets_in_logs` still passes.
- [x] `backend/Dockerfile` has a non-root user and a compiler only in a builder stage. The release stack runs uvicorn with `--no-access-log` and the proxy settings above.
- [x] Compose (development), CI and the E2E stack are unchanged and green.

**Concept to learn:** trust chains of proxy headers; twelve-factor configuration; why task queues redeliver.

### E5-02 · Frontend on one origin
**Size:** S  ·  **Branch:** `e5-02-frontend-one-origin`  ·  **Depends on:** — (R1 findings 3, 9, 12)

**Goal:** One `web` image serves any hostname and never sends an upload a proxy would refuse.

**Acceptance criteria**
- [x] A same-origin mode: requests go to relative `/api/v2/…`, `proxy.ts` treats the API as being on the page's host, and the `/api` rewrite exists only for an absolute API URL. Tests for both modes; development unchanged.
- [x] Drops are split by total size (≤ `MAX_UPLOAD_REQUEST_MB`) as well as by count; the dropzone text says so; tests.
- [x] The production web image (R1's, or `Dockerfile.e2e` hardened to run as non-root) builds without environment-specific arguments, and a test serves it on two hostnames.

**Concept to learn:** build-time vs run-time configuration in Next.js; "build once, deploy anywhere".

### E5-03 · SSE streams re-check the session
**Size:** M  ·  **Branch:** `e5-03-sse-recheck`  ·  **Depends on:** —

**Goal:** An open event stream ends within a minute of its session ending, its membership being deactivated or its campaign leaving the user's scope (E2 spec §6.3; backlog).

**Acceptance criteria**
- [x] Every 60 s, on the keep-alive tick, the stream re-authenticates the session and re-checks the campaign's scope, holding a pooled connection only for that check, and closes when either fails.
- [x] `tests/tenancy/test_sse_tenant`: logout, idle expiry, deactivation and a client-scope change each close an open stream at the next check; no connection is held between checks.
- [x] The backlog item is removed, and E2 spec §10's gap note points here.

**Concept to learn:** authorization for long-lived connections; cancelling async generators.

### E5-04 · Stage 1: laptop demo over a tunnel
**Size:** S  ·  **Branch:** `e5-04-laptop-tunnel`  ·  **Depends on:** R1 merged (finding 1), E5-02

**Goal:** One command publishes the release stack on a public HTTPS URL for a demo.

**Acceptance criteria**
- [ ] Caddy's tunnel-only site on `127.0.0.1:8088`, done with R1.
- [ ] `make demo-up TUNNEL=funnel|quick` and `make demo-down` (§5.3), including `.env.demo` with the three origin settings and the restart of the backend services.
- [ ] Shown working from a phone on mobile data: a password sign-in, a campaign, and an upload with live progress (Funnel). The quick tunnel's missing live progress is noted.
- [ ] A README section "Demo from your laptop", with the Windows steps (installing Tailscale, power settings).

**Concept to learn:** reverse tunnels; where TLS ends; why the `Origin` must match.

### E5-05 · Multi-arch images on GHCR
**Size:** M  ·  **Branch:** `e5-05-multiarch-images`  ·  **Depends on:** E5-01 and E5-02 for the hardened Dockerfiles (it can start before them)

**Goal:** Every merge to `master` publishes amd64 and arm64 images of the backend and the web app that any stage can pull.

**Acceptance criteria**
- [x] `.github/workflows/images.yml`:
  - native builds on `ubuntu-latest` and `ubuntu-24.04-arm`, pushed by digest;
  - the digests merged into one multi-arch tag `sha-<sha>`, and `stage2` moved;
  - BuildKit cache; actions pinned to commit SHAs; `permissions: packages: write` only in this workflow.
- [ ] The images are public on `ghcr.io` and contain no secrets: a check greps the image's environment and filesystem for known secret names.
  - [x] The check: `scripts/check-image-secrets.sh`, on every build of both architectures.
  - [ ] Public: the owner's one-time step after the first run on `master` (README "Images on GHCR").
- [x] On the arm64 runner, CI runs `docker run --platform linux/arm64 … python -c "import fitz, argon2, cryptography, asyncpg"` and `tesseract --version`, and both pass.
- [x] A scheduled cleanup keeps the last 30 `sha-` versions.

**Concept to learn:** multi-architecture images and manifests; native vs emulated builds.

### E5-06 · Stage 2: the Oracle VM
**Size:** L  ·  **Branch:** `e5-06-oracle-vm`  ·  **Depends on:** E5-05; owner decisions §13 (2) the account, (3) the region, (4) a domain or DuckDNS

**Goal:** HireFlow runs on the Oracle Always Free VM at a public HTTPS URL, hardened, with fictional demo data.

**Acceptance criteria**
- [ ] `infra/vm/cloud-init.yaml` and `infra/vm/bootstrap.sh` (idempotent; the PR shows two runs) set up:
  - a `hireflow` user, Docker and the Compose plugin;
  - the firewall rules of §6.6;
  - unattended upgrades and fail2ban;
  - Tailscale with SSH, and hardened SSH;
  - Docker log rotation and a swap file.
- [ ] `infra/vm/README.md` lists the console steps in order: the VCN wizard, a security list with only 80 and 443, a reserved IP, A1 with 2 OCPU and 12 GB, Ubuntu 24.04, a 100 GB boot volume, cloud-init. It also says what to do on "out of host capacity".
- [ ] DNS (DuckDNS, or `staging.<domain>` on Cloudflare as DNS-only) and Caddy with Let's Encrypt; SSL Labs grade A; HSTS set.
- [ ] The release stack runs from GHCR images (`HIREFLOW_TAG`), with `.env.release` generated on the VM; `make db-roles` and `migrate` run; `check_rls` is OK; R2's `seed_demo` is loaded.
- [ ] An external port scan shows only 80 and 443 open, and `ss -tlnp` on the VM shows only Caddy and `tailscaled` on public interfaces.
- [ ] A sign-in, an upload processed with live progress, and a logout all work from a phone.

**Concept to learn:** cloud-init; host firewalls vs Docker; ACME HTTP-01; what an Always Free tenancy contains.

### E5-07 · Stage 2: deploy and backups
**Size:** M  ·  **Branch:** `e5-07-vm-deploy-backups`  ·  **Depends on:** E5-06

**Goal:** New `master` builds reach the VM by themselves, a bad one rolls back, and every night an encrypted backup leaves Oracle.

**Acceptance criteria**
- [ ] `hireflow-deploy` (a script and a systemd timer) does the steps of §6.7: pull, a dump before migrating, migrate, start, health check, and an automatic return to the previous digest on failure. It also takes `--to <tag>` and `--follow`. Demonstrated with a deliberately failing release.
- [ ] `hireflow-backup` (a script and a timer) sends `pg_dump` and MinIO's data to a restic repository on R2 (or OCI Object Storage), applies the `forget --prune` policy, and pings healthchecks.io.
- [ ] **Restore drill** on the laptop from the VM's backup, checked with `check_rls`, `verify_people_applications` and a sign-in; the time taken is recorded.
- [ ] Runbook `docs/runbooks/vm-operations.md`: deploy, pin and roll back, restore, rotate a secret, and where the restic password lives.

**Concept to learn:** pull-based deployment; encrypted, deduplicated backups; an RPO and RTO you have actually measured.

### E5-08 · Email for real
**Size:** S  ·  **Branch:** `e5-08-email`  ·  **Depends on:** E5-06; owner decision §13 (5)

**Goal:** Invitations and password resets from stage 2 arrive in real inboxes.

**Acceptance criteria**
- [ ] **Without a domain:** Gmail SMTP from a dedicated account with an app password. **With the domain:** Brevo with DKIM, SPF (Return-Path) and DMARC at `p=none` with reports. Credentials only in `.env.release`.
- [ ] An invitation and a password reset to the owner's address arrive and work, and Gmail's "Show original" shows the SPF, DKIM and DMARC results expected for the chosen option.
- [ ] The backlog's "undeliverable email" item is updated with what the provider offers (bounce webhooks or not).

**Concept to learn:** SPF, DKIM, DMARC and alignment; why email needs a domain.

### E5-09 · Google and Microsoft sign-in with real accounts
**Size:** S  ·  **Branch:** `e5-09-oidc-real`  ·  **Depends on:** E5-06 (a stable hostname)

**Goal:** Real Google and Microsoft accounts sign in on stage 2, closing E2's real-provider carry-over.

**Acceptance criteria**
- [ ] Registrations for stage 2's hostname: a Google consent screen in Testing mode with the owner's accounts as test users, and a Microsoft multitenant app with `email` and `xms_edov`. The secrets go in `.env.release`.
- [ ] Tried with a Google account, an Entra work account with `xms_edov`, one without it, and the invitation path. Findings go in the PR and, if needed, the backlog.
- [ ] README's "Enable Google/Microsoft sign-in" gets an example with a deployed hostname.

**Concept to learn:** OAuth client registration, consent screens, redirect-URI matching.

### E5-10 · Operations on one VM
**Size:** M  ·  **Branch:** `e5-10-vm-operations`  ·  **Depends on:** E5-07

**Goal:** If stage 2 breaks, is about to be reclaimed or stops backing up, the owner hears about it by email.

**Acceptance criteria**
- [ ] Uptime monitors (UptimeRobot or Better Stack) on `/login` and `/api/v2/auth/providers`, and healthchecks.io checks for the backup, the deploy, disk space and stuck resumes. Each alert fired once and was received.
- [ ] OCI Monitoring alarms to OCI Notifications email: memory near the 20 % reclamation line, disk over 80 %, CPU pegged.
- [ ] The stuck-resume check (§6.9) runs, and the `ratelimit_unavailable` log line is watched (a grep in the check unit).
- [ ] The runbook covers "the VM was reclaimed / the account is locked": restore on the laptop, then on a paid VM.

**Concept to learn:** black-box vs white-box monitoring; dead man's switches.

### E5-11 · Rebuild drill and stage 2 launch check
**Size:** M  ·  **Branch:** `e5-11-rebuild-drill`  ·  **Depends on:** E5-08, E5-09, E5-10

**Goal:** Prove that stage 2 can be rebuilt from scratch, review it against this spec, and close stages 1–2 of E5.

**Acceptance criteria**
- [ ] **Rebuild drill:** a second A1 VM, or the same one recreated within the free allowance, built from cloud-init, the bootstrap and the latest backup, with DNS switched over and the time recorded. If capacity prevents it, the drill runs on the laptop and that is recorded as a finding.
- [ ] **Security review:** a port scan, SSH reachable only through Tailscale, the headers, the secrets file's permissions, the image contents, and every row of the E2 carry-over table (§8.1) done.
- [ ] Spec §12 checked, the roadmap updated (by the coordinator), and ADRs 0011 and 0012 accepted with implementation notes.

**Concept to learn:** game days; infrastructure you recreate rather than repair.

### E5-12 · The real-data gate and the stage 2b plan
**Size:** S  ·  **Branch:** `e5-12-real-data-gate`  ·  **Depends on:** —

**Goal:** When a pilot agency says yes, moving to a paid VM with real data is a checklist and a restore, not a design session.

**Acceptance criteria**
- [ ] `docs/runbooks/stage-2b.md`: order a Hetzner VM (or the owner's choice), run the same bootstrap on amd64, restore, switch DNS, and work through the §8.3 checklist with an owner and evidence for each item.
- [ ] The bootstrap and deploy scripts make no Oracle-specific assumptions (checked by reading them); the Oracle-only steps live in `infra/vm/oracle.md`.
- [ ] A draft privacy notice listing the processors, retention and deletion figures (§8.3), for the owner to adapt.

**Concept to learn:** portability as a design goal; what a list of data processors is.

## 12. Definition of done for E5 (stages 1–2)

- [ ] `make demo-up` publishes the release stack on a public HTTPS URL from the laptop, and live progress works on the recommended tunnel.
- [ ] The Oracle VM serves HireFlow on a public HTTPS URL with fictional demo data. Only ports 80 and 443 are reachable, and SSH is not exposed.
- [ ] CI builds amd64 and arm64 images on every merge. A pull-based timer deploys them to the VM and rolls back automatically on a failed health check.
- [ ] Nightly encrypted backups leave Oracle. A restore was rehearsed and timed, and a rebuild from scratch was rehearsed (or what blocked it was recorded).
- [ ] The uptime monitor and the backup dead man's switch reach the owner.
- [ ] No default or template credential exists anywhere. The app runs as `hireflow_app`, and `check_rls` is OK on the VM.
- [ ] Every E2 carry-over (§8.1) is done.
- [ ] The stage 2b gate (§8.3) and its runbook exist, so real data can follow a checklist.
- [ ] ADRs 0011 and 0012 are accepted.

## 13. Decisions for the owner

Only the owner can answer these; each has a recommendation. E5-06 needs decisions 2 and 3. The domain (4) can come later, but it improves several tickets.

1. **Stage 1 tunnel.** *Recommendation:* a free **Tailscale** account and Funnel: the URL is stable and live progress works. The Cloudflare quick tunnel needs no account at all, but live progress doesn't work on it, so keep it as the fallback.
2. **Oracle Cloud account.** Sign-up asks for a card to verify identity; Always Free resources are not charged.
   *Recommendation:* sign up as **Always Free only**, with a dedicated email address and 2-step verification.
   - **Don't upgrade to Pay-As-You-Go now.** It reportedly helps with capacity and reclamation, but it makes mistakes billable.
   - Reconsider only if capacity or reclamation actually causes trouble, and then add a $1 budget alert at the same time.
3. **Home region.** It is permanent.
   *Recommendation:* a region near the target market with a reputation for A1 capacity.
   - Big regions such as Frankfurt, London and Ashburn are commonly reported full (anecdotal).
   - For Europe, a less busy region such as Stockholm, Milan, Marseille or Madrid. For India, Hyderabad over Mumbai.
   - The real test is creating the VM within the first hour after sign-up.
4. **A domain (~$10.44/year).** *Recommendation:* **yes**, at Cloudflare Registrar, with the DNS on Cloudflare. It gives:
   - a stable `staging.<domain>`;
   - authenticated email (Brevo);
   - clean Google and Microsoft registrations;
   - a named tunnel `demo.<domain>` with live progress;
   - a professional URL in pitches.

   Without it, use DuckDNS and Gmail SMTP.
5. **Email.** *Recommendation:* with a domain, **Brevo**'s free plan (300 a day). Without one, a dedicated Gmail account with an app password.
6. **Backup destination.** *Recommendation:* **Cloudflare R2**: it is off-provider, free up to 10 GB, and uses the same Cloudflare account as the domain. Fall back to OCI Object Storage only if R2 asks for something the owner won't give.
7. **AI key.** *Recommendation:*
   - Gemini's free tier on stages 1–2, only with fictional data and users outside the EEA/UK.
   - A paid key (cents per demo) for demos to EU or UK agencies.
   - A paid key always, before any real candidate data.
8. **The real-data rule.** *Recommendation:* **never put real candidate CVs on stages 1–2.** The first pilot moves to stage 2b (Hetzner CX33, about €11–15/month) with a paid AI key, after the §8.3 checklist.
9. **Monitoring accounts.** *Recommendation:* free **Better Stack** (or UptimeRobot) and **healthchecks.io** accounts on the owner's email.
   - Read their terms on commercial use.
   - Move to a paid or self-hosted option at stage 2b.

## 14. Risks

| Risk | Likelihood | What happens | Mitigation |
|---|---|---|---|
| **No A1 capacity** when creating (or recreating) the VM | Medium to high in popular regions | Stage 2 can't start, or can't be rebuilt | A less busy home region (§13); retrying other availability domains; the laptop (stage 1) and a paid VM (stage 2b) as fallbacks; the images are multi-arch |
| **Idle reclamation** | Low while memory stays above 20 % | The VM is stopped or deleted | A memory alarm (E5-10); nightly off-provider backups; the rebuild script |
| **The free tier's terms change** (Oracle halved A1 in June 2026 without notice [F4]) | Medium over a year | Less capacity, a forced resize, or an exit | The stack fits in less (R1 measures it); stage 2b is planned and scripted |
| **The Oracle account is locked or terminated** (fraud checks are known to hit free accounts) | Low to medium, and sudden | Everything on Oracle goes at once, including any backups kept there | Backups **off Oracle** (R2); `.env.release` in the password manager; the restore drill |
| **Single point of failure:** one VM, one disk, one zone | Certain | Downtime until a restore | Accepted for demos (§6.8 RPO/RTO); stage 3 when it matters |
| **The owner is the only operator** | Certain | Alerts at bad times; the knowledge sits in one head | A runbook for every routine action; automatic updates and deploys; nothing that needs daily care |
| **Real candidate data on a free tier** (a "quick test" with a real CV) | Medium: a human slip | Personal data on services without a DPA, and the Gemini free tier may use it for training | The rule in §13 (8); fictional seed data only; the stage 2b gate |
| **Gemini's free tier with EEA/UK users** | Medium | A breach of the terms | A paid key for those demos (§6.11) |
| **A quick tunnel without SSE** surprises a demo | Medium | Progress doesn't update live | Funnel or a named tunnel by default; the fallback is documented |
| **DuckDNS outage** | Low to medium | The site is unreachable by name | Buy the domain |
| **Docker publishes a port past the firewall** | Medium: an easy mistake | An internal service on the internet | Only Caddy publishes; the bootstrap and the launch check scan for it |
| **A free monitoring plan disallows commercial use** | Certain for some | It must change when there is a customer | Listed in the stage 2b gate |
| **The laptop sleeps or the network drops during a pitch** | Medium | A dead demo | Stage 2 becomes the default demo URL once it exists; stage 1 stays for offline or special demos |

## 15. Sources

All read on 2026-11-30 unless stated. "Unverified" in the text marks anything no source below confirms.

- **[F1]** Tailscale Funnel: https://tailscale.com/kb/1223/funnel (available on all plans; ports 443, 8443 and 10000; TLS ends on the node; "non-configurable bandwidth limits").
- **[F2]** Cloudflare Quick Tunnels: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/ (no account; 200 in-flight requests; **no SSE**; no uptime guarantee; for testing).
- **[F3]** Oracle Always Free resources: https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm. Covers:
  - A1 at 2 OCPU / 12 GB, 1,500 OCPU-hours and 9,000 GB-hours;
  - 200 GB of block storage and 5 backups;
  - 20 GB of Object Storage and 50,000 requests; 10 TB of egress;
  - the idle-reclamation criteria, the home region, and the capacity advice;
  - Email Delivery at 3,000 a month, Notifications, Vault.
- **[F4]** InfoQ, 2026-07-03, https://infoq.com/news/2026/07/oracle-cloud-free-tier-limits/: A1 halved from 2026-06-15 without an announcement; support emails reportedly kept 4/24 for Pay-As-You-Go; no official clarification. For Pay-As-You-Go and reclamation there are only community reports (Oracle community threads, Hacker News comments found by search).
- **[F5]** Docker Hub and GHCR manifests, queried directly on 2026-11-30 (arm64 entries for every image in §6.3); `backend/uv.lock` and `frontend/package-lock.json` in this repository.
- **[F6]** Cloudflare limits:
  - a 100 MB request body on Free: https://developers.cloudflare.com/workers/platform/limits and the 413 troubleshooting page;
  - a 120 s proxy read timeout: https://developers.cloudflare.com/fundamentals/reference/connection-limits/ (some pages and third parties say 100 s).
- **[F7]** GitHub arm64 hosted runners:
  - generally available for public repositories on 2025-08-07: https://github.blog/changelog/2025-08-07-arm64-hosted-runners-for-public-repositories-are-now-generally-available/;
  - in private repositories since 2026-01-29, counted against the minutes: https://github.blog/changelog/2026-01-29-arm64-standard-runners-are-now-available-in-private-repositories.
- **[F8]** GitHub Packages billing: https://docs.github.com/en/billing/concepts/product-billing/github-packages (public packages free; container storage and bandwidth currently free, with notice before any change; private quota 500 MB and 1 GB of transfer on the Free plan).
- **[F9]** DuckDNS FAQ: https://www.duckdns.org/faqs.jsp (free dynamic DNS, updates over HTTP, sign-in with GitHub, Google and others; no uptime figures).
- **[F10]** Domain prices: Porkbun's calculator, https://porkbun.com/about/domain-cost-calculator/com, and 2026 comparisons such as https://dev.to/devtoolpicks/best-domain-registrars-for-indie-hackers-in-2026-cloudflare-vs-porkbun-vs-namecheap-2ebm: a `.com` costs about $10.44 at Cloudflare (at cost) and about $11.06–11.08 at Porkbun.
- **[F11]** Cloudflare R2 pricing: https://developers.cloudflare.com/r2/pricing/ (10 GB-month, 1 M Class A and 10 M Class B operations, free egress; Standard storage only).
- **[F12]** UptimeRobot and Better Stack free plans, from 2026 comparisons such as https://dev.to/r0tten0x/uptimerobot-free-plan-in-2026-the-limits-thatll-actually-bite-you-445g:
  - UptimeRobot: 50 monitors at 5 minutes; non-commercial terms since 2024 and smaller limits for new accounts are reported.
  - Better Stack: 10 monitors at 3 minutes, "for personal projects" (one source).
  - healthchecks.io: 20 free checks, from memory, unverified.
- **[F13]** Email limits:
  - Brevo free SMTP: https://www.brevo.com/free-smtp-server/ (300 a day, no card).
  - Gmail: Google's Workspace limits page, https://knowledge.workspace.google.com/admin/gmail/gmail-sending-limits-in-google-workspace (2,000 a day for Workspace). The 500-a-day figure for consumer Gmail is unverified.
- **[F14]** Resend: https://resend.com/docs/knowledge-base/403-error-resend-dev-domain (without a verified domain, mail goes only to your own address) and https://www.resend.com/changelog/three-domains-on-the-free-tier. The 3,000 a month and 100 a day come from 2026 comparisons.
- **[F15]** Gemini API Additional Terms: https://aistudio.google.com/docs/terms.
  - Unpaid Services: content used to improve products, human review, "Do not submit sensitive, confidential, or personal information".
  - Paid Services: not used for improvement.
  - EEA, Switzerland and UK: only Paid Services for apps made available to users there.
- **[F16]** Hetzner Cloud prices: https://costgoat.com/pricing/hetzner, last updated 2026-10-20 (CX23 €5.99, CX33 €8.99, CAX11 €6.49, CAX21 €10.99, including IPv4 and excluding VAT; Germany and Finland). Consistent with https://agentdeals.dev/hetzner-pricing-2026 after the April and June 2026 rises. Backups at 20 % of the server price is from memory, unverified.
- The Google Cloud sources for Appendix A are [S1]–[S17] in A.6.

---

## Appendix A. Stage 3: managed Google Cloud, when revenue pays for it

This is the design first merged in #70, condensed. It remains the target once customers pay for it.
- The code changes it found are now in §4.2, because they apply on any host.
- The decisions below are proposals, to be revisited when this stage starts.
- Prices are list prices read in October and November 2026.

### A.1 Architecture

```
Browser ─▶ Global external HTTPS load balancer (managed cert, HSTS, Cloud Armor rate limits)
             ├─ /api/*  → Cloud Run service api  (FastAPI + SSE; timeout 3600 s; min 1 in prod)
             └─ /*      → Cloud Run service web  (Next.js standalone; min 1 in prod)
Cloud Run worker pool  worker  (Celery on all three queues; 1 instance; GA since 2026-04)
Cloud Run jobs: migrate, db-bootstrap, purge (Cloud Scheduler replaces beat), stuck, ops
Private VPC: Cloud SQL Postgres 16 (Enterprise, private IP, PITR) · Memorystore Redis Basic 1 GB (AUTH+TLS)
GCS bucket (native client, no keys) · Secret Manager · Artifact Registry · Logging/Monitoring/Error Reporting
Projects: hireflow-shared (registry, Terraform state, workload identity pool) · hireflow-staging · hireflow-prod
```

### A.2 Key decisions and trade-offs

| Area | Proposal | Trade-off / why |
|---|---|---|
| Compute | Cloud Run services, one worker pool and jobs | No servers, but a fixed worker count. SSE streams are cut at 60 min (EventSource reconnects), and uploads are limited to 32 MiB per HTTP/1 request [S2] |
| Rejected | GKE Autopilot (too much for three workloads); a VM per environment (that is stage 2b) | — |
| Beat | Cloud Scheduler runs a job that does `celery call identity.purge_expired` | No singleton process |
| Database | Cloud SQL 16: private IP, `sslmode=require`, 7 days of PITR, backups kept in the region. Staging on `db-g1-small`; production on a zonal `db-custom-1-3840`, with HA from the first contract that has an SLA | Shared-core tiers have no SLA [S6] |
| RLS roles | Created **with SQL by a `db-bootstrap` job**, not by Terraform: <br>• Users created through Cloud SQL join `cloudsqlsuperuser`, with `CREATEROLE` and `CREATEDB` [S10]. <br>• `roles.sql` needs a variant, because PostgreSQL 16 lets only a superuser name `SUPERUSER` in `ALTER ROLE` [S11]. <br>• The job creates `vector`, since only `cloudsqlsuperuser` members can [S9]. <br>• It creates the database with `OWNER hireflow_owner`, after `GRANT hireflow_owner TO postgres WITH INHERIT FALSE, SET TRUE` | Keeps ADR 0009's design intact |
| Database auth | Passwords in Secret Manager; IAM database authentication later | IAM users would need role membership, and migrations would need `SET ROLE` |
| Redis | Memorystore for Redis, Basic, 1 GB, with AUTH and TLS | Valkey is cheaper, but its networking is PSC-only, and its hourly IAM tokens can't be refreshed by Celery [S13–S15] |
| Storage | GCS with the native client (no HMAC keys), and an IAM condition that limits every identity to `agencies/` keys | Replaces the "per-prefix bucket policies" item |
| Edge | One load balancer per environment; Cloud Armor throttles per IP, OWASP rules in preview | About $18 + $10 a month per environment |
| Infrastructure as code | Terraform with small modules of our own and state in GCS. Terraform owns the configuration and the pipeline owns the images (`ignore_changes` on the image) | ADR 0012 |
| CI/CD | GitHub Actions with Workload Identity Federation (no keys). Build once, migrate as a job, then deploy worker → api → web by digest. Production promotes the same digests after approval; rollback sends traffic back to the previous revision | — |
| Logs | Request logs, which contain `q=`, in a regional bucket kept 14 days; app logs kept 30 days; Error Reporting | — |
| Email | Postmark (with bounce webhooks), and a separate staging server | About $15 a month |

### A.3 First steps when this stage starts

1. Re-read the pricing and limits, which will have changed.
2. Create the RLS roles with the bootstrap job.
3. Restore stage 2b's backup into Cloud SQL (`pg_restore` as `hireflow_owner`, then `check_rls`).
4. Copy the PDFs into GCS under the same keys.
5. Switch DNS.

The tickets from the first version of this spec are the starting list: GCP foundation, data layer, services and edge, pipeline, observability, production, launch check. See the version of this file merged in #70.

### A.4 To verify then

- SSE through the global load balancer with a serverless NEG under concurrency: a report from 2026-05 of dropped streams is still unanswered [S8].
- `rolbypassrls` and the memberships of `postgres` on Cloud SQL.
- Valkey vs Redis pricing in the chosen region.
- Whether Cloud SQL Studio works with a private IP only.

### A.5 Monthly cost

List prices for `europe-west1`, for one agency with 10 users and 2,000 resumes a month:

| | $/month |
|---|---|
| Production, Google Cloud: Cloud Run api ~29, web ~12, worker pool ~36, jobs ~2, Cloud SQL ~54, Memorystore ~36, load balancer 18–26, Cloud Armor ~10, other ~4 | **~200–210** (+~52 with Cloud SQL HA) |
| Staging, asleep at nights and weekends (always on: ~140–147) | **~95–105** |
| Shared (registry, state) | ~1 |
| Email (Postmark) | 15 |
| Gemini (2,000 resumes, rough) | 15–25 |
| **Total** | **~330–355** |

About $130 of it is fixed whatever the traffic: Redis, the two load balancers and Cloud Armor.

### A.6 Sources for Appendix A

Read on 2026-11-30 unless stated. Google's own pricing pages did not render for automated reading, so several rates come from third-party pages that cite them.

- **[S1]** Cloud Run price tiers: https://docs.cloud.google.com/run/docs/locations
- **[S2]** Cloud Run limits: https://docs.cloud.google.com/run/quotas, https://docs.cloud.google.com/run/docs/configuring/request-timeout
- **[S3]** Worker pools generally available (2026-04-14): https://dev.classmethod.jp/articles/cloud-run-worker-pools-ga/
- **[S4]** Worker pools, fixed instance count: https://docs.cloud.google.com/run/docs/deploy-worker-pools
- **[S5]** Cloud Run prices, read 2026-10-11: https://exodus.elim.io/blog/request-based-or-instance-based-billing
- **[S6]** Cloud SQL prices (europe-west1, read 2026-10-11/19): https://exodus.elim.io/blog/cloud-sql-smallest-instances-and-what-they-cost
- **[S7]** Serverless NEG timeout: https://docs.cloud.google.com/run/docs/triggering/websockets
- **[S8]** Report of SSE drops (2026-05-11): https://discuss.google.dev/t/cloud-run-serverless-neg-behind-global-https-lb-sse-streaming-connections-throttled-vs-direct-cloud-run-url/361659
- **[S9]** Cloud SQL extensions: https://docs.cloud.google.com/sql/docs/postgres/extensions
- **[S10]** Cloud SQL users: https://docs.cloud.google.com/sql/docs/postgres/users
- **[S11]** PostgreSQL 16 `ALTER ROLE`: https://www.postgresql.org/docs/16/sql-alterrole.html
- **[S12]** Memorystore Redis Basic at $0.049/GB-hour (us-central1): https://upstash.com/blog/redis-pricing-comparison-every-major-provider-in-2026-with-numbers
- **[S13]–[S15]** Memorystore for Valkey pricing, IAM auth and node types: https://cloud.google.com/memorystore/valkey/pricing, https://docs.cloud.google.com/memorystore/docs/valkey/about-iam-auth, https://docs.cloud.google.com/memorystore/docs/valkey/instance-node-specification
- **[S16]** Load balancing and Cloud Armor: https://cloud.google.com/load-balancing/pricing, https://cloud.google.com/vpc/network-pricing, https://wafpricing.com/cloud-armor-pricing
- **[S17]** Email prices: https://www.buildmvpfast.com/api-costs/email
