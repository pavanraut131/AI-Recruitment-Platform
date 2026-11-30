# 0011 · Host on one VM with Docker Compose: the laptop over a tunnel, then an Oracle Cloud Always Free VM
**Status:** proposed (E5-00; **revised 2026-11-30 for free hosting first**: the first version chose Cloud Run, which is now the rejected-for-now option below)  ·  **Date:** 2026-11-30

## Context
E5 puts HireFlow AI in front of people ([spec](../specs/EPIC-05-infrastructure.md)). The first version of this ADR chose Cloud Run behind a load balancer, with Cloud SQL and Memorystore, at about $300 a month for staging and production together. The owner can't spend that before there is revenue, and chose **free hosting first**.

The forces:

- **$0 a month** until a customer pays. One recommended spend: a domain, about $10 a year.
- **Demos have to work in front of prospects.** That means one HTTPS origin with `/api` routed to the backend for E2's `__Host-`, `SameSite=Lax` session cookie ([ADR 0010](0010-server-side-sessions.md)), live progress over Server-Sent Events, and uploads.
- **What we run:**
  - a Next.js server;
  - a FastAPI API with SSE;
  - three Celery workers and beat;
  - Postgres 16 with pgvector, Redis and MinIO;
  - migrations and operator commands.

  R1 already packages all of it as a production-like Compose stack behind Caddy (`docker-compose.release.yml`).
- **One person operates it**, part-time. Every moving part they add has to pay for itself.
- **No real candidate data yet.** The free stages serve fictional demo data. The first pilot's real data moves to a paid host (spec §7–§8.3).
- **The paid move later must be cheap:** the same images, the same stack, a restore.

## Decision
**Run the release stack with Docker Compose on one host**, in two free stages:

1. **Stage 1, the owner's laptop, published through a tunnel.**
   - **Tailscale Funnel** is recommended: a stable `*.ts.net` HTTPS URL, TLS ending on the laptop, and SSE works.
   - A **Cloudflare named tunnel** is equally good once there is a domain.
   - A **Cloudflare quick tunnel** (no account at all) is only the fallback, because quick tunnels don't support SSE and allow 200 in-flight requests.
   - The tunnel reaches a plain-HTTP Caddy site bound to `127.0.0.1`, which routes `/api` to the API and everything else to the web app.
2. **Stage 2, an Oracle Cloud Always Free Ampere A1 VM.**
   - The VM: 2 OCPUs and 12 GB as of June 2026, Ubuntu 24.04 arm64, in the home region.
   - It runs the same stack with Caddy and Let's Encrypt, on a DuckDNS name or (recommended) the owner's domain.
   - Only ports 80 and 443 are open; admin access goes over Tailscale SSH.
   - Deploys are pull-based: a systemd timer follows a registry tag, migrates, restarts, health-checks, and rolls back on failure.
   - Nightly restic backups, encrypted, go to Cloudflare R2, which is off Oracle.

Supporting decisions:
- **Images:** CI builds the backend and web images for **amd64 and arm64** natively (GitHub's arm64 runners are free for public repositories) and publishes them to **GHCR**. Every stage runs the same images.
- **No real candidate data** on either free stage.
- **Stage 2b,** for the first pilot with real data, is the same stack on a small paid VM (e.g. Hetzner CX33, about €9 a month plus backups).
- **Stage 3** is managed Google Cloud, as designed in the spec's Appendix A, when revenue pays for it.

## Alternatives considered
- **Cloud Run, Cloud SQL, Memorystore and a load balancer (the first version of this ADR).** It is the right design once there is revenue: no servers, managed backups with point-in-time recovery, per-service identities. But it costs about $300 a month for two environments, about $130 of it fixed (Redis, load balancers, Cloud Armor). **Rejected for now** and kept as stage 3.
- **Google Cloud's free tier (an `e2-micro` VM plus Cloud Run's free allowance).** An `e2-micro` has 1 GB of memory, far too little for Postgres, the workers and OCR. Cloud Run's free tier doesn't cover an always-on worker, Cloud SQL or Redis.
- **Free PaaS tiers (Render, Railway, Fly.io, Koyeb and the like).** They change often, usually sleep or expire free databases, rarely run always-on background workers for free, and would split our one stack across several vendors' limits. Not evaluated further.
- **Only the laptop (stage 1), no VM.** Free and simplest, but a demo URL that disappears when the laptop sleeps is no good for a prospect who clicks a link the next morning.
- **Only the Oracle VM, no laptop stage.** The VM depends on Oracle capacity and an account in a free tier. The laptop stage is ready on day one and remains the fallback.
- **Cloudflare quick tunnel as the stage 1 default.** It needs no account, but it lacks SSE and has a 200-request ceiling.
- **A paid VM straight away (Hetzner, about €11–15 a month).** The best value for money and the right home for real data. The owner chose $0 until a pilot, so it becomes stage 2b.
- **Kubernetes (k3s) on the VM.** Possible on one node, but it adds a control plane to operate for no benefit at one host.
- **Pushing deploys from GitHub Actions over SSH.** It would need port 22 open to GitHub's IP ranges or a Tailscale key in GitHub. A pull-based timer needs nothing inbound.

## Consequences
- **Easier:**
  - The hosting bill is $0.
  - The deployed stack is the one R1 tests locally, so production-only surprises shrink.
  - The paid move is a restore onto another VM.
  - The owner learns Linux operations, which every later stage builds on.
- **Harder:**
  - **One VM is a single point of failure.** Recovery is a restore: an RPO of up to 24 hours, and an RTO of hours, or "until another host exists" if Oracle has no capacity or the account is lost.
  - **Free-tier risks are real:**
    - "out of host capacity" when creating A1 instances;
    - idle reclamation after 7 days below 20 % CPU, network and memory (our stack's memory use keeps it above that line);
    - Oracle halving the allowance without notice (June 2026);
    - account locks.
  - **The owner is the operator:** OS updates (automated), disk space, certificates (automated by Caddy), backups (automated and monitored).
  - **Two CPU architectures** to build for.
  - **Some features degrade on some paths:** no live progress on a quick tunnel, and a 100 MB body limit through Cloudflare (uploads are batched at 25 MB).
- **To watch:**
  - the VM's memory against the reclamation threshold;
  - the backup dead man's switch;
  - any real CV slipping onto a free stage (forbidden);
  - free-tier terms changing (Oracle, Gemini, monitoring services).
