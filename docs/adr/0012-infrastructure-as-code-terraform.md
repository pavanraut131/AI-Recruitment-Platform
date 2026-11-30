# 0012 · Infrastructure as code with Terraform; keyless CI with Workload Identity Federation
**Status:** proposed (E5-00, for the owner's review)  ·  **Date:** 2026-11-30

## Context
E5 creates two environments on Google Cloud, staging and production, each with a network, Cloud SQL, Memorystore, a bucket, secrets, Cloud Run services, a worker pool, jobs, a load balancer, Cloud Armor, DNS records, monitoring and budgets ([spec §7](../specs/EPIC-05-infrastructure.md#7-delivery)). Roughly a hundred resources, twice.

The forces:

- **Reproducibility.** Production must be a copy of staging plus known differences, and an environment must be rebuildable after a mistake or for a restore drill. Console clicks can't be reviewed, diffed or repeated.
- **Review.** Every change to infrastructure should go through a PR like code does, with a preview of what will change.
- **One person** maintains it, and is learning: the tool should be widely used, well documented, and readable without a framework on top.
- **No long-lived credentials.** CI must deploy without a service-account key stored in GitHub.
- **Deploys happen often** (every merge to `master`), infrastructure changes rarely.

## Decision
- **Terraform** (HashiCorp's CLI with the `google` and `google-beta` providers, exact versions pinned, lock file committed) describes every Google Cloud resource.
- **Layout:** `infra/bootstrap` (run once: the shared project's state bucket, Artifact Registry, Workload Identity pool, CI service accounts), `infra/modules/*` (small modules of our own: network, database, redis, storage, secrets, run_service, run_worker_pool, run_job, edge, monitoring, budget), `infra/envs/staging` and `infra/envs/production` (one root module each, calling the same modules with different variables).
- **Three projects:** `hireflow-shared` (registry, state, identity pool), `hireflow-staging`, `hireflow-prod`.
- **Remote state** in one versioned, locked-down GCS bucket in the shared project, one prefix per root module; the GCS backend locks the state during applies.
- **Secret values never go through Terraform.** Terraform creates secret containers and IAM bindings; a script generates the values and stores them with `gcloud`. The one exception is Memorystore's AUTH string, which the provider returns as an attribute.
- **Terraform owns configuration, the pipeline owns images.** Cloud Run resources ignore changes to their image in Terraform; the deploy workflow sets images by digest with `gcloud`.
- **Applies run from the owner's machine** (impersonating a `terraform` service account) at first. CI runs `fmt`, `validate` and `plan` for staging on PRs touching `infra/`. Applying from CI comes later.
- **CI authenticates with Workload Identity Federation:** GitHub's OIDC token is exchanged for short-lived credentials of a service account. The provider only accepts tokens from this repository; the production deploy account only from the GitHub environment `production`, which requires the owner's approval. No service-account key exists anywhere.

## Alternatives considered
- **OpenTofu** (the open-source fork of Terraform, same language). A fine choice and a drop-in switch later. Terraform is chosen for its larger body of examples and Google's own documentation, which use it; the licence change (BSL) doesn't restrict our use.
- **Pulumi** (infrastructure in Python or TypeScript). Attractive for a developer, but a smaller community on GCP, and real code invites abstractions that make the infrastructure harder to read. The declarative HCL plan/apply loop is the more transferable skill.
- **`gcloud` scripts.** Imperative: easy to write once, hard to make idempotent, no plan, no drift detection.
- **Google Cloud Infrastructure Manager / Config Connector.** Infrastructure Manager runs Terraform as a managed service (useful later for CI applies); Config Connector needs a Kubernetes cluster we don't have.
- **Large community modules** (e.g. the Cloud Foundation Fabric or `terraform-google-modules`). Excellent references, but they hide dozens of options behind variables; small modules of our own keep every resource visible to the owner.
- **One project with environment prefixes.** Cheaper to set up, but IAM, quotas and budgets would be shared, and a staging mistake could reach production.
- **Service-account keys in GitHub secrets.** The classic setup and the most common source of leaked cloud credentials. Workload Identity Federation costs nothing and removes them.
- **Terraform also deploying images** (image tag as a variable). One tool for everything, but every deploy becomes an apply with a powerful identity, and a deploy and an infrastructure change can't be separated in time.

## Consequences
- **Easier:** environments are reviewed diffs; production is staging's modules with other variables; a restore or a rebuild is a documented `apply`; drift shows up in `plan`.
- **Harder:** a new tool and language to learn; the state file is sensitive and must be protected; bootstrapping has a chicken-and-egg step (the bootstrap's state starts local and is migrated into the bucket it creates); provider upgrades need care.
- **To watch:** drift from console changes (rule: change it in Terraform, or note why not); the Redis AUTH string in state; keeping the `terraform` and `ci-*` service accounts' roles narrow; moving applies into CI once plans are routine.
