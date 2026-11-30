# 0011 · Host on Cloud Run (services, a worker pool and jobs) behind one HTTPS load balancer
**Status:** proposed (E5-00, for the owner's review)  ·  **Date:** 2026-11-30

## Context
E5 puts HireFlow AI on Google Cloud, in a staging and a production environment ([spec §3–§4](../specs/EPIC-05-infrastructure.md#4-compute)). The roadmap already names GCP; the open question is where the code runs. What has to run:

- **`web`:** the Next.js standalone server. Short HTTP requests.
- **`api`:** FastAPI on uvicorn. Mostly short requests, but also **Server-Sent Events** streams that stay open while a campaign page is open, and multipart uploads of up to 50 PDFs.
- **Celery workers:** consumers that pull from Redis all the time and have no HTTP endpoint. OCR is CPU-heavy, AI calls are I/O-bound.
- **Celery beat:** a clock that must run **exactly once** (today one daily task).
- **One-off work:** Alembic migrations before each deploy, and operator commands (`check_rls`, `reset_stuck`, `create-agency`, `seed_demo`).

The forces:

- **One person operates it**, part-time, while also building the product. Every server, cluster or OS to patch is time not spent on E3–E11.
- **Same origin.** E2's `SameSite=Lax`, `__Host-` session cookie needs the frontend and the API on one origin, with `/api` routed to the backend ([ADR 0010](0010-server-side-sessions.md)).
- **Cost** has to be low for a first customer (one agency, ten users, about 2,000 resumes a month) and for a staging environment that is idle most of the time.
- **Security defaults:** a separate identity per workload, no long-lived keys, nothing reachable that need not be.
- **Learning value** for the owner: the platform should be what small and mid-size teams actually use.

## Decision
- **Cloud Run** for every workload, in one region per environment:
  - **services** `web` and `api` (request-based billing; min instances 0 in staging, 1 in production; `api` with a 60-minute request timeout for SSE);
  - one **worker pool** `worker` (Cloud Run's resource for pull-based, always-on workloads; GA since April 2026) running Celery on all three queues, one instance to start;
  - **jobs** for `migrate`, `db-bootstrap`, the periodic `purge` and `stuck` checks, and `ops` (operator commands).
- **Celery beat is replaced by Cloud Scheduler**, which runs a job that enqueues `identity.purge_expired` (`celery call`). Nothing has to be a singleton.
- **One global external Application Load Balancer per environment** with a Google-managed certificate: `/api/*` to `api`, everything else to `web`, Cloud Armor rate limits, HSTS. The services accept traffic only from the load balancer (`internal-and-cloud-load-balancing`).
- **Direct VPC egress** from `api`, the worker and the jobs to reach Cloud SQL and Memorystore on private IPs.
- One **backend image** for the API, the worker and every job (the command differs), one **web image**; the same digests run in staging and production.

## Alternatives considered
- **Cloud Run services for the workers too.** A service must listen on a port and, to consume continuously, needs instance-based billing with a minimum instance. It works, but it is a workaround, and the service rate is higher than the worker-pool rate (about $50 vs $31 a month for 1 vCPU and 512 MiB, list prices read in 2026-10).
- **GKE Autopilot.** Runs everything well, including a `replicas: 1` beat. Rejected for now: Kubernetes manifests, upgrades and ingress are a large new surface for three workloads, and nothing we run needs node-level control. Revisit if many always-on services appear.
- **A Compute Engine VM per environment running Docker Compose.** The cheapest option (one e2-medium or e2-standard-2) and the closest to today's setup. Rejected as the default because the owner would patch the OS, manage disks and deploys over SSH, have no rolling deploys and one zone, and run a second deployment model next to anything serverless. **Kept as plan B for the workers only**, if worker pools disappoint (cost or a missing feature); the worker is the same image.
- **Firebase Hosting or Next.js rewrites instead of a load balancer.** Firebase Hosting can route `/api` to Cloud Run but cuts requests to Cloud Run short (60 s, unverified for 2026), which kills SSE; proxying `/api` through Next.js would push every upload and stream through Node. Cloud Run domain mapping cannot route by path. The load balancer costs about $18 a month per environment and also brings Cloud Armor.
- **App Engine.** Older model, no advantage over Cloud Run for containers.

## Consequences
- **Easier:** no servers or clusters; deploys are "new revision, shift traffic", rollbacks are "shift traffic back"; each workload has its own service account; staging services scale to zero; logs, metrics and request traces come built in.
- **Harder:**
  - **Long requests have limits.** SSE streams are cut after 60 minutes and the browser reconnects; uploads must stay under **32 MiB per request** (the frontend batches by size; direct-to-GCS uploads are backlog).
  - **Worker pools don't autoscale**; the instance count is set by hand (or by a later KEDA-style autoscaler). One instance is enough for the first customer.
  - **Shutdowns are abrupt** (about 10 s after `SIGTERM`): a task in flight is redelivered after Redis's visibility timeout, which must be set deliberately against our retry countdowns.
  - **Always-on pieces cost money even when idle:** the worker pool, the load balancer, Redis and Cloud SQL. Staging sleeps at night to limit that.
- **To watch:** SSE behaviour through the load balancer under concurrency (tested in E5-06); the database connection budget across instances; cold starts if staging is used for live demos (wake it first).
