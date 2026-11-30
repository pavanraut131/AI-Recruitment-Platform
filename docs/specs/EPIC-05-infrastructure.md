# E5 · Infrastructure & delivery: Design Spec

**Status:** proposed, for the owner's review (E5-00, Sprint 9). Nothing is created in Google Cloud until it is approved.  ·  **Date:** 2026-11-30  ·  **Roadmap:** [roadmap.md](../roadmap.md)  ·  **Depends on:** E2 closed; R1 (production-like local stack) for the items in §11  ·  **ADRs:** [0011 Hosting on Cloud Run](../adr/0011-hosting-on-cloud-run.md), [0012 Infrastructure as code with Terraform](../adr/0012-infrastructure-as-code-terraform.md) (both proposed)

## 1. Goal

Put HireFlow AI on the internet, safely and repeatably, in two environments: **staging** (always the latest `master`, with demo data, for testing and pitching) and **production** (the first customer). After E5:

1. **One URL per environment**, over HTTPS, with the frontend and the API on **one origin** (`/api` goes to the backend), as E2's session cookie requires (E2 spec §4.1).
2. **Everything is code.** The cloud resources are described in Terraform in this repository. Rebuilding an environment from scratch is a documented, repeatable procedure, not a memory of console clicks.
3. **Shipping is boring.** A merge to `master` builds one image per app, migrates staging's database and deploys staging. Production gets **the same images** when the owner approves a release. Rolling back is one command.
4. **We can operate it.** Backups with point-in-time recovery, logs without secrets and with rules for personal data, alerts that reach the owner, and a budget alert before a bill surprises anyone.
5. **E2's promises are kept:** no default credentials anywhere, the SSE stream re-checks the session, and Google and Microsoft sign-in work with real accounts.

**Learning focus:** infrastructure as code (Terraform state, modules, plan/apply), serverless containers (Cloud Run services, worker pools and jobs; concurrency, cold starts, request timeouts), managed Postgres without a superuser, private networking (VPC, Private Service Access), identity without keys (service accounts, Workload Identity Federation), CI/CD (build once, promote; migrations before deploy; rollback), observability (structured logs, metrics, alerts, uptime checks), and cloud cost modelling.

## 2. Non-goals

- **Multi-region, high availability across regions, disaster recovery to another region.** One region per environment. A regional outage means waiting for Google (or restoring from backups elsewhere by hand, §8.1).
- **Kubernetes (GKE).** Our workloads are one web app, one API and a few Celery consumers. Cloud Run runs them without a cluster to operate (§4.2). We revisit only if a need appears that Cloud Run can't meet (e.g. many always-on services where node-level packing pays off).
- **Autoscaling the Celery workers** on queue length. Worker pools have a fixed instance count (§4.3); one instance is enough for the first customer. KEDA-style autoscaling is backlog.
- **A CDN, a WAF beyond basic rules, DDoS tuning.** Cloud Armor gets rate limits and a preview of the OWASP rules (§6.3), nothing more.
- **Moving existing data.** Both environments start empty. Staging gets demo data (R2's `seed_demo`); production gets the first agency through `identity.cli create-agency`. Nothing is migrated from a laptop.
- **The AI gateway, Vertex AI and per-tenant AI cost logging.** E3. E5 deploys today's Gemini integration with a paid-tier key (§9.4).
- **Data-protection features** (retention policy, erasure of a Person on request, audit log viewer, data export for a customer). E7 and later. E5 sets the infrastructure defaults they rely on (region, backup retention, log retention, deletion of PDFs) and lists the gaps (§9.4).
- **Self-serve sign-up, billing, custom domains per agency.** E11.

## 3. Architecture overview

### 3.1 The picture

```
                     Browser (https://app.<domain>, one origin)
                                   │
                                   ▼
        ┌────────────────────────────────────────────────────────────────┐
        │ Global external Application Load Balancer                     │
        │  managed TLS certificate · HTTP→HTTPS redirect · HSTS         │
        │  Cloud Armor: per-IP rate limits, OWASP rules in preview       │
        │  URL map:  /api/*  → api backend   ·   everything else → web   │
        └──────────────┬─────────────────────────────────┬───────────────┘
                       │ serverless NEG                  │ serverless NEG
                       ▼                                 ▼
        ┌──────────────────────────┐        ┌──────────────────────────┐
        │ Cloud Run service  web   │        │ Cloud Run service  api   │
        │ Next.js standalone       │        │ FastAPI/uvicorn + SSE    │
        └──────────────────────────┘        └────────────┬─────────────┘
                                                         │ Direct VPC egress
   ┌───────────────────────────────┐                     │ (private ranges)
   │ Cloud Run worker pool worker  │                     ▼
   │ celery -Q extract_queue,      │      ┌───────────────────────────────────┐
   │   ai_queue,default            │─────▶│ VPC (one subnet in the region)    │
   └───────────────────────────────┘      │  Cloud SQL Postgres 16 (private IP)│
   ┌───────────────────────────────┐      │  Memorystore Redis (private IP)    │
   │ Cloud Run jobs: migrate,      │─────▶│                                    │
   │ db-bootstrap, purge, stuck,   │      └───────────────────────────────────┘
   │ ops (operator commands)       │
   └───────────────────────────────┘      GCS bucket (resumes, agencies/{id}/…)
   Cloud Scheduler → purge, stuck         Secret Manager · Artifact Registry
                                          Cloud Logging / Monitoring / Error Reporting
   Outbound to the internet (not via the VPC): Gemini API, the email provider (SMTP),
   Google and Microsoft OIDC endpoints.
```

| Today (Compose) | In GCP | Section |
|---|---|---|
| `frontend` (`next dev`) | Cloud Run service `web` (standalone production build) | §4 |
| `backend` (uvicorn `--reload`) | Cloud Run service `api` | §4 |
| `worker_extract`, `worker_ai`, `worker_default` | One Cloud Run **worker pool** `worker` consuming all three queues (split later by changing `-Q`) | §4.3 |
| `celery_beat` | **Cloud Scheduler** → Cloud Run job `purge` (no singleton process) | §4.3 |
| `postgres` (pgvector image) | **Cloud SQL for PostgreSQL 16**, Enterprise edition, private IP, `vector` extension available | §5.1 |
| `redis` | **Memorystore for Redis**, Basic tier, 1 GB, AUTH and TLS | §5.4 |
| `minio` | **Cloud Storage** bucket, native client, no keys | §5.5 |
| `.env` | **Secret Manager** (secrets) and Terraform variables (everything else) | §5.6, §7.10 |
| `mailpit` | A transactional email provider over SMTP (Postmark recommended) | §8.5 |
| `flower` | Not deployed in production; queue health from a scheduled check and alerts | §8.7 |
| Caddy in R1 | The load balancer | §6 |

### 3.2 Environments and projects

Three Google Cloud projects, so production's permissions, quotas and bills are separate from everything else:

| Project | Holds | Who deploys |
|---|---|---|
| `hireflow-shared` | Artifact Registry (one repository for both environments), Terraform state bucket, the Workload Identity pool for GitHub | Owner (Terraform, once) |
| `hireflow-staging` | Everything in §3.1 for staging | CI on every merge to `master` |
| `hireflow-prod` | Everything in §3.1 for production | CI, after the owner approves a release (GitHub environment protection) |

Project ids must be globally unique, so the real ids get a suffix chosen at creation (owner decision §15). Separate projects rather than one project with name prefixes: an IAM mistake in staging can't touch production, budgets and quotas are per project, and deleting staging is one command.

### 3.3 Region

**Recommendation: `europe-west1` (Belgium) for both environments**, unless the owner already knows the first customers are Indian agencies, in which case `asia-south1` (Mumbai). Both are **Tier 1** Cloud Run regions (the cheaper price tier; `europe-west2` London and `europe-west3` Frankfurt are Tier 2) [S1]. Why Europe by default:

- **GDPR is the strictest regime we are likely to meet.** EU hosting satisfies EU and UK agencies without transfer paperwork, and India's DPDP Act does not require data to stay in India. The reverse (Mumbai for a UK agency) needs transfer clauses.
- `europe-west1` has every service we use and is among the cheaper European regions.
- Latency from India to Belgium (about 120–150 ms) is acceptable for this app.

The region is **hard to change later** (Cloud SQL, the bucket and the subnet are regional; moving means a migration), so it must be decided before E5-05. Every regional resource is created in that one region, including Cloud SQL backups (their default is a multi-region, §8.1) and the log bucket (§8.2).

## 4. Compute

### 4.1 What has to run

| Workload | Shape | Notes |
|---|---|---|
| `web` | HTTP, short requests | Next.js standalone server (`frontend/Dockerfile.e2e` approach). Stateless. |
| `api` | HTTP, mostly short requests, **plus long-lived SSE streams** (`GET /api/v2/campaigns/{id}/events`, one per open campaign page) and uploads of up to 50 PDFs per request | Stateless; sessions are in Postgres, pub/sub in Redis. |
| Celery workers | **Always-on consumers** pulling from Redis; no HTTP. OCR (`tesseract`, `poppler`) is CPU-heavy; AI calls are I/O-bound | `task_acks_late`, prefetch 1 (`app.platform.celery_app`). |
| Celery beat | **Singleton** clock; today one schedule: `identity.purge_expired` daily at 03:17 UTC | Two beats would send the task twice. |
| Migrations | One-off, before each deploy, as `hireflow_owner` | Expand/contract, so the running version keeps working during and after. |
| Operator commands | One-off: `check_rls`, `verify_people_applications`, `reset_stuck`, `storage_orphans`, `identity.cli create-agency`, `seed_demo` (staging) | Today run with `docker compose exec`. |

### 4.2 Options compared

| Option | SSE (long requests) | Always-on Celery | Beat singleton | Ops burden | Monthly floor, one env† | Verdict |
|---|---|---|---|---|---|---|
| **Cloud Run services + worker pool + jobs** | Supported; request timeout up to 60 min, then `EventSource` reconnects [S2] | **Worker pools**: GA since April 2026 [S3], fixed instance count, no HTTP port needed [S4] | Cloud Scheduler → job | None: no OS, no cluster | ~$60 compute (web and api idle at min 1, one 1 vCPU/2 GiB worker) | **Chosen** |
| Cloud Run services only (workers as services) | Same | A service must listen on a port and needs instance-based billing with min instances 1; billed at the higher service rate (~$50 vs ~$31 a month for 1 vCPU and 512 MiB [S5]) | Same | None | ~$80 | Worse fit, costs more |
| GKE Autopilot | Fine | Deployments | A `replicas: 1` Deployment | Kubernetes manifests, upgrades, ingress, a new skill set before any value | Cluster fee covered by one free cluster per billing account (unverified), plus pod resources (~$40/vCPU-month, unverified) | Not justified at this scale (non-goal) |
| One Compute Engine VM per env running Compose | Fine (Caddy or the LB in front) | Fine | Fine | OS patching, disk, monitoring agent, deploys over SSH, single zone, no rolling deploys | ~$25–50 (e2-medium/e2-standard-2, unverified) | Cheapest, but every operational job is ours; **plan B for the workers only** if worker pools disappoint |

† Compute only, list prices, see §10 for the full estimate.

**Decision** ([ADR 0011](../adr/0011-hosting-on-cloud-run.md)): Cloud Run for everything: services for `web` and `api`, one worker pool for Celery, jobs for migrations, periodic tasks and operator commands. One deployment model (an image and a revision), no servers, per-service identities, scale to zero where the workload allows it. We pay a little more for the always-on worker than a VM would cost, and accept a fixed worker count.

### 4.3 Workers and beat

- **One worker pool, all queues, to start:** `celery -A app.platform.celery_app worker -Q extract_queue,ai_queue,default --concurrency=4 --prefetch-multiplier=1`. At the first customer's volume (2,000 resumes a month, about 100 per working day) one 1 vCPU instance keeps up, and Celery takes from the three queues in turn, so an invitation email does not wait behind a 50-resume batch. Splitting into `worker-pipeline` and `worker-default` later is a Terraform change (same image, different `-Q`), made when the stuck-resume alert or measurements say so.
- **Beat is replaced by Cloud Scheduler.** A Scheduler cron (`17 3 * * *`, UTC) runs the Cloud Run job `purge`, whose command is `celery -A app.platform.celery_app call identity.purge_expired`: it only puts the task on the `default` queue, so the task keeps its code, retries and logs in the worker. No process has to be a singleton, and future periodic tasks are one more Scheduler entry. `beat_schedule` stays for local development.
- **Graceful shutdown.** Cloud Run sends `SIGTERM` and kills the instance about 10 s later. Celery's warm shutdown stops taking messages; a task still running then is killed, and because of `task_acks_late` + `task_reject_on_worker_lost` it is delivered again. With the Redis transport an unacknowledged message comes back only after the **visibility timeout** (Celery's default: 1 hour), so a deploy during processing can delay a few resumes by up to an hour. E5-02 sets `broker_transport_options.visibility_timeout` explicitly. It has to be longer than the longest task **and** the longest retry countdown, because Redis also redelivers ETA tasks held past it: the AI quota retry (`quota_retry_delay`) and the email retries (about a day in total) use countdowns. E5-02 measures both and picks the value (or caps the countdowns); §14 tracks the risk.
- **Worker deploys** replace the instance (a new revision). Deploys are rare and short; the resumes caught in one are retried as above.

### 4.4 Sizes and settings

| Workload | CPU / memory | Instances (staging / production) | Billing | Other settings |
|---|---|---|---|---|
| `web` | 1 vCPU / 512 MiB | min 0 / min 1, max 3 | request-based | concurrency 80, timeout 60 s, startup CPU boost |
| `api` | 1 vCPU / 1 GiB | min 0 / min 1, max 3 | request-based | concurrency 80, **timeout 3600 s** (SSE), startup CPU boost, startup probe `GET /health` |
| `worker` (pool) | 1 vCPU / 2 GiB | 1 when awake, 0 asleep (§8.8) / 1 | worker pool | `--concurrency=4` |
| jobs | 1 vCPU / 512 MiB–1 GiB | — | per execution (1 min minimum) | `migrate` timeout 30 min, `db-bootstrap`, `purge`, `stuck`, `ops` |

Sizes are first guesses: **R1 measures memory per service** under production settings (§11), and E5-06 adjusts. Argon2id needs 64 MiB per concurrent hash, OCR is the memory peak in the worker.

**Why min instances 1 in production:** a cold start of the API (Python imports, the start-up role check, the bucket check) takes seconds, and the first user of the morning would wait. On request-based billing an idle minimum instance costs only the idle rate (about $10 a month for 1 vCPU and 512 MiB [S5]). Staging scales to zero and accepts cold starts.

**Database connection budget.** Today the API engine allows 30 connections per process (`pool_size=10, max_overflow=20`) and the worker engines use SQLAlchemy's defaults (5 + 10 per child process). With three API instances and four worker children that is far beyond a small Cloud SQL instance's limit (25 on `db-f1-micro`, 50 on `db-g1-small` [S6]). E5-02 makes the pool sizes settings (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, and the same for the workers) and E5-06 sets them so that `api max instances × api pool + worker children × worker pool + jobs` stays under the instance's `max_connections` with room for migrations and an operator. Production: 3 × (5 + 5) + 4 × 2 + 2 ≈ 40.

### 4.5 SSE on Cloud Run

- The stream is an ordinary HTTP request that stays open. Cloud Run allows up to **60 minutes**; after that it closes the connection (504) and `EventSource` reconnects by itself, authenticating again [S2]. The client already handles reconnects; nothing is lost because the stream carries only live progress and the page refetches on reconnect.
- `sse-starlette` sends a ping comment every 15 s, which keeps the load balancer and any proxy from treating the connection as idle.
- **The open stream counts against `api` concurrency** (80 per instance) and keeps an instance billed as active while it is open: 10 users with a campaign open all day keep one API instance active through working hours (§10 assumes 9 hours a day).
- With a serverless NEG the load balancer has **no configurable backend timeout**; Cloud Run's request timeout is the one that applies [S7].
- **Unverified:** a May 2026 forum thread reports SSE connections through a global load balancer with a serverless NEG being dropped under concurrency, without an answer [S8]. E5-06's acceptance criteria include a test with 50 concurrent streams for 15 minutes through the staging load balancer. If it fails, the fallback is to check `api` concurrency and HTTP/2 to the backend, and as a last resort to poll (the Home page already polls).
- **The session re-check every 60 s** (E2 carry-over, E5-04) closes a stream whose session ended, membership was deactivated or campaign left the user's scope.

### 4.6 Uploads and Cloud Run's 32 MiB request limit

Cloud Run accepts at most **32 MiB per HTTP/1 request** [S2]. The upload screen sends up to 50 files of up to 10 MB in one request (`frontend/src/features/uploads`), so a large drop would fail with a 413 from the platform, and the API would also hold up to 500 MB in memory. HTTP/2 end to end would lift the limit, but uvicorn does not speak cleartext HTTP/2.

**Decision:** the frontend splits a drop into batches by **total size** as well as count: at most 25 MB per request (a setting, `MAX_UPLOAD_REQUEST_MB`, shown to the frontend through the existing limits module), and the API refuses a larger body with a clear 413 problem before reading it. This is a small change (E5-03 frontend, E5-02 API). **Later (backlog):** direct-to-GCS uploads through signed URLs, which take uploads off the API entirely.

## 5. Data

### 5.1 Cloud SQL for PostgreSQL 16

| | Staging | Production |
|---|---|---|
| Edition, tier | Enterprise, `db-g1-small` (shared core, 1.7 GB, max 50 connections) | Enterprise, `db-custom-1-3840` (1 vCPU, 3.75 GB) |
| Availability | Zonal | **Zonal** at first; regional HA (a standby in another zone, doubles the instance price) is an owner decision for the first paying contract (§15) |
| Storage | 10 GB SSD, automatic increase | 20 GB SSD, automatic increase |
| Backups | Daily, 7 kept; PITR on (it costs only log storage) | Daily, 14 kept; **PITR on, 7 days of logs**; backup location = the region |
| Maintenance window | Any | Sunday 02:00–03:00 local, "later" update channel |
| Network | **Private IP only**, no public IP; `ssl_mode = ENCRYPTED_ONLY` | Same |
| Flags | `max_connections` left at default; `log_min_duration_statement = 1000` | Same; `cloudsql.enable_pgaudit` not yet (E7) |
| Deletion protection | On | On |

- **Why not `db-f1-micro` for staging:** 0.6 GB and 25 connections is too tight for the API, the worker's four children and a migration at once, and staging is also where demos happen. Shared-core instances are not covered by the SLA either way [S6]. `db-f1-micro` is a cost lever (−$18 a month) if staging stays small.
- **pgvector:** Cloud SQL ships the `vector` extension (0.8.5 on PostgreSQL 13 and later) [S9]. Only members of `cloudsqlsuperuser` may create an extension [S9], and `hireflow_owner` must not be one, so the bootstrap job creates `vector` up front (§5.2) for E6.
- **Private IP vs the Cloud SQL connector.** Both are fine. We choose **private IP with Direct VPC egress**: the VPC exists anyway for Redis; connection strings stay plain `postgresql://…@10.x.y.z/…` for asyncpg, psycopg and Alembic (no connector library, no Unix-socket paths); no public IP exists to attack. Cost of the choice: the owner can't `psql` from a laptop; operator commands run as Cloud Run jobs instead (§8.9), and Cloud SQL Studio in the console is the break-glass query tool (whether it works with private IP only is unverified; if not, a temporary Auth Proxy session through a public IP with no authorized networks is the documented fallback).
- **TLS:** `sslmode=require` (psycopg) and `ssl=require` (asyncpg). Verifying the server certificate (`verify-ca` with the instance's CA) is a hardening step in E5-13.

### 5.2 The two roles on Cloud SQL

Cloud SQL has **no superuser**. Its admin user `postgres` belongs to the role `cloudsqlsuperuser` and has `CREATEROLE`, `CREATEDB` and `LOGIN`, but not `SUPERUSER` or `REPLICATION` [S10]. What that means for RLS (ADR 0009):

1. **Users created through the Cloud SQL API (console, `gcloud`, Terraform's `google_sql_user`) become members of `cloudsqlsuperuser` and get `CREATEROLE` and `CREATEDB`** [S10]. That is not least privilege for `hireflow_app` (an app role that can create roles and databases), and pointless for `hireflow_owner`. So **Terraform creates only the `postgres` user**, and the two application roles are created **with SQL**, by `postgres`, which gives them no membership and no extra attributes.
2. **`docker/postgres/roles.sql` cannot run as is.** It resets attributes on every run with `ALTER ROLE … NOSUPERUSER NOBYPASSRLS … NOREPLICATION`, and PostgreSQL 16 lets only a superuser change `SUPERUSER`, and only a holder of `BYPASSRLS`/`REPLICATION` change those [S11]. Roles created by a non-superuser can't have those attributes anyway (`CREATE ROLE` refuses to grant them), so a Cloud SQL variant simply leaves them out. E5-05 adds `docker/postgres/roles-cloudsql.sql` (or makes `roles.sql` skip those clauses when the caller is not a superuser; to decide in the ticket), and the start-up role check (`app.platform.rls.check_app_role`) still proves the result on every start.
3. **The database is created by the bootstrap job, owned by `hireflow_owner`:** `CREATE DATABASE hireflow OWNER hireflow_owner`. PostgreSQL 16 requires `postgres` to be able to `SET ROLE hireflow_owner` for that, so the job first runs `GRANT hireflow_owner TO postgres WITH INHERIT FALSE, SET TRUE`: `postgres` may *become* the owner on purpose, but does not silently *inherit* its `maintenance` policy (a policy granted to a role applies to members that inherit it). On PostgreSQL 15+, the `public` schema belongs to `pg_database_owner`, which is then `hireflow_owner`: the schema-ownership steps of `roles.sql` are not needed.
4. **`FORCE ROW LEVEL SECURITY` and the policies work unchanged:** they are created by the migrations, which run as the table owner `hireflow_owner`; `FORCE` needs only ownership. `cloudsqlsuperuser` members are **not** exempt: without `BYPASSRLS` they are subject to `FORCE`d policies and hold none, so `postgres` sees no tenant rows unless it explicitly runs `SET ROLE hireflow_owner` (the break-glass path, logged). The docs don't mention `BYPASSRLS` for `cloudsqlsuperuser` [S10], so E5-05 checks `rolbypassrls` and the memberships of `postgres` and records them. Intended outcome: tenant data is reachable only as `hireflow_app` with an agency set, or as `hireflow_owner` through the named `maintenance` policy.
5. **Extensions:** the bootstrap job runs `CREATE EXTENSION IF NOT EXISTS vector` in `hireflow` as `postgres` (and any other extension E6 needs). Migrations must not create extensions.

**The `db-bootstrap` job** (a Cloud Run job with the backend image and `psql`): idempotent; reads `postgres`'s and both roles' passwords from Secret Manager; creates the roles if missing and resets their passwords; creates the database and extensions; grants `CONNECT` and `TEMPORARY`. It runs once per environment (E5-05) and again after a password rotation. Then `migrate` runs as `hireflow_owner`, and `check_rls` (an `ops` job) must print OK before `api` and `worker` are deployed.

### 5.3 Passwords or IAM database authentication

| | Passwords in Secret Manager (**chosen for E5**) | IAM database authentication |
|---|---|---|
| Secrets | Three passwords to store and rotate | None: the service account's token is the password |
| Code | Unchanged URLs | Cloud SQL Python Connector (asyncpg and pg8000/psycopg variants) or the Auth Proxy, with tokens refreshed hourly |
| RLS roles | `hireflow_app` / `hireflow_owner` log in directly | The IAM users (`api-sa@project.iam`) are **new roles**: they must be granted membership in `hireflow_app`, and migrations must `SET ROLE hireflow_owner` so tables are owned by the right role; `check_app_role` must learn about it |
| Learning value | Low | High, but on top of a lot of new things in E5 |

Passwords now, because they keep the RLS role design and the start-up check exactly as tested in E2. IAM authentication goes to the backlog as a hardening step once E5 is stable (it also removes the last long-lived database secrets).

### 5.4 Redis

Redis holds only transient state: Celery's queues and results, rate-limit counters and SSE pub/sub. Losing it loses queued tasks (resumes then show as stuck until `reset_stuck`) and resets rate limits, nothing else.

**Choice: Memorystore for Redis, Basic tier, 1 GB, with AUTH and in-transit encryption (TLS), connected through Private Service Access** (the same peering as Cloud SQL). About $36 a month at the us-central1 rate ($0.049/GB-hour; europe-west1 unverified) [S12].

| Alternative | Why not (now) |
|---|---|
| Memorystore for **Valkey** (`shared-core-nano` about $23/month, or `custom-pico` about $22/month with an SLA, per the pricing page snippets [S13]) | Cheaper and Google's newer offering, but networking is Private Service Connect only (a service connection policy per region), and authentication is IAM tokens that expire hourly [S14]: Celery's Redis transport has no hook to refresh them, so we'd run without authentication. `shared-core-nano` has no SLA and is "for development or testing" [S15]. **Revisit** when cost matters more or kombu supports token refresh. |
| Memorystore Standard tier (a replica) | Doubles the price for availability we don't need: Redis loss is recoverable. |
| Redis on a VM or in a container on Cloud Run | Cloud Run doesn't accept raw TCP ingress; a VM is a server to patch. |
| A hosted serverless Redis (e.g. Upstash) | Data and the broker leave GCP; Celery's constant polling makes per-request pricing a poor fit. |

- **Celery over TLS:** `rediss://:<auth>@<ip>:6378/0?ssl_cert_reqs=required&ssl_ca_certs=/secrets/redis-ca.pem` for the broker and result backend; `REDIS_URL` the same for the limiter and pub/sub. The server CA is mounted as a secret file. R1 cannot test Memorystore's TLS, so E5-05 verifies the worker, the limiter and SSE against it on staging.
- **Rate-limiter fail-open (E2 carry-over):** **keep fail-open and alert.** Basic tier has no SLA and maintenance restarts it; failing closed would turn every Redis restart into "nobody can sign in". The `ratelimit_unavailable` log line becomes a log-based metric with an alert (§8.3). Cloud Armor's per-IP limits (§6.3) still apply while the app's limiter is down.

### 5.5 Object storage (GCS instead of MinIO)

- **One bucket per environment**, regional (same region), Standard class, **uniform bucket-level access**, **public access prevention enforced**, Google-managed encryption. Soft delete stays at the default 7 days (deleted PDFs are recoverable for a week, which the privacy notice must say, §9.4). No versioning, no lifecycle rules until E7 decides retention.
- **Native client (`google-cloud-storage`), not the S3 interoperability API.** Interop needs HMAC keys: a long-lived secret tied to a service account, exactly what "no keys" (§9) rules out. The native client takes the service account's identity from the metadata server, with nothing to store or rotate. `app.platform.storage` is small (upload, download, delete, list, presign, ensure bucket), so E5-02 adds a GCS implementation behind the same functions and a `STORAGE_BACKEND=s3|gcs` setting; MinIO stays for local development, R1 and the E2E stack.
- **`ensure_bucket_exists` at start-up** becomes a no-op for `gcs`: Terraform creates the bucket, and the runtime identities may not create or inspect buckets.
- **Signed URLs:** none are needed yet (no endpoint serves PDFs, E2 spec §6.5). When E7 adds one, Cloud Run has no private key, so signing goes through the IAM Credentials `signBlob` API (the API's service account gets `roles/iam.serviceAccountTokenCreator` on itself), with a short TTL, after the RLS-filtered lookup.
- **Per-agency prefixes (`agencies/{id}/`) and the backlog item "per-prefix bucket policies":** a policy per agency would help only if each agency had its own credentials; here one service identity serves every agency, and RLS decides which keys it may name. What we do instead: each identity gets only the object permissions it uses (§9.1), and an **IAM condition** limits all of them to `agencies/` keys (`resource.name.startsWith("projects/_/buckets/<bucket>/objects/agencies/")`). Fresh environments have no pre-E2 keys, so the condition holds from day one. Proposed: close the backlog item with this.

### 5.6 Secrets

All secrets live in **Secret Manager** in the environment's project, one secret per value, and reach Cloud Run as environment variables or mounted files that reference a **pinned version** (not `latest`, so a deploy is reproducible and a rotation is a deliberate redeploy). Their values are generated by a script (`infra/scripts/new-secrets.sh`: `openssl rand`, then `gcloud secrets versions add` from stdin) and **never enter Terraform state, a file in git, or a log**. Terraform creates the secret containers and the IAM bindings only.

| Secret | Used by | Notes |
|---|---|---|
| `secret-key` | api, worker | `SECRET_KEY`, 32 random bytes hex |
| `db-postgres-password` | db-bootstrap | The Cloud SQL admin; set on the `postgres` user by the script, not by Terraform |
| `db-owner-password` | db-bootstrap, migrate, ops | `hireflow_owner`; `MIGRATION_DATABASE_URL` is assembled from it |
| `db-app-password` | db-bootstrap, api, worker, purge, stuck | `hireflow_app`; `DATABASE_URL`, `SYNC_DATABASE_URL` |
| `redis-auth`, `redis-ca` | api, worker, jobs | Read from Memorystore after creation |
| `smtp-password` | api, worker | The email provider's SMTP token |
| `gemini-api-key` | worker, api (parse-jd) | A **paid-tier** key per environment (§9.4) |
| `oidc-google-client-secret`, `oidc-microsoft-client-secret` | api | Per environment (§8.6) |

The database URLs contain the password, but Cloud Run can only inject a whole secret into a variable. E5-02 therefore lets the settings build the URLs from parts when the full URL is not given (`DB_HOST`, `DB_NAME`, `DB_APP_PASSWORD`, `DB_OWNER_PASSWORD`; the full-URL variables keep working for Compose).

## 6. Networking and the edge

### 6.1 Load balancer and routing

A **global external Application Load Balancer** per environment:

- **HTTPS forwarding rule** on a reserved global IPv4 address, with a Google-managed certificate for the environment's hostname.
- **HTTP forwarding rule** on the same address that only redirects to HTTPS (a URL map with `https_redirect`).
- **URL map:** host `app.<domain>` (production) or `staging.<domain>`: path `/api/*` → backend service `api`; default → backend service `web`. Unknown hosts get the `web` default too (Next answers 404).
- **Backends:** serverless NEGs pointing at the Cloud Run services. The services' **ingress is `internal-and-cloud-load-balancing`**, so the `*.run.app` URLs refuse direct traffic and everything passes the load balancer and Cloud Armor.
- **Logging on the backend services is off** (Cloud Run's request logs already have the same data, §8.2), which also keeps a second copy of URLs with search terms out of the logs.

Why a load balancer and not the cheaper options: Cloud Run domain mapping can't route `/api` to another service; Firebase Hosting rewrites can, but cut requests to Cloud Run at 60 s (unverified for 2026), which kills SSE; letting Next.js proxy `/api` (the rewrite in `next.config.ts`) would push every upload and stream through Node and make `web` a second, unreviewed gateway. The load balancer is about $18 a month per environment and is the component that also gives us Cloud Armor and HSTS.

### 6.2 Domain, DNS and certificates

- **Hostnames:** `app.<domain>` (production), `staging.<domain>` (staging). The apex stays free for a marketing site. Email is sent from a subdomain (§8.5).
- **DNS in Cloud DNS** (a public zone in the shared project, delegated from the registrar), managed by Terraform: the A records, the certificate's DNS authorisation, and the email records (SPF, DKIM, DMARC, Return-Path) are all reviewed in PRs. About $0.20 a month per zone.
- **Certificates through Certificate Manager with DNS authorisation**, so the certificate is issued before the hostname points at the load balancer and renewals never depend on traffic. (Cost: free at our count, unverified.)
- **HSTS** is added at the load balancer (`Strict-Transport-Security: max-age=31536000; includeSubDomains` as a custom response header on both backends), starting with a short `max-age` on staging. Not `preload` yet.

### 6.3 Cloud Armor

One security policy per environment, attached to both backends:

| Priority | Rule | Action |
|---|---|---|
| 100 | `/api/v2/auth/*` from one IP over 60 requests a minute | throttle (429), keyed on IP |
| 200 | Any path from one IP over 1,200 requests a minute | throttle (429); `rate_based_ban` for 10 minutes above 3,000 |
| 900 | Preconfigured OWASP rules (`sqli-v33-stable`, `xss-v33-stable`, `lfi`, `rce`) | **preview** (log only) for two weeks, then decide rule by rule; resume uploads and free-text notes will produce false positives |
| default | Everything else | allow |

The app's own limits (E2 §4.6: per email, per IP, per agency) stay the real protection for sign-in; Cloud Armor stops floods before they reach Cloud Run. One agency office behind one NAT address has ten users, far below the per-IP limits. Cost: about $10 a month per environment [S16].

### 6.4 VPC and private access

- **One custom VPC per environment** with one subnet in the region (a /24 for Cloud Run's Direct VPC egress, which takes addresses per instance) and a **Private Service Access** range (a /20) peered to Google's service producers for Cloud SQL and Memorystore.
- **Direct VPC egress** (not a Serverless VPC Access connector: no connector VMs to pay for) on `api`, the worker pool and every job, with **`private-ranges-only`** egress: traffic to Cloud SQL and Redis goes through the VPC, traffic to the internet (Gemini, SMTP, Google and Microsoft) leaves through Cloud Run's normal egress. No Cloud NAT and no static outbound IP are needed. `web` gets no VPC access: it talks to nothing but the browser.
- **Firewall:** the default deny-ingress; nothing is exposed inside the VPC except the managed services.

### 6.5 Client IP behind the load balancer (E5-02)

The rate limiter and the audit events use the client IP (`request.client.host`). Behind the Google load balancer the request carries `X-Forwarded-For: <whatever the client sent>, <client IP>, <load balancer IP>`: the load balancer **appends** the address it saw. uvicorn's `--forwarded-allow-ips='*'` trusts the header and, in the 0.30 series we run, takes the **left-most** entry, which the client controls: anyone could pick their own rate-limit key. E5-02 replaces that with a small middleware that takes the entry at a configured position from the right (`TRUSTED_PROXY_HOPS`, 2 behind the Google load balancer, 1 behind R1's Caddy, 0 in development), and tests it with forged headers. The exact header Cloud Run passes on behind a serverless NEG is to be **confirmed on staging** and against R1 (§11).

## 7. Delivery

### 7.1 Terraform layout

```
infra/
  README.md                  how to bootstrap, plan, apply; the order of first-time steps
  bootstrap/                 run once by the owner with their own credentials
    main.tf                  shared project: state bucket, Artifact Registry, WIF pool + provider,
                             CI service accounts; enables the APIs
  modules/
    network/                 VPC, subnet, PSA range and peering, firewall
    database/                Cloud SQL instance, postgres user (no password), backups, flags
    redis/                   Memorystore Basic with AUTH + TLS
    storage/                 bucket, IAM condition per identity
    secrets/                 secret containers + accessor bindings (no values)
    run_service/             a Cloud Run service (image ignored, see §7.3), probes, VPC egress
    run_worker_pool/         a worker pool
    run_job/                 a job (+ optional Cloud Scheduler trigger)
    edge/                    address, certificate, URL map, serverless NEGs, backends, Cloud Armor
    monitoring/              uptime checks, log-based metrics, alert policies, notification channel
    budget/                  billing budget and thresholds
  envs/
    staging/                 main.tf (calls the modules), variables, backend.tf (state prefix)
    production/
  scripts/
    new-secrets.sh           generates and stores secret values (§5.6)
    staging-sleep.sh / staging-wake.sh
```

- **Pinned versions:** `required_version` for Terraform and an exact `google` / `google-beta` provider version, with the lock file committed. Formatting and `terraform validate` run in CI.
- **Modules are ours and small**, not the large community modules: the owner should be able to read every resource. The Google-provided Cloud Run and Cloud SQL modules are good references but hide too much for learning.
- **Why Terraform** (and not Pulumi, `gcloud` scripts or the console): [ADR 0012](../adr/0012-infrastructure-as-code-terraform.md).

### 7.2 State

- **One GCS bucket** in the shared project (`<prefix>-tfstate`), versioned, uniform access, public access prevention, no one but the owner and the Terraform service account can read it. The state of each environment has its own prefix (`envs/staging`, `envs/production`, `bootstrap`).
- The GCS backend locks the state during an apply, so two applies can't race.
- **State holds what Terraform knows**: resource ids, IPs, the Redis AUTH string (Memorystore returns it as an attribute; unavoidable). That is why the bucket is locked down and secret values are otherwise kept out (§5.6).
- The bootstrap stack's own state starts local and is migrated into the bucket it creates (`terraform init -migrate-state`), the usual chicken-and-egg answer.

### 7.3 Who owns what

| Thing | Owner | Why |
|---|---|---|
| Projects, APIs, network, Cloud SQL, Redis, bucket, secrets (containers), IAM, load balancer, DNS, monitoring, budgets | **Terraform** | Reviewed in PRs, reproducible |
| Cloud Run services', pools' and jobs' **configuration** (CPU, memory, env vars, secrets, scaling, VPC) | **Terraform** | Same |
| Which **image** they run | **The pipeline** (`gcloud run deploy --image …@sha256:…`) | Deploys happen many times a day; Terraform ignores the image (`lifecycle { ignore_changes = [template[0].containers[0].image, client, client_version] }`) so the two never fight |
| Secret **values**, the `postgres` password | `new-secrets.sh` | Never in state or git |
| Database roles, database, extensions | `db-bootstrap` job | Needs SQL (§5.2) |
| Schema | Alembic via the `migrate` job | As today |

**Who runs Terraform:** the owner, from their machine, impersonating a `terraform` service account (`gcloud auth application-default login` + `impersonate_service_account`), for both environments. CI runs `terraform fmt -check`, `validate` and **`plan` for staging** on PRs that touch `infra/` (with a read-only service account) and posts the plan. Applying from CI is a later step, once the owner is comfortable reading plans; this keeps the most powerful credentials off GitHub at first.

### 7.4 Artifact Registry and images

- One Docker repository in the shared project, in the region. Both environments' runtime service agents get `roles/artifactregistry.reader` on it; CI gets `writer`.
- **Two images:** `backend` (API, worker and every job: the command differs) and `web`. Tags are the git SHA; deploys always reference the **digest**.
- `backend/Dockerfile` gets a production stage: a non-root user, no build tools in the final image (`gcc` only in a builder stage), the same `uv` pin. The web image is the standalone build of `Dockerfile.e2e` (R1 may already harden it; reuse theirs).
- A cleanup policy keeps the last 20 versions per image plus anything deployed in the last 90 days, so storage stays near the free tier.

### 7.5 GitHub Actions with Workload Identity Federation

No service-account key exists anywhere. GitHub's OIDC token is exchanged for short-lived Google credentials:

- A **workload identity pool** `github` in the shared project with an **OIDC provider** for `https://token.actions.githubusercontent.com`, and an **attribute condition** `assertion.repository == "pavanraut131/AI-Recruitment-Platform"` (no other repository can use it, even a fork).
- Service accounts and who may impersonate them:

| Service account | Can be impersonated by | Roles |
|---|---|---|
| `ci-build` (shared) | any workflow on `master` of this repository | Artifact Registry writer |
| `ci-deploy-staging` | the `deploy-staging` job on `master` (`assertion.ref == "refs/heads/master"`) | Cloud Run developer on staging, `iam.serviceAccountUser` on staging's runtime accounts, run jobs |
| `ci-deploy-prod` | the `deploy-production` job running in the GitHub **environment `production`** (`assertion.environment == "production"`), which requires the owner's approval | the same on production |
| `ci-plan` | PRs touching `infra/` | Viewer on staging (plan only) |

- Workflows use `google-github-actions/auth` (pinned to a commit SHA, like every third-party action in a deploy job) with `permissions: id-token: write` only in those jobs.

### 7.6 The pipeline: build once, promote

```
merge to master ──▶ CI (unchanged checks) ──▶ build backend + web images (tag = SHA), push
                                          ──▶ staging: run job migrate (new image) ─▶ wait
                                          ──▶ staging: deploy worker pool, api, web (by digest)
                                          ──▶ staging: smoke test (GET /api/v2/auth/providers,
                                              the login page, check_rls through the ops job)
release (owner) ──▶ workflow_dispatch with a SHA that is live on staging
                ──▶ GitHub environment "production": owner approves
                ──▶ production: migrate ─▶ deploy worker, api, web (same digests) ─▶ smoke test
```

- **Same images in both environments.** Everything that differs (hostnames, sizes, secrets) is runtime configuration. This needs one frontend change: the API URL is baked into the client bundle at build time today (`NEXT_PUBLIC_API_URL`), and `proxy.ts` parses it as an absolute URL. E5-03 makes "same origin" the deployed mode: the client calls relative `/api/v2/…`, and `proxy.ts` treats the API as being on the page's host. Then one `web` image works for staging and production.
- **Order:** migrate → worker → api → web. Migrations are expand-only for this release (the practice since E0), so the old revisions keep working on the new schema; the worker goes first so new task arguments have a consumer before the API sends them; the API before the web so new endpoints exist before the UI calls them.
- **Deploys don't wait for traffic shifting games:** Cloud Run moves 100 % to the new revision once it is healthy (startup probe). Gradual rollouts (`--no-traffic` + tag + shift) are possible later.
- **The E2E suite** keeps running against Compose in CI as today; the staging smoke test is deliberately small.

### 7.7 Migrations as a job

- `migrate`: the backend image, command `alembic upgrade head`, `MIGRATION_DATABASE_URL` from the owner password, timeout 30 minutes, **no retries** (a half-applied migration is investigated, not retried blindly), parallelism 1.
- The pipeline updates the job's image to the new digest, executes it with `--wait`, and stops the deploy if it fails. The running revisions are untouched, because they never depended on the new schema.
- **Contract migrations** (dropping a column the old code reads) ship in a later release than the code that stopped using it, as in E0 and E2. Data backfills (`backfill_*` commands) run as `ops` job executions, not in `migrate`.
- `alembic downgrade` is **not** part of rollback (§7.8).

### 7.8 Rollback

| What went wrong | Rollback |
|---|---|
| A bad `api` or `web` release | `gcloud run services update-traffic api --to-revisions=<previous>=100` (seconds), then fix forward. `make rollback-<env> SERVICE=api` wraps it. |
| A bad worker release | Redeploy the previous digest to the pool (worker pools keep revisions too) |
| A bad migration that failed | Nothing to roll back in the app (it was not deployed); fix the migration |
| A migration that succeeded but is wrong | Fix forward with a new migration. If data was damaged: **point-in-time restore** to a new instance (§8.1) and a runbook-guided switch |

Because migrations are expand-only per release, the previous revision always runs on the current schema; that is what makes the one-command rollback safe.

### 7.9 Staging data

Staging is seeded with R2's demo data: an `ops` job execution runs `python -m app.devtools.seed_demo --if-empty` against staging (refused when `APP_ENV=production`). It uploads through the API and the worker processes the PDFs, so it also exercises the deployed pipeline end to end. Whether `seed_demo` talks to the API over HTTP (then the job needs the staging URL and a seeded account) or in process is R2's design; E5-11 adapts the job to it. `--reset` gives a clean demo before a pitch. Staging uses Gemini with its own paid-tier key, so the demo profiles are real model output.

### 7.10 Configuration per environment

Non-secret settings are Terraform variables, set per environment in `envs/<env>/terraform.tfvars`:

| Setting | Staging | Production |
|---|---|---|
| `APP_ENV` | `staging` | `production` |
| `DEBUG` | `false` (today's default is `true`: SQL echo and console logs; E5-02 makes the settings refuse `true` outside development) | `false` |
| `FRONTEND_URL`, `API_PUBLIC_URL`, `CORS_ORIGINS` | `https://staging.<domain>` | `https://app.<domain>` |
| `EMAIL_BACKEND`, `SMTP_*`, `EMAIL_FROM` | `smtp`, the provider's staging stream | `smtp`, the live stream |
| `AI_PROVIDER`, `GEMINI_MODEL` | `gemini` | `gemini` |
| `STORAGE_BACKEND`, `GCS_BUCKET` | `gcs`, the env's bucket | same |
| `TRUSTED_PROXY_HOPS` | 2 | 2 |
| `PHONE_DEFAULT_REGION` | the market's region (`GB`, `IN`, …) | same |
| `OIDC_*_CLIENT_ID` | the staging registrations | the production registrations |
| Pool sizes, `MAX_UPLOAD_REQUEST_MB` | §4.4, §4.6 | same |

## 8. Operations

### 8.1 Backups, point-in-time recovery, RPO and RTO

| | Production target | How |
|---|---|---|
| **RPO** (data we may lose) | **≤ 5 minutes** for the database; 0 for PDFs not yet deleted | Cloud SQL PITR replays the transaction log to any second in the last 7 days; daily automated backups kept 14 days, stored **in the region**. PDFs are in GCS (11 nines durability; soft delete 7 days) |
| **RTO** (time to be back) | **≤ 4 hours**, business hours (one person on call) | Restore to a **new** instance (`gcloud sql instances clone --point-in-time`), point the secrets/URLs at it, redeploy. The runbook is written and **rehearsed on staging** in E5-13 with a timed drill |
| Redis | No backup | Transient by design (§5.4); `reset_stuck` re-queues stuck resumes |
| Terraform state | Bucket versioning | Older state versions recoverable |

- A zone outage with a zonal instance: the instance is unavailable until the zone returns, or we restore the latest backup into another zone (minutes to an hour for a small database). That is the price of not paying for HA (§15).
- **Backups keep deleted data** for their retention (14 days of backups, 7 of logs); the privacy notice says so (§9.4).
- A **monthly restore check** (a Scheduler-triggered job, or a calendar reminder at first): restore yesterday's backup to a throwaway instance, run `verify_people_applications` and `check_rls`, delete it. Backlog, after E5-13's first manual drill.

### 8.2 Logs and personal data

- **Format.** The app already logs JSON through structlog. Cloud Logging reads a JSON line's `severity` and `message` fields; ours are `level` and `event`, so every line would show as "Default" severity. E5-02 adds a processor that writes `severity` (and `message`) and puts exception tracebacks where **Error Reporting** finds them, and binds the request's `trace` field from `X-Cloud-Trace-Context` so log lines group by request.
- **uvicorn's access log is turned off in deployed environments** (`--no-access-log`). Cloud Run writes its own request log for every request (method, URL, status, latency, user agent, client IP), so ours was a duplicate.
- **Search terms (E2 carry-over).** Cloud Run's request log records the full URL, so `GET /api/v2/people?q=ada@example.com` is logged by the platform whatever uvicorn does. Decision:
  1. Cloud Run's request logs go to a dedicated **log bucket `requests` with 14-day retention**, in the region; they are excluded from `_Default`.
  2. Application logs go to a regional bucket `app` with **30-day retention** (the default), excluding `_Default` (which is global on a project without an organization policy; to confirm in E5-10).
  3. The load balancer's own logging stays off (§6.1).
  4. Moving search terms out of the URL (a `POST` search) is not worth it today; E7 revisits with the retention policy. This closes the backlog item "Search terms in the access log" for E5.
- **Never logged** (unchanged from E2): passwords, tokens, session ids, CSRF values, the OIDC callback's `code`/`state`. E5-02's test extends `tests/identity/test_secrets_in_logs.py` to the new format.
- **Cost:** Cloud Logging's first 50 GiB per project a month are free (unverified for 2026); this app writes far less.

### 8.3 Metrics, uptime checks and alerts

Notifications go to the owner's email (and optionally the Google Cloud mobile app). Alerts are Terraform (`modules/monitoring`).

| Alert | Signal | Threshold (production; staging: email only, office hours) |
|---|---|---|
| Site down | Uptime check on `https://app.<domain>/login` and `/api/v2/auth/providers` from 3 regions | 2 consecutive failures |
| API errors | Cloud Run `request_count` with 5xx, ratio | > 2 % for 5 min |
| API slow | `request_latencies` p95, excluding the SSE path | > 2 s for 10 min |
| Stuck resumes | Log-based metric from the `stuck` job (every 30 min: resumes `queued`/`processing` for over 30 min) | > 0 twice in a row |
| Worker down | Worker pool instance count, or no `celery worker ready` log after a deploy | 0 instances for 5 min |
| Database | Cloud SQL CPU, memory, disk use, connections vs `max_connections` | > 80 % for 15 min |
| Redis | Memorystore memory use; `ratelimit_unavailable` log metric | > 80 %; any |
| Security signals | Log metrics: `unsafe_database_role` (start-up check), `auth.rate_limited` spikes, `email_failed` | any; > 50/h; any |
| Spend | Billing budget (§8.8) | 50 %, 90 %, 100 % actual, 100 % forecast |

### 8.4 Error tracking

**Google Cloud Error Reporting** for the backend: free, no SDK, it groups exceptions from the logs once they are in its format (E5-02). **Browser errors are not captured** by anything today; Sentry's free plan would add that, but it is another processor of personal data (error payloads include URLs and sometimes form values). Backlog: decide with E7.

### 8.5 Email provider

The app sends SMTP already (`EMAIL_BACKEND=smtp`); every provider below offers SMTP on port 587 with STARTTLS (Google Cloud blocks outbound port 25, not 587). Prices from 2026 comparison pages, not verified on each vendor's site [S17]:

| Provider | Free | Entry price | Strengths | Weak spots |
|---|---|---|---|---|
| **Postmark** (recommended) | 100 emails/month | ~$15/month for 10,000 | Transactional only, strong deliverability, **separate message streams**, bounce and spam-complaint **webhooks**, test/sandbox mode (unverified that sandbox servers still exist) | No useful free tier |
| Resend | 3,000/month, 100/day | ~$20/month for 50,000 | Developer-friendly, generous free tier (enough for staging and the first customer) | Younger company; fewer deliverability controls |
| Amazon SES | Unclear for new accounts | $0.10 per 1,000 | Cheapest at volume | An AWS account, a sandbox to leave by request, bounce handling through SNS: much more setup |
| Brevo | 300/day | ~$9–15/month | Big free tier | Marketing-first product; shared IP reputation |
| SendGrid | 60-day trial only | ~$20/month | Well known | No free plan any more; shared-IP deliverability complaints |

**Recommendation: Postmark** for production, because invitations and password resets are the product's front door and must arrive; it also answers the backlog's "undeliverable email" item with bounce webhooks (a later ticket: mark an invitation "not delivered"). Staging uses a **separate Postmark server** (its own token and stream) so test mail never hurts production's reputation; if the owner prefers $0 at first, **Resend's free tier** works for both until the first paying customer.

**Domain authentication** (all in Cloud DNS, Terraform):
- Send from a subdomain, e.g. `no-reply@mail.<domain>` (production) and `no-reply@staging-mail.<domain>`, so the apex's reputation and records stay clean.
- **DKIM**: the provider's selector record(s). **SPF**: on the custom Return-Path subdomain the provider asks for (e.g. `pm-bounces.mail.<domain>` CNAME), which also aligns SPF for DMARC. **DMARC**: `_dmarc.<domain>` `v=DMARC1; p=none; rua=mailto:…` for the first 2–4 weeks, then `p=quarantine` once reports show only our provider sending. Gmail's and Yahoo's sender requirements expect all three.
- Seeded demo users have `.example` addresses (R2), which can't receive mail: on staging, invitations to them fail at the provider, not in the app. The demo flow uses the owner's real addresses for invitation and reset demos.

### 8.6 Google and Microsoft sign-in

One registration **per environment and provider**, so a staging secret can never sign anyone into production, and redirect URIs stay exact:

| Provider | Where | Redirect URI |
|---|---|---|
| Google | OAuth client in **the environment's own project** (APIs & Services → Credentials), consent screen External, scopes `openid email profile` | `https://staging.<domain>/api/v2/auth/oidc/google/callback`, `https://app.<domain>/api/v2/auth/oidc/google/callback` |
| Microsoft | App registration in the owner's Entra tenant, multitenant (`organizations`), optional claims `email` and `xms_edov` (README "Enable Google/Microsoft sign-in") | `https://staging.<domain>/api/v2/auth/oidc/microsoft/callback`, `https://app.<domain>/…/microsoft/callback` |

- With one origin, `API_PUBLIC_URL` equals `FRONTEND_URL` (the env's `https://` URL), which the settings already require to be https.
- **Google:** with only non-sensitive scopes the app can be published "In production" without Google's review, but showing a logo requires brand verification (to confirm at registration). Until published, only listed test users can sign in.
- **Microsoft:** many Entra tenants only let users consent to apps from **verified publishers**; otherwise an admin must consent for the whole tenant. Publisher verification needs a Microsoft AI Cloud Partner Program id (free to join, owner decision §15). Client secrets expire (24 months at most): the expiry date goes into the runbook and a calendar reminder.
- **The real-provider check (E2 carry-over)** happens on staging in E5-09: a Google account, an Entra work account with `xms_edov`, one tenant without it, and the invitation path, with findings recorded in the PR.

### 8.7 Flower

Flower's value is a live view of queues and workers; its risks are a web UI with task arguments (agency ids, and email payloads before E2-11's redaction) and default credentials (E2 carry-over).

**Decision: Flower is not deployed** in staging or production at first. Instead:
- the `stuck` job and its alert (§8.3) watch the pipeline;
- the `ops` job can run `celery inspect active` / `celery inspect stats` and a queue-length print on demand;
- worker logs already name every task with its agency.

If the owner wants Flower on staging, it runs as a Cloud Run service with **IAP** in front (Cloud Run's built-in IAP integration, so only the owner's Google account gets in; to verify that it is GA in the region) and **no basic-auth defaults**; never in production without IAP.

### 8.8 Cost controls

- **Budgets:** a billing-account budget (owner decision §15; recommended $350/month) with email alerts at 50 %, 90 % and 100 % of actual spend and 100 % of forecast, plus per-project budgets (staging $130, production $250). **Budgets alert, they don't stop spending.** Automatically disabling billing on a budget breach would delete production's service, so we don't.
- **Hard ceilings** that do limit spend: `max instances` on every service (3), the worker pool's fixed count, Cloud SQL tier and storage cap (automatic increase limit), Cloud Armor's rate limits, and the AI provider's own spend cap on its key.
- **Staging sleeps** outside working hours (§10 shows the difference): `staging-sleep.sh` sets the worker pool to 0 instances and the Cloud SQL activation policy to `NEVER`; `staging-wake.sh` reverses it (Cloud SQL takes a few minutes to start). A Scheduler job runs sleep at 20:00 local every day, so a forgotten wake-up doesn't cost the night. Redis and the load balancer can't sleep. Services already scale to zero.
- **Free tiers:** Cloud Run's monthly free allowance is per billing account and roughly covers staging's services; new Google Cloud accounts have usually received trial credit (it was $300 for 90 days; check eligibility, unverified for 2026).
- **Committed use discounts** for production's Cloud SQL (25 % for one year on vCPU and memory [S6]) once the size has been stable for two months.

### 8.9 Operator commands in the cloud

The `ops` job (backend image, VPC access, both database URLs, the bucket) runs one command per execution with arguments: `gcloud run jobs execute ops --args=python,-m,app.devtools.check_rls --wait`. `make ops-<env> CMD="…"` wraps it. Executions and their logs are kept, which is an audit trail laptops never gave us. Commands: `check_rls`, `verify_people_applications`, `reset_stuck`, `storage_orphans`, `identity.cli create-agency`, `seed_demo` (staging), `celery inspect …`.

## 9. Security

### 9.1 Service accounts and IAM

One service account per workload, created by Terraform, each with only what it uses. No user-managed keys exist for any of them (an organization policy enforces it once there is an organization, §15).

| Service account | Runs | Roles (scoped to the resource, not the project, wherever possible) |
|---|---|---|
| `web-sa` | `web` | none |
| `api-sa` | `api` | Secret accessor on `secret-key`, `db-app-password`, `redis-*`, `smtp-password`, `gemini-api-key`, `oidc-*`; Storage **object creator + object deleter + viewer** on the bucket with the `agencies/` condition; Cloud Trace agent |
| `worker-sa` | worker pool, `purge`, `stuck` | Secret accessor on `secret-key`, `db-app-password`, `redis-*`, `smtp-password`, `gemini-api-key`; Storage **object viewer** with the condition |
| `migrate-sa` | `migrate` | Secret accessor on `db-owner-password` |
| `ops-sa` | `ops`, `db-bootstrap` | Secret accessor on the three database passwords and Redis; Storage object admin with the condition (for `storage_orphans`) |
| `scheduler-sa` | Cloud Scheduler | Run invoker on `purge`, `stuck`, and the sleep job |
| `ci-*`, `terraform` | §7.3, §7.5 | As listed there |

The owner's own account is project Owner during E5 (bootstrap needs it) and moves to a narrower role plus `terraform` impersonation at the end of E5-13.

### 9.2 Secrets handling rules

1. Secret values exist only in Secret Manager, in memory of the process that uses them, and briefly in the owner's terminal when generated. Never in git, `.tfvars`, Terraform state (except the Redis AUTH string, §7.2), CI variables, or logs.
2. No `.env` file is used in a deployed environment; the settings read the environment Cloud Run builds.
3. Every secret has an owner and a rotation procedure in the runbook (generate a new version, redeploy, disable the old version after a day).
4. The template values are refused by the settings outside development (E2-11 did this for `SECRET_KEY`); E5-02 extends the same check to the database passwords and SMTP credentials when they equal `.env.example`'s.

### 9.3 E2 carry-overs

| Carry-over (E2 spec §10, roadmap note, backlog) | Where E5 handles it |
|---|---|
| SSE streams re-check the session every 60 s | **E5-04** (before staging is public) |
| No default Flower credentials | Flower not deployed (§8.7) |
| No default MinIO credentials | MinIO not deployed; GCS with no keys (§5.5) |
| No template database passwords | Generated per environment (§5.6), refused by the settings (§9.2) |
| Mailpit is development only | Real provider (§8.5); the console backend is already refused outside development |
| Real Google and Microsoft sign-in check | **E5-09** on staging (§8.6) |
| Search terms in the access log are personal data | §8.2 (access log off, request-log bucket with 14-day retention) |
| Rate-limiter fail-open | Keep fail-open, alert (§5.4) |
| One origin for frontend and API; the proxy redirect needs one host | §6.1 and E5-03 |
| Client IP behind the load balancer (`--forwarded-allow-ips`, E2 §4.6) | §6.5, E5-02 |
| Per-prefix bucket policies | §5.5: IAM condition on `agencies/`, close the item |
| `Content-Disposition` through CORS | Moot on one origin: close the item |
| Undeliverable email | Provider with bounce webhooks chosen (§8.5); the "not delivered" state stays in the backlog |
| Frontend `npm audit`, `pip-audit` | Already clean or non-blocking in CI (E2-11); E5-13 re-runs both before production |
| Gemini SDK archived (`google-generativeai`) | Not blocking E5; E3 moves to `google-genai` (it also enables Vertex AI, §9.4) |

### 9.4 Candidate personal data

E5 is where real candidates' CVs first leave a laptop. In scope for E5:

- **Region:** all data at rest (database, backups, bucket, logs) in the chosen region (§3.3).
- **Deletion:** deleting a campaign or an application removes the PDFs (B6 fix); GCS soft delete keeps them 7 days, database backups 14 days and PITR logs 7 days. These numbers go into the privacy notice the owner gives customers.
- **Gemini:** the **free tier of the Gemini API may use prompts to improve Google's products**; candidate data must only go through a **paid-tier** key (billing enabled on the key's project). Gemini API traffic is not pinned to our region; Vertex AI in the region would be (E3).
- **Processors** the owner must list for customers: Google Cloud (hosting; accept the Cloud Data Processing Addendum in the console), the email provider, Google (Gemini), and Microsoft/Google only as sign-in identity providers.
- **Access:** nobody reads production data except through the `ops` job; every execution is logged.

Out of scope, **for E7 or later** (listed so they are not forgotten): a retention policy and automatic deletion of old candidates; erasure of one Person across campaigns on request (GDPR Art. 17 / DPDP); export of an agency's data; a records-of-processing document; a DPA template for agencies; pgaudit.

## 10. Cost estimate

**Read with care.** List prices in US dollars, before taxes and free tiers, read on 2026-11-30 (sources in §16). Several rates come from third-party pages that cite Google's pricing pages (Google's own pricing pages did not render for automated reading), and some are from memory and marked so. Region `europe-west1` (Tier 1); where only a us-central1 rate was found, it is used and marked. The Google Cloud pricing calculator should be run once by the owner before approval, with the final region.

**Assumptions:** one agency, 10 users, 2,000 resumes a month (about 100 per working day, most of them text PDFs of about 300 KB), users active about 9 hours a day on 22 working days, a campaign page (SSE) open most of that time, about 500,000 requests a month, about 20 GB a month out to browsers.

### 10.1 Production (first customer)

| Item | Size | Calculation | $/month |
|---|---|---|---|
| Cloud Run `api` | 1 vCPU, 1 GiB, min 1, request-based | 198 active h × $0.0954/h + 532 idle h × $0.018/h (idle rates [S5]) | ~29 |
| Cloud Run `web` | 1 vCPU, 512 MiB, min 1 | idle all month $9.86 [S5] + ~30 active h | ~12 |
| Worker pool `worker` | 1 × (1 vCPU, 2 GiB), always on | 2.63 M s × ($0.000011244 + 2 × $0.000001235) [S5] | ~36 |
| Cloud Run jobs + Scheduler | `stuck` every 30 min, `purge` daily, `migrate` per deploy | 1,460 × 1 min × 1 vCPU/0.5 GiB at job rates | ~2 |
| Cloud SQL | `db-custom-1-3840`, zonal, 20 GB SSD, backups | $49.31 + 20 × $0.17 + ~$1 backups [S6] | ~54 |
| Memorystore Redis | Basic, 1 GB | 730 h × $0.049 (us-central1 rate) [S12] | ~36 |
| Load balancer | HTTPS + HTTP-redirect rules, ~20 GB processed | $0.025/h first rule ($18.25); the second rule $0 or $7.30 depending on how the "first five" bundling applies [S16] | 18–26 |
| Cloud Armor | 1 policy, 4 rules, 0.5 M requests | $5 + 4 × $1 + 0.5 × $0.75 [S16] | ~10 |
| Secret Manager, GCS, Cloud DNS, Logging, Monitoring | ~12 secret versions, < 10 GB stored in year one, 1 zone, logs under the free allotment | from memory, unverified | ~2 |
| Internet egress | ~20 GB | ~$0.12/GB, from memory, unverified | ~2 |
| **Google Cloud subtotal** | | | **~200–210** |
| With Cloud SQL HA | | instance and storage doubled | +~52 |
| Email (Postmark) | 10,000/month plan | [S17] | 15 (Resend free: 0) |
| Gemini API | 2,000 resumes × 2 calls × ~6k input + ~1k output tokens, `gemini-2.5-flash` | from memory of Gemini 2.5 Flash list prices, unverified; E3 will meter it | ~15–25 |
| **All-in** | | | **~230–250** (HA: ~285–300) |

### 10.2 Staging (scale to zero where possible)

| Item | Sleeping nights and weekends (recommended) | Always on |
|---|---|---|
| Cloud Run `api`, `web` (min 0, ~60 h and ~30 h active; mostly inside the free tier) | ~9 | ~9 |
| Worker pool (1 vCPU, 2 GiB; ~220 h awake vs 730 h) | ~11 | ~36 |
| Jobs + Scheduler | ~1 | ~1 |
| Cloud SQL `db-g1-small`, 10 GB (instance billed only while running; storage always) | ~10 | ~27 |
| Memorystore Redis Basic 1 GB (can't sleep) | ~36 | ~36 |
| Load balancer (can't sleep) | 18–26 | 18–26 |
| Cloud Armor | ~10 | ~10 |
| Secrets, GCS, DNS, logs, egress | ~2 | ~2 |
| **Staging total** | **~95–105** | **~140–147** |

### 10.3 Shared project and the total

Artifact Registry (~5 GB after cleanup, $0.10/GB beyond 0.5 GB free, unverified) and the state bucket: **~$1**.

**Total, both environments, staging sleeping: about $300–315 a month for Google Cloud, plus about $15 email and $15–25 AI.** Fixed costs dominate: Redis, the load balancers and Cloud Armor are about $130 of it whatever the traffic.

**Levers if that is too much** (each is a deliberate trade, not a default):

| Lever | Saves/month | Cost of the trade |
|---|---|---|
| Staging without Cloud Armor | ~10 | Staging no longer tests the edge rules |
| Staging Cloud SQL on `db-f1-micro` | ~18 always-on, ~4 sleeping | 25 connections, 0.6 GB: tight (§5.1) |
| Staging Redis on Valkey `shared-core-nano` (no AUTH) | ~13 | Different networking from production; no authentication (§5.4) |
| Production worker on a small VM (plan B in ADR 0011) | ~10–20 | A server to patch; a second deployment model |
| Destroy staging between demo periods (`terraform destroy` minus the state and DNS) | ~95 | 30–60 min to recreate; a good drill of the Terraform, actually |
| 1-year CUD on production Cloud SQL | ~10 | A commitment |

## 11. To confirm with R1's findings

R1 (`r1-release-stack`, Sprint 9) runs the app under `APP_ENV=staging` behind Caddy on one HTTPS origin. Before E5-02, E5-03 and E5-06 start, read R1's PR and confirm or correct:

1. **Proxy headers:** the `X-Forwarded-For` / `X-Forwarded-Proto` that reach uvicorn behind Caddy, what uvicorn makes of them with R1's flags, and whether the rate limiter sees the real client (feeds §6.5's `TRUSTED_PROXY_HOPS`).
2. **One-origin frontend build:** the `NEXT_PUBLIC_API_URL` value R1 used, whether `proxy.ts`'s cookie redirect works, and whether `next.config.ts`'s `/api` rewrite is harmless when the proxy routes `/api` first (§7.6, E5-03).
3. **Memory and CPU per service** under production settings, idle and during a 50-resume upload (feeds §4.4's sizes).
4. **Start-up time** of the API and the web server from a cold container (feeds min instances, §4.4).
5. **SSE through a reverse proxy:** buffering, the 15 s pings, reconnects after the proxy closes a stream.
6. **Upload size through the proxy:** any body limit hit before the API's; how a 50 × 10 MB drop behaves (§4.6).
7. **Settings that broke under `APP_ENV=staging`** (each one a production check to carry into Terraform variables), including `DEBUG`, SMTP over STARTTLS, and `SESSION_COOKIE_SECURE`.
8. **The full list of variables and secrets** R1's generator writes (cross-check §5.6 and §7.10).
9. **Celery on `SIGTERM`:** what a `docker stop` with a 10 s grace does to a task in flight (§4.3).
10. **Security headers on the frontend's responses** (HSTS, `X-Content-Type-Options`, CSP if any): what Caddy adds that the load balancer must add instead (§6.2).
11. **The production web image:** whether R1 hardened `Dockerfile.e2e` (non-root, no dev dependencies) so E5 reuses it.

## 12. Plan (Sprints 10–11)

| Ticket | Title | Size | Sprint |
|---|---|---|---|
| E5-01 | GCP foundation: projects, budget, Terraform bootstrap and state, Artifact Registry, Workload Identity Federation | M | 10 |
| E5-02 | Backend ready for Cloud Run: GCS storage, Cloud Logging format, client IP, pool and upload limits, deployed defaults, production image | L | 10 |
| E5-03 | Frontend on one origin: relative API URL, `proxy.ts`, uploads batched by size, production image | S | 10 |
| E5-04 | SSE streams re-check the session every 60 s | M | 10 |
| E5-05 | Staging data layer: network, Cloud SQL, Redis, bucket, secrets, `db-bootstrap` | L | 10 |
| E5-06 | Staging services and edge: Cloud Run, worker pool, jobs, load balancer, certificate, DNS, Cloud Armor | L | 10 |
| E5-07 | Deploy pipeline: build once, migrate, deploy staging on `master`, smoke test, rollback command | M | 10 |
| E5-08 | Email in the cloud: provider, domain authentication, staging and production streams | M | 11 |
| E5-09 | Google and Microsoft sign-in on staging with real accounts | S | 11 |
| E5-10 | Observability: log buckets and retention, alerts, uptime checks, Error Reporting, `stuck` job | M | 11 |
| E5-11 | Staging demo data and sleep/wake | S | 11 |
| E5-12 | Production environment and promotion with approval | L | 11 |
| E5-13 | Launch check: restore and rollback drills, security and cost review; close E5 | M | 11 |

**Order:**
- **Sprint 10 (staging running and reachable):** E5-01 first (needs the owner's decisions 1–3 and 6 of §15). In parallel from day one: E5-02, E5-03, E5-04 (code only). E5-05 after E5-01; E5-06 after E5-05 with E5-02 and E5-03 merged; E5-07 after E5-01 (build) and E5-06 (deploy). **Sprint goal: `https://staging.<domain>` serves the app from a pipeline-built image, a user can sign in with a password and process an uploaded resume.**
- **Sprint 11 (operable, then production):** E5-08, E5-09, E5-10 and E5-11 in parallel after E5-06/07; E5-12 after them; E5-13 last.

### E5-01 · GCP foundation
**Size:** M  ·  **Branch:** `e5-01-gcp-foundation`  ·  **Depends on:** this spec approved; owner decisions §15 (1) account and billing, (2) region, (3) domain, (6) budget

**Goal:** The shared project, the state bucket and keyless CI access exist, created by Terraform, so every later ticket is a reviewed `plan`.

**Acceptance criteria**
- [ ] The owner creates (or approves) the three projects and links billing; the steps are in `infra/README.md` in the order they were done.
- [ ] `infra/bootstrap` (Terraform, pinned versions, lock file committed): enables the needed APIs, creates the state bucket (versioned, uniform access, public access prevention), Artifact Registry (with a cleanup policy), the workload identity pool and GitHub provider restricted to this repository, the `ci-*` and `terraform` service accounts and their bindings (§7.5). Its state is migrated into the bucket.
- [ ] Billing budget with the thresholds of §8.8 and the owner's email as channel.
- [ ] A CI job `infra` runs `terraform fmt -check` and `validate` on PRs touching `infra/`.
- [ ] A throwaway workflow run proves a GitHub job can push an image to Artifact Registry without any key; then it is removed or kept as E5-07's base.
- [ ] Cloud DNS zone created and delegated from the registrar (`dig NS`).

**Concept to learn:** Terraform state and backends, providers and lock files; Workload Identity Federation (OIDC token exchange, attribute conditions); project and billing structure.

**Notes:** If the owner sets up a Cloud Identity Free organization on the domain (§15 decision 1), add the organization policies here: no service-account key creation, resource locations limited to the region, uniform bucket access.

### E5-02 · Backend ready for Cloud Run
**Size:** L  ·  **Branch:** `e5-02-backend-cloud-ready`  ·  **Depends on:** — (R1's findings, §11, items 1, 3, 7–9)

**Goal:** The backend image runs correctly on Cloud Run with GCS, Cloud Logging, the load balancer's headers and Cloud SQL's connection limits, while Compose keeps working unchanged.

**Acceptance criteria**
- [ ] `app.platform.storage`: a GCS implementation (`google-cloud-storage`, no keys) behind the same functions, chosen by `STORAGE_BACKEND=s3|gcs`; `ensure_bucket_exists` is a no-op for `gcs`; tests with a fake client; MinIO stays the default.
- [ ] Logging: `severity` and `message` fields, tracebacks in an Error Reporting-compatible form, the trace id from `X-Cloud-Trace-Context`; `test_secrets_in_logs` covers the new format.
- [ ] Client IP from `X-Forwarded-For` at `TRUSTED_PROXY_HOPS` from the right (§6.5), with tests for forged headers; used by the rate limiter and audit events.
- [ ] Pool sizes as settings for the API and the workers (§4.4); `broker_transport_options.visibility_timeout` set, with the retry countdowns measured against it (§4.3).
- [ ] Uploads: the API refuses a request body over `MAX_UPLOAD_REQUEST_MB` with a 413 problem before reading it (§4.6).
- [ ] Settings: database URLs can be built from parts (§5.6); `DEBUG=true` and `.env.example`'s database and SMTP values are refused outside development (§9.2).
- [ ] `backend/Dockerfile` production stage: non-root user, no compiler in the final image; `uvicorn --no-access-log`, `--port $PORT`, a graceful-shutdown timeout under 10 s.
- [ ] Compose, CI and the E2E stack still pass unchanged.

**Concept to learn:** twelve-factor configuration; Cloud Logging's structured log format; `X-Forwarded-For` trust chains; connection budgets on managed Postgres.

### E5-03 · Frontend on one origin
**Size:** S  ·  **Branch:** `e5-03-frontend-one-origin`  ·  **Depends on:** — (R1's findings, items 2, 6, 10, 11)

**Goal:** One `web` image serves any environment, calling the API on its own origin, and never sends an upload Cloud Run would refuse.

**Acceptance criteria**
- [ ] A same-origin mode (e.g. `NEXT_PUBLIC_API_URL=/`): the client calls relative `/api/v2/…`, `proxy.ts` treats the API as on the page's host, and the `/api` rewrite is only configured for an absolute API URL. Unit tests for both modes; development unchanged.
- [ ] The upload queue splits drops by total size (≤ `MAX_UPLOAD_REQUEST_MB`) as well as count; the dropzone's help text says so; tests.
- [ ] The production `web` image (R1's, or `Dockerfile.e2e` hardened: non-root, standalone) builds without any environment-specific argument.

**Concept to learn:** build-time vs run-time configuration in Next.js; "build once, deploy many".

### E5-04 · SSE streams re-check the session
**Size:** M  ·  **Branch:** `e5-04-sse-recheck`  ·  **Depends on:** —

**Goal:** An open event stream ends within a minute of its session ending, its membership being deactivated, or its campaign leaving the user's scope (E2 spec §6.3; backlog).

**Acceptance criteria**
- [ ] On the keep-alive tick every 60 s the stream re-authenticates the session (one short query on a connection taken from the pool and given back at once) and checks the campaign is still in scope; it closes the stream otherwise.
- [ ] `tests/tenancy/test_sse_tenant`: logout, idle expiry, deactivation, and a client-scope change each close an open stream at the next check; an open stream holds no pooled connection between checks.
- [ ] The backlog item is removed; E2 spec §10's gap note points here.

**Concept to learn:** authorization for long-lived connections; async generators and cancellation in Starlette.

### E5-05 · Staging data layer
**Size:** L  ·  **Branch:** `e5-05-staging-data`  ·  **Depends on:** E5-01

**Goal:** Staging's network, database, Redis, bucket and secrets exist from Terraform, and the database has the two RLS roles, created the way Cloud SQL allows.

**Acceptance criteria**
- [ ] Modules `network`, `database`, `redis`, `storage`, `secrets` and `envs/staging` applied: private-IP Cloud SQL 16 (§5.1 settings, backups in the region, PITR on), Memorystore Basic with AUTH and TLS, the bucket (§5.5), secret containers and bindings (§9.1).
- [ ] `infra/scripts/new-secrets.sh` generates and stores the values (§5.6); no value is in state except Redis AUTH.
- [ ] `db-bootstrap` job: a Cloud SQL variant of `roles.sql` (§5.2), the `hireflow` database owned by `hireflow_owner`, `CREATE EXTENSION vector`; idempotent (run twice).
- [ ] Recorded in the PR: `rolbypassrls` and memberships of `postgres`, `hireflow_owner`, `hireflow_app` on Cloud SQL; `migrate` then `check_rls` (as `ops` executions) print OK.
- [ ] Runbook `docs/runbooks/cloud-database.md`: bootstrap, rotate a password, connect for break-glass.

**Concept to learn:** Private Service Access and VPC peering; Cloud SQL's `cloudsqlsuperuser` model vs a real superuser; role attributes in PostgreSQL 16.

### E5-06 · Staging services and edge
**Size:** L  ·  **Branch:** `e5-06-staging-services`  ·  **Depends on:** E5-05, E5-02, E5-03

**Goal:** `https://staging.<domain>` serves the app: web, API, worker and jobs on Cloud Run behind the load balancer.

**Acceptance criteria**
- [ ] Modules `run_service`, `run_worker_pool`, `run_job`, `edge`: services with the sizes and settings of §4.4, ingress `internal-and-cloud-load-balancing`, Direct VPC egress, secrets pinned by version; the worker pool on all queues; jobs `migrate`, `db-bootstrap`, `purge` (with its Scheduler cron), `stuck`, `ops`.
- [ ] Load balancer with the managed certificate, HTTP→HTTPS redirect, `/api/*` routing, HSTS header, Cloud Armor policy (§6.3) with OWASP rules in preview.
- [ ] The `*.run.app` URLs refuse direct requests; `curl` checks of redirect, certificate, headers and routing are in the PR.
- [ ] A password sign-in, an upload processed by the worker with live SSE updates, and a 429 from Cloud Armor's auth rule all work on staging.
- [ ] **SSE test:** 50 concurrent streams held for 15 minutes through the load balancer without drops (§4.5); results in the PR.
- [ ] The client IP the API logs is the tester's real address, also with a forged `X-Forwarded-For`.

**Concept to learn:** Cloud Run services vs worker pools vs jobs; serverless NEGs and URL maps; managed certificates; Cloud Armor rules.

### E5-07 · Deploy pipeline
**Size:** M  ·  **Branch:** `e5-07-deploy-pipeline`  ·  **Depends on:** E5-01; E5-06 for the deploy steps

**Goal:** A merge to `master` builds the images once and puts them on staging after migrating, and a bad release is one command to undo.

**Acceptance criteria**
- [ ] `.github/workflows/deploy.yml`: on `master` after CI, build and push `backend` and `web` (tag = SHA, BuildKit cache), run `migrate` with `--wait`, deploy worker → api → web by digest, smoke test (§7.6). Keyless (WIF), actions pinned to commit SHAs.
- [ ] A failing migration stops the deploy and leaves the running revisions untouched (demonstrated once with a deliberately broken branch on staging, then reverted).
- [ ] `terraform plan` for staging is posted on PRs touching `infra/`.
- [ ] `make rollback-staging SERVICE=api|web|worker` and its runbook section; tried once.
- [ ] The workflow is ready to take a SHA and an environment input for E5-12.

**Concept to learn:** build once, promote; deploying by digest; expand/contract and why it makes rollback safe.

### E5-08 · Email in the cloud
**Size:** M  ·  **Branch:** `e5-08-email-provider`  ·  **Depends on:** E5-06; owner decision §15 (4)

**Goal:** Invitations and password resets from staging arrive in real inboxes, authenticated for the domain, and production's sending is ready.

**Acceptance criteria**
- [ ] Provider account (owner), staging and production servers/streams, SMTP tokens in Secret Manager.
- [ ] DKIM, Return-Path/SPF and DMARC (`p=none` with reports) records in Terraform; the provider shows the domain verified; a test message passes SPF, DKIM and DMARC at Gmail ("Show original").
- [ ] Staging: an invitation and a password reset to the owner's address arrive and work end to end.
- [ ] The backlog's "undeliverable email" item is updated with the provider's bounce webhook as the way forward.

**Concept to learn:** SPF, DKIM, DMARC and alignment; sender reputation; transactional vs marketing email.

### E5-09 · Google and Microsoft sign-in on staging
**Size:** S  ·  **Branch:** `e5-09-oidc-real-providers`  ·  **Depends on:** E5-06

**Goal:** Real Google and Microsoft accounts sign in on staging, closing E2's real-provider carry-over.

**Acceptance criteria**
- [ ] Staging and production registrations with the exact redirect URIs of §8.6; secrets in Secret Manager; the client ids in Terraform variables.
- [ ] On staging: a Google account, an Entra work account with `xms_edov`, one without it, and the invitation path; findings (anything the fakes didn't model) in the PR and, if needed, in the backlog.
- [ ] Runbook: where each registration lives, secret expiry dates, how to rotate.

**Concept to learn:** OAuth client registration, consent screens, publisher verification; redirect URI matching.

### E5-10 · Observability
**Size:** M  ·  **Branch:** `e5-10-observability`  ·  **Depends on:** E5-06

**Goal:** When staging or production breaks, the owner gets an email and can find out why from logs that hold no secrets and only short-lived personal data.

**Acceptance criteria**
- [ ] Log buckets `app` (30 days) and `requests` (14 days) in the region with sinks and `_Default` exclusions (§8.2); the location of `_Default` checked and recorded.
- [ ] The `stuck` job and its log-based metric; log metrics for `ratelimit_unavailable`, `unsafe_database_role`, `email_failed`, `auth.rate_limited`.
- [ ] Uptime checks and the alert policies of §8.3 in `modules/monitoring`; each alert fired once on staging (e.g. by stopping the worker pool) and seen in the owner's inbox.
- [ ] Error Reporting shows a deliberately raised test exception, grouped, with its trace.
- [ ] Flower decision implemented (not deployed; `ops` commands documented, §8.7).

**Concept to learn:** logs vs metrics vs traces; log-based metrics; alerting on symptoms, not causes.

### E5-11 · Staging demo data and sleep/wake
**Size:** S  ·  **Branch:** `e5-11-staging-demo`  ·  **Depends on:** E5-07, R2 merged

**Goal:** Staging holds the pitch-ready demo agencies, and costs little when nobody uses it.

**Acceptance criteria**
- [ ] `seed_demo` runs as an `ops` execution on staging (adapted to R2's design, §7.9); the demo accounts sign in; `--reset` gives a clean demo.
- [ ] `staging-sleep.sh` / `staging-wake.sh` and the nightly sleep schedule (§8.8); waking takes under 10 minutes, measured.
- [ ] README section "Staging" (URL, demo accounts' location, wake-up).

**Concept to learn:** environment lifecycle and cost; idempotent seed data.

### E5-12 · Production environment and promotion
**Size:** L  ·  **Branch:** `e5-12-production`  ·  **Depends on:** E5-07, E5-08, E5-09, E5-10; owner decisions §15 (5), (7), (8)

**Goal:** Production exists, configured like staging plus the production differences, and receives the staging-tested images only with the owner's approval.

**Acceptance criteria**
- [ ] `envs/production` applied with production's sizes (§4.4, §5.1): min instances 1, PITR 7 days, 14 backups, deletion protection, the production email stream and OIDC registrations, Cloud Armor, alerts to the owner.
- [ ] GitHub environment `production` with the owner as required reviewer; `deploy.yml` promotes a SHA live on staging (same digests); the smoke test passes.
- [ ] The first agency and its owner created with `identity.cli create-agency` through `ops`; the owner signs in.
- [ ] `check_rls` OK; the API logs `database_role_checked role=hireflow_app`; `pip-audit` and `npm audit` re-run clean.
- [ ] Runbook `docs/runbooks/release.md`: promote, roll back, rotate a secret, add an agency.

**Concept to learn:** environment promotion; approvals as a deployment gate; production-only configuration.

### E5-13 · Launch check
**Size:** M  ·  **Branch:** `e5-13-launch-check`  ·  **Depends on:** E5-12, E5-04

**Goal:** Prove recovery works before a customer depends on it, review security and cost against this spec, and close E5.

**Acceptance criteria**
- [ ] **Restore drill on staging:** PITR clone to a timestamp, switch, verify (`verify_people_applications`, `check_rls`, sign in), switch back; the time taken is recorded against the RTO.
- [ ] **Rollback drill:** a deliberately broken `api` release on staging rolled back with the make target; time recorded.
- [ ] Security review: IAM bindings against §9.1 (no project-wide roles left except the owner's), no user-managed keys, ingress settings, Cloud Armor preview findings decided rule by rule, HSTS, TLS to Cloud SQL `verify-ca` if feasible; the E2 carry-over table (§9.3) all done.
- [ ] Cost review: the first full month's bill vs §10, differences explained, budget thresholds adjusted.
- [ ] Spec §13 checked, roadmap updated, ADRs 0011 and 0012 accepted (with implementation notes), backlog cleaned of E5 items.

**Concept to learn:** RPO/RTO in practice; game days; least-privilege review.

## 13. Definition of done for the epic

- [ ] Staging and production run from Terraform in this repository; `terraform plan` shows no drift on either.
- [ ] A merge to `master` deploys staging with no manual step; production receives the same digests after the owner's approval; one command rolls back a service.
- [ ] Each environment is one HTTPS origin with `/api` routed to the API; the session cookie is `__Host-hf_session`; Cloud Run services are not reachable directly.
- [ ] The app and workers connect as `hireflow_app` on Cloud SQL; `check_rls` is OK in both environments; no default or template credential exists anywhere (§9.3).
- [ ] No service-account key exists; CI uses Workload Identity Federation.
- [ ] Backups and PITR are on, and a restore was rehearsed within the RTO.
- [ ] Alerts reach the owner, and each one was fired once on staging.
- [ ] Invitations and password resets arrive with SPF, DKIM and DMARC passing; Google and Microsoft sign-in work with real accounts.
- [ ] The first month's cost is within 20 % of §10, or the difference is explained.
- [ ] Runbooks: cloud database, release (promote, roll back, rotate), restore; ADRs 0011 and 0012 accepted.

## 14. Risks

| Risk | Mitigation |
|---|---|
| SSE through the load balancer drops connections under load (one unanswered report [S8]) | The 50-stream test in E5-06; the client reconnects anyway; fallback to polling exists on Home |
| The worker loses or delays tasks on deploys and platform restarts (visibility timeout, ETA retries redelivered) | Explicit `visibility_timeout` checked against countdowns (E5-02); `stuck` alert; `reset_stuck` via `ops` |
| Uploads over 32 MiB fail at Cloud Run | Size-based batching (E5-03) and a 413 from the API (E5-02); signed-URL uploads in the backlog |
| `roles.sql` and the bootstrap behave differently on Cloud SQL than on our Postgres (no superuser) | Cloud SQL variant (§5.2); E5-05 records the catalogue; the start-up check refuses anything unsafe |
| Spoofed client IPs bypass the rate limiter | §6.5 middleware with forged-header tests; Cloud Armor keys on the IP the load balancer saw |
| Costs higher than estimated (unverified rates, egress, logs) | Pricing calculator before approval; budgets with forecast alerts; max instances; staging sleep; first-month review (E5-13) |
| Personal data in logs and backups beyond what customers expect | §8.2 retention, §9.4 numbers in the privacy notice; E7 for the full policy |
| Gemini free-tier key used with candidate data | Paid-tier keys per environment (§9.4), owner action in E5-12 |
| Microsoft tenants refuse consent to an unverified publisher | Publisher verification (§15 decision 8); admin-consent instructions for agencies meanwhile |
| A single person holds every credential and the only on-call | Runbooks for every routine action; recovery codes for the Google account; documented break-glass; the owner's account has 2-step verification |
| Terraform and `gcloud` deploys fight over the same services | `ignore_changes` on the image (§7.3); deploys change images only |
| Redis Basic has no SLA; maintenance restarts it | Fail-open limiter with alert; tasks re-queued by `reset_stuck`; Standard tier if it ever matters |
| The epic grows into a platform (Kubernetes, multi-region, autoscalers) | Non-goals (§2); new ideas to the backlog |
| R1 finds something that changes this design (e.g. the one-origin build) | §11 list read before E5-02/03/06 start; the spec is updated in those tickets' PRs |

## 15. Decisions for the owner

Only the owner can answer these. Each has a recommendation; E5-01 needs 1, 2, 3 and 6.

1. **Google account, organization and billing.** Which Google account owns the projects and pays?
   *Recommendation:* a dedicated admin account on the product's domain with 2-step verification, and a **Cloud Identity Free organization** on that domain (free; it enables organization policies such as "no service-account keys" and "resources only in our region"). Billing on the owner's own billing account, with the budget of (6). Project ids `hireflow-shared-<suffix>`, `hireflow-staging-<suffix>`, `hireflow-prod-<suffix>`.
2. **Region.** *Recommendation:* `europe-west1` (Belgium); `asia-south1` (Mumbai) only if the first customers are Indian agencies who want data in India (§3.3). Hard to change later.
3. **Domain name.** *Recommendation:* a short product domain bought at a registrar that sells at cost (e.g. Cloudflare Registrar or Porkbun), DNS delegated to Cloud DNS; `app.` for production, `staging.` for staging, `mail.` for sending.
4. **Email provider account.** *Recommendation:* Postmark (~$15/month) for production with a separate staging server; Resend's free tier if spending nothing until the first paying customer matters more (§8.5).
5. **Production database availability.** *Recommendation:* zonal now (~$54/month), regional HA (~$106) when a customer contract includes an availability commitment.
6. **Budget cap.** *Recommendation:* alert budget of **$350/month** for the billing account (staging $130, production $250), with the thresholds of §8.8. Say if the ceiling should be lower; §10's levers show what each saving costs.
7. **AI keys.** *Recommendation:* one **paid-tier** Gemini API key per environment, in a billing-enabled project, with a monthly spend cap set in the provider console; never the free tier with candidate data (§9.4).
8. **Microsoft publisher verification.** *Recommendation:* enroll in the Microsoft AI Cloud Partner Program and verify the publisher before the first agency that uses Microsoft 365 (§8.6).
9. **Staging schedule.** *Recommendation:* staging sleeps 20:00–08:00 and at weekends (~$40/month saved); the owner wakes it for evening demos with one command.

## 16. Sources (pricing and limits)

Read on 2026-11-30 unless stated. Google's own pricing pages for Cloud Run, Cloud SQL, Memorystore and Load Balancing did not render for automated reading; where a third-party page cites them, its read date is given. Anything not listed here is marked "unverified" or "from memory" in the text.

- **[S1]** Cloud Run locations and price tiers: https://docs.cloud.google.com/run/docs/locations (europe-west1 and asia-south1 Tier 1; europe-west2 and europe-west3 Tier 2).
- **[S2]** Cloud Run quotas and limits: https://docs.cloud.google.com/run/quotas (32 MiB per HTTP/1 request, no limit for HTTP/2; 60-minute request timeout; 1,000 concurrent requests per instance); request timeout: https://docs.cloud.google.com/run/docs/configuring/request-timeout (default 5 min, max 60 min, 504 and reconnect advice).
- **[S3]** Worker pools GA (release notes dated 2026-04-14 per https://dev.classmethod.jp/articles/cloud-run-worker-pools-ga/ ; Google Cloud blog of 2026-04-09 already calls them GA).
- **[S4]** Deploying worker pools: https://docs.cloud.google.com/run/docs/deploy-worker-pools (no autoscaling, fixed instance count; VPC egress supported).
- **[S5]** Cloud Run prices as read from Google's pricing page on 2026-10-11 by https://exodus.elim.io/blog/request-based-or-instance-based-billing : request-based $0.000024/vCPU-s, $0.0000025/GiB-s, $0.40 per million requests, idle minimum instances $0.0000025/vCPU-s and /GiB-s; instance-based and jobs $0.000018/vCPU-s, $0.000002/GiB-s; worker pools $0.000011244/vCPU-s, $0.000001235/GiB-s; CUDs. Instance-based rates cross-checked with https://www.usage.ai/blogs/gcp/cloud-run-pricing/ .
- **[S6]** Cloud SQL prices for europe-west1 as read on 2026-10-11/19 by https://exodus.elim.io/blog/cloud-sql-smallest-instances-and-what-they-cost : `db-f1-micro` $7.67, `db-g1-small` $25.55, `db-custom-1-3840` $49.31 ($102 with HA incl. 10 GB), $0.0413/vCPU-h, $0.007/GiB-h, SSD $0.17/GiB-month, backups $0.08/GiB-month, CUD 25 %/52 %, 25 and 50 max connections on the shared-core tiers, no SLA for shared core. The shared-core hourly rates match Google's pricing table as quoted in search results.
- **[S7]** Serverless NEG backends don't take a custom backend timeout; Cloud Run's request timeout applies: https://docs.cloud.google.com/run/docs/triggering/websockets and the 504 discussion https://discuss.google.dev/t/error-504-upstream-request-timeout-in-serverless-backend-of-load-balancer/150356 .
- **[S8]** Unanswered report of SSE drops through a global load balancer with a serverless NEG (2026-05-11): https://discuss.google.dev/t/cloud-run-serverless-neg-behind-global-https-lb-sse-streaming-connections-throttled-vs-direct-cloud-run-url/361659 .
- **[S9]** Cloud SQL extensions: https://docs.cloud.google.com/sql/docs/postgres/extensions (pgvector 0.8.5; only `cloudsqlsuperuser` members create extensions).
- **[S10]** Cloud SQL users and roles: https://docs.cloud.google.com/sql/docs/postgres/users (`postgres` has `CREATEROLE`, `CREATEDB`, `LOGIN`, not `SUPERUSER`/`REPLICATION`; users created through Cloud SQL join `cloudsqlsuperuser`; `BYPASSRLS` not mentioned).
- **[S11]** PostgreSQL 16 `ALTER ROLE`: https://www.postgresql.org/docs/16/sql-alterrole.html (only superusers change `SUPERUSER`; `REPLICATION` and `BYPASSRLS` only by holders).
- **[S12]** Memorystore for Redis Basic M1 at $0.049/GB-hour (us-central1), from third-party comparisons (https://upstash.com/blog/redis-pricing-comparison-every-major-provider-in-2026-with-numbers and a November 2025 guide); europe-west1 rate not found.
- **[S13]** Memorystore for Valkey pricing page as quoted in search results: https://cloud.google.com/memorystore/valkey/pricing (`shared-core-nano` $0.0318/node-hour, `custom-pico` $0.0308/node-hour; region not confirmed).
- **[S14]** Valkey IAM authentication: https://docs.cloud.google.com/memorystore/docs/valkey/about-iam-auth (tokens, one-hour default lifetime).
- **[S15]** Valkey node types: https://docs.cloud.google.com/memorystore/docs/valkey/instance-node-specification (`shared-core-nano` has no SLA, for development or testing).
- **[S16]** Load balancing and Cloud Armor: https://cloud.google.com/load-balancing/pricing (one forwarding rule $0.025/h, each additional $0.01/h, as quoted in search results) and https://cloud.google.com/vpc/network-pricing (Cloud Armor Standard $5/policy, $1/rule per month); $0.75 per million requests and $0.008/GiB data processing from https://wafpricing.com/cloud-armor-pricing and https://www.usage.ai/blogs/gcp/load-balancer-pricing/ .
- **[S17]** Email provider prices from 2026 comparisons, e.g. https://www.buildmvpfast.com/api-costs/email (July 2026) and https://www.suprsend.com/post/best-transactional-email-services ; not verified on each vendor's pricing page.
