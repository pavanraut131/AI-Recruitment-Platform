# HireFlow AI

> AI recruiting for agencies: upload a batch of resumes and get a ranked, explained shortlist; search everyone who ever applied by meaning; and let an agent find the right people already in your database, with quoted evidence and a person approving each one. Built with FastAPI, Celery, PostgreSQL (pgvector), LangGraph, Next.js and Google Gemini.

---

## Product tour

A recruiter at an agency opens a new role for a client, drops in a batch of resumes and has a
ranked, explained shortlist a few minutes later. Every candidate is one **person** with their
history across the agency's campaigns. Each agency's team signs in with its own roles, limited to
the clients they work for. Light and dark themes, keyboard-first, built for long sessions.

1. **Home.** A calm "today" page: one sentence on how many candidates wait for a first look,
   the strong matches nobody has reviewed yet (best first, each one click from its review), the
   open campaigns with their counts, and a quiet line about uploads still processing.

   | Light | Dark |
   |---|---|
   | ![Home, light theme](docs/screenshots/home-light.png) | ![Home, dark theme](docs/screenshots/home-dark.png) |

2. **New campaign with "Extract with AI".** Paste the job description; the AI fills in the role,
   the required skills (editable chips) and a clean description.

   ![New campaign after Extract with AI](docs/screenshots/new-campaign-light.png)

3. **Uploads with live progress.** Drop up to 50 PDFs. Each file moves through Uploading →
   Reading → Scoring → Done live (Server-Sent Events, no polling); failures say which step
   failed and can be retried.

   ![Uploads tab with three processed resumes](docs/screenshots/uploads-light.png)

4. **Ranked candidates and the review panel.** Candidates ranked by score (a number, a
   five-segment meter and a plain word: strong, possible, unlikely), with must-haves counted, and
   filters, sorting and bulk actions that live in the URL. The side panel leads with the decision
   ("Move to phone screen" or "Not a fit"), then the recommendation, the must-haves, how the score
   adds up, recent experience and notes, without leaving the table (J/K to move, S for the stage).

   | Light | Dark |
   |---|---|
   | ![Candidates table with the review panel, light theme](docs/screenshots/candidates-panel-light.png) | ![Candidates table with the review panel, dark theme](docs/screenshots/candidates-panel-dark.png) |

5. **Person profile.** One page per person: contact and links, the AI evaluation for each
   application, the extracted profile, every campaign they applied to with its stage, and notes.

   ![Person profile](docs/screenshots/person-profile-light.png)

6. **Insights.** Per campaign: category distribution, score histogram, top skills against the
   required ones and the processing funnel, each chart with a one-line summary and a data table.

   ![Campaign Insights tab](docs/screenshots/insights-light.png)

7. **Talent.** Everyone who ever applied, as one searchable list of people, ready for the next
   role. With talent search on, the box searches by meaning: "payments backend, Go" finds the
   people who did that work, best first, with the sections that matched highlighted. An email
   address or a phone number still searches contacts, and "Search by: Name or email" searches
   names.

   ![Talent list](docs/screenshots/talent-light.png)

8. **Find candidates in your talent pool.** With the rediscovery agent on, a campaign's Talent
   pool tab searches everyone who applied before for people who fit the new brief. You watch it
   read the brief (and ignore anything about age or other protected grounds), search and check
   each likely person, then read up to 10 suggestions: every must-have with its verdict, missing
   ones as plain as met ones, and the lines from their profile behind each. You approve or skip
   each person; approved people land in the campaign's Sourced stage, scored like an upload. A
   drafted first message is copied per person with their name filled in. Nothing is sent or
   decided for you.

   | Suggestions, light theme | Suggestions, dark theme |
   |---|---|
   | ![Talent pool tab with suggestions, light theme](docs/screenshots/talent-pool-light.png) | ![Talent pool tab with suggestions, dark theme](docs/screenshots/talent-pool-dark.png) |

9. **CSV export.** "Export CSV" downloads the shortlist in the table's order, with scores,
   categories, stages and notes, for the client or the ATS.

10. **Clients, the team and roles.** Every campaign is run for one of the agency's clients. The
    sidebar's header switches between your agencies and filters Home and Campaigns to one client.
    Settings → Team invites people by email as an owner, admin, recruiter or viewer, limited to
    some clients if you like, and changes or ends their access; Settings → Clients adds, renames
    and archives clients. Each role sees only what it can do: a viewer reads campaigns and
    candidates, with no upload, review or export.

    | Settings → Team | The agency and client switcher |
    |---|---|
    | ![Settings, Team: members and pending invitations](docs/screenshots/settings-team-light.png) | ![The sidebar's agency and client switcher, open](docs/screenshots/agency-switcher-light.png) |

The screenshots come from the end-to-end test run (fake AI, generated resumes); see
[End-to-end tests](#end-to-end-tests) to refresh them. The look and the voice are written down in
the [design guide](docs/design/README.md).

---

## Architecture

One FastAPI backend and four Celery workers (plus beat), organised as a **modular monolith**
([ADR 0001](docs/adr/0001-modular-monolith.md)): one deployable, one Postgres database, and the
code split into domain modules with boundaries enforced by import-linter in CI.

```
Next.js (frontend) ──HTTP / SSE──▶ FastAPI ──Celery (Redis)──┬─▶ extract worker  (PDF → text)
                                     │                        ├─▶ AI worker       (extract, score, index) ──▶ Gemini
                                     │                        ├─▶ agent worker    (rediscovery runs, LangGraph) ──▶ Gemini
                                     │                        └─▶ default worker  (email, backfills, daily checks)
                                     │
                                     └──── PostgreSQL 16 + pgvector (data, vectors, agent checkpoints)
                                           · MinIO (PDFs) · Redis (queues, SSE pub/sub)
```

| Worker | Queue | What runs there |
|---|---|---|
| `worker_extract` | `extract_queue` | Text out of each uploaded PDF (OCR through `ai` for scans) |
| `worker_ai` | `ai_queue` | Profile extraction, scoring, and indexing People for talent search |
| `worker_agent` | `agent_queue` | Rediscovery agent runs and their daily expiry |
| `worker_default` | `default` | Invitation and reset emails, the search backfill, daily checks and purges |
| `celery_beat` | — | Schedules the daily jobs |

### Modules and allowed dependencies

```mermaid
flowchart TD
    main["app.main<br/>(mounts the routers)"]
    api["app.api<br/>composition layer (ADR 0005)"]
    subgraph modules["app.modules"]
        agents["agents<br/>rediscovery agent (LangGraph), runs, suggestions, approvals"]
        ingestion["ingestion<br/>upload, resumes, Celery tasks, SSE, search indexing"]
        hiring["hiring<br/>clients, campaigns, applications, JD parsing"]
        talent["talent<br/>people, identifiers, matching, chunks, hybrid search"]
        identity["identity<br/>agencies, users, roles, sessions, feature flags"]
        ai["ai<br/>the only LLM access (Gemini / fake)"]
    end
    platform["app.platform<br/>settings, DB session, RLS, storage, logging, Celery app"]
    devtools["app.devtools<br/>seeds, demo data, golden sets, evals, benchmarks"]

    main --> api
    main --> agents
    main --> ingestion
    main --> hiring
    main --> identity
    api -->|service + schemas only| modules
    agents --> ingestion
    ingestion --> hiring
    hiring --> talent
    agents & ingestion & hiring --> ai
    agents & ingestion & hiring --> identity
    modules --> platform
    api --> platform
    devtools -.->|"may import anything;<br/>nothing imports devtools"| api
    devtools -.-> modules
```

An arrow means "may import" (`app.main` mounts the routers through `app/v2.py`). The 11
import-linter contracts in [`backend/pyproject.toml`](backend/pyproject.toml) enforce it:

- Layers `agents → ingestion → hiring → talent` (a higher layer may import a lower one, never
  the reverse); `talent`, `ai` and `identity` import no other module.
- A module may import another module only through its **public interface**, `service.py` and
  `schemas.py`, never its `models`, `repository`, `router` or `tasks`. `app.api` follows the same
  rule.
- `platform` imports no module, nothing below `app.api` imports it, nothing imports `devtools`,
  and only `ai` may import an LLM SDK (`google.*`).
- Only `agents` imports LangGraph, and nothing imports LangChain or LangSmith
  ([ADR 0014](docs/adr/0014-langgraph-agent-runtime-with-postgres-checkpointer.md)): agent nodes
  call the `ai` service like everything else.
- Each module owns its tables, and no foreign key crosses a module boundary
  ([ADR 0003](docs/adr/0003-no-cross-module-foreign-keys.md), checked on the live schema by
  `backend/tests/test_no_cross_module_foreign_keys.py`). Cross-module references are plain UUIDs,
  kept consistent by the services and checked by `verify_people_applications`.

### Request flow

```
HTTP ─▶ router (module's router_v2.py, or app/api/v2/ when an endpoint needs several modules)
     ─▶ service.py (business rules; the module's public interface)
     ─▶ repository.py (SQLAlchemy 2.0 queries on the module's own tables)
```

Routers stay thin. An endpoint that spans modules (campaigns with their counts, applications,
people, Home, campaign and application deletes, clients, the team) lives in `app/api/v2` and
calls each module's service in one request transaction
([ADR 0005](docs/adr/0005-composition-layer.md)). Every endpoint's contract is pinned by the
snapshot tests in [`backend/tests/contract_v2`](backend/tests/contract_v2/README.md).

### Upload flow

```
POST /campaigns/{id}/uploads           ingestion: validate, hash, store the PDF in MinIO, insert resumes rows
  └─▶ extract_queue: extract_resume    PDF → text (pdfplumber, PyMuPDF, else OCR through ai) → resumes.raw_text
        └─▶ ai_queue: process_candidate_ai
              1. ai.extract_profile    → resumes.extracted (snapshot; skipped on a retry)
              2. ai.score              against the campaign's role and skills
              3. talent.resolve_person ┐ one transaction: find or create the Person
              4. hiring.upsert_application ┘ (advisory locks) and write the Application
  each step ─▶ Redis channel agency:{agency}:campaign:{id}:events ─▶ GET /campaigns/{id}/events (SSE)
```

Every step is safe to re-run, `resumes.processing_step` records where a failure stopped, and a
Gemini quota error shows as `quota_exceeded` at once (spec §5). Each campaign has its own event
channel, so a stream only ever receives its own campaign's events.

### Talent search flow

For an agency with the `semantic_search` feature on (spec
[EPIC-06-08](docs/specs/EPIC-06-08-agentic-talent.md), [ADR 0013](docs/adr/0013-hybrid-search-in-postgres-with-pgvector.md)):

```
after process_candidate_ai commits
  └─▶ ai_queue: ingestion.index_person   talent.build_chunks: summary, each job, skills, education
        ├─ unchanged chunks (same content_hash) are kept: a re-run makes no embedding call
        ├─ new or changed chunks ─▶ ai.embed (gemini-embedding-2, 768 dims) ─▶ profile_chunks (halfvec + tsvector)
        └─ embedding tokens and requests ─▶ ai_usage_daily (per agency, day and model)

GET /talent/search?q=…
  └─▶ talent.search: vector search (HNSW, cosine) + full-text search (GIN), fused by Reciprocal Rank Fusion
        └─▶ People, best first, with the sections that matched
```

Turning the feature on queues a backfill of the agency's existing People; `reindex` does the
same by hand, at `INDEX_BACKFILL_PEOPLE_PER_MINUTE`, and a daily check logs anyone left out.
Search quality is measured on a fictional golden set ([docs/evals](docs/evals/README.md)) and
checked in CI.

### Rediscovery agent flow

For an agency with `talent_rediscovery` on, a campaign's Talent pool tab starts a run. It is a
LangGraph graph whose state is checkpointed (encrypted) in Postgres, so a run survives a worker
restart and resumes from its last step:

```
understand    ai: the brief (must-haves, nice-to-haves; protected attributes moved to "Ignored")
plan_search   ai: several search queries
retrieve      talent search for each query, results fused
evaluate      enough coverage of the brief?  no ─▶ plan_search again (up to 3 rounds)
check_each    ai: a verdict per requirement per candidate, with quotes from their chunks
              code: every quote must be in that candidate's stored text, or it is dropped
select        rank by verified must-haves, then nice-to-haves; up to 10 suggestions
draft         ai: a first message per person
  └─▶ a recruiter approves or skips each suggestion; approved people join the campaign as Sourced
```

Each run has a budget, an agency runs at most 2 at a time and 20 a day, and suggestions nobody
decides on expire after 14 days. Nothing is sent or decided without a person.

### Data model

| Module | Table | What it holds |
|---|---|---|
| talent | `people` | One row per human, across campaigns; profile from their newest resume |
| talent | `person_identifiers` | Normalised emails and phones, unique per `(kind, value)`; the matching key ([ADR 0004](docs/adr/0004-identity-matching-policy.md)) |
| talent | `identity_conflicts` | Email and phone pointing at different people: recorded, never auto-merged |
| talent | `person_resumes` | Which Person each resume resolved to (makes resolution idempotent) |
| hiring | `campaigns` | A job: role, required skills, status |
| hiring | `applications` | A Person applying to one campaign (`UNIQUE(campaign_id, person_id)`): scoring, category, pipeline stage, notes |
| talent | `profile_chunks` | A Person's profile in sections, each with its embedding (`halfvec`, HNSW index) and full-text vector (GIN index), for talent search |
| hiring | `clients` | The companies an agency recruits for; every campaign belongs to one |
| ingestion | `resumes` | An uploaded PDF: status, processing step, text, extraction snapshot, its Person |
| ingestion | `ai_usage_daily` | AI tokens and requests per agency, day and model |
| identity | `agencies` | A tenant, with its feature flags (`semantic_search`, `talent_rediscovery`) and a demo marker |
| identity | `users`, `memberships`, `membership_clients` | People who sign in, their role in each agency, and the clients a limited role may see |
| identity | `user_sessions`, `invitations`, `password_reset_tokens`, `oidc_accounts`, `audit_events` | Server-side sessions, invitations, reset links, Google/Microsoft sign-in, and the audit trail |
| agents | `agent_runs`, `agent_steps` | One rediscovery run per campaign search: its state, budget, cost, and a row per graph step |
| agents | `agent_suggestions`, `agent_decisions` | The suggested people with their verified evidence, and each approve or skip |
| agents | `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | LangGraph's encrypted run state (no SQLAlchemy model; the library writes them) |

Every agency-owned table is under Postgres row-level security
([ADR 0009](docs/adr/0009-tenant-isolation-row-level-security.md)): one agency can never read
another's rows, whatever the application code does.

The legacy `candidates` table was split into People and Applications
([ADR 0002](docs/adr/0002-person-application-split.md)) by an expand → backfill → switch →
contract migration, and dropped in E0-20; `legacy_candidate_map`, which let old candidate ids
resolve on `/api/v1`, went with v1 in E2-12.

### Further reading

- Design specs: [E0 · Platform core](docs/specs/EPIC-00-platform-core.md) ·
  [E1 · Frontend](docs/specs/EPIC-01-frontend.md) ·
  [E2 · Identity & tenancy](docs/specs/EPIC-02-identity-tenancy.md) ·
  [E5 · Infrastructure & delivery: free hosting first](docs/specs/EPIC-05-infrastructure.md) (proposed) ·
  [E6 + E8 · Talent search and the rediscovery agent](docs/specs/EPIC-06-08-agentic-talent.md) ·
  [Home v2](docs/specs/HOME-v2.md) ·
  [v1.0 plan: features and who can use them](docs/specs/V1-features-and-access.md); roadmap:
  [docs/roadmap.md](docs/roadmap.md); working process: [docs/process.md](docs/process.md)
- ADRs: [0001 modular monolith](docs/adr/0001-modular-monolith.md) ·
  [0002 Person/Application split](docs/adr/0002-person-application-split.md) ·
  [0003 no cross-module foreign keys](docs/adr/0003-no-cross-module-foreign-keys.md) ·
  [0004 identity matching](docs/adr/0004-identity-matching-policy.md) ·
  [0005 composition layer](docs/adr/0005-composition-layer.md) ·
  [0006 contract-first API client](docs/adr/0006-contract-first-api-client.md) ·
  [0007 frontend state model](docs/adr/0007-frontend-state-model.md) ·
  [0008 `/api/v2` sub-application](docs/adr/0008-api-v2-sub-application.md) ·
  [0009 row-level security](docs/adr/0009-tenant-isolation-row-level-security.md) ·
  [0010 server-side sessions](docs/adr/0010-server-side-sessions.md) ·
  [0011 one VM with Docker Compose](docs/adr/0011-hosting-on-one-vm-with-compose.md) (proposed) ·
  [0012 infrastructure as code by stage](docs/adr/0012-infrastructure-as-code-by-stage.md) (proposed) ·
  [0013 hybrid search in Postgres with pgvector](docs/adr/0013-hybrid-search-in-postgres-with-pgvector.md) ·
  [0014 LangGraph agent runtime, Postgres checkpointer](docs/adr/0014-langgraph-agent-runtime-with-postgres-checkpointer.md)
- Evaluations: [search and agent results](docs/evals/README.md)
- Runbooks: [backfill, read switch and contract](docs/runbooks/person-application-backfill.md) ·
  [tenancy backfill](docs/runbooks/tenancy-backfill.md) · [row-level security](docs/runbooks/tenancy-rls.md);
  release: [walkthrough](docs/release/walkthrough.md)
- Sprints: [1](docs/sprints/sprint-01.md) · [2](docs/sprints/sprint-02.md) ·
  [3](docs/sprints/sprint-03.md) · [4](docs/sprints/sprint-04.md) · [5](docs/sprints/sprint-05.md) ·
  [6](docs/sprints/sprint-06.md) · [7](docs/sprints/sprint-07.md) · [8](docs/sprints/sprint-08.md) ·
  [9](docs/sprints/sprint-09.md) · [10](docs/sprints/sprint-10.md); open follow-ups:
  [docs/backlog.md](docs/backlog.md)

## Features

**Screening**
- **Bulk upload**: drag and drop up to 50 PDF resumes at once, with live progress per file (Server-Sent Events)
- **Hybrid PDF parsing**: pdfplumber → PyMuPDF → Gemini reading the page images (scanned PDFs)
- **AI extraction**: name, contacts, skills, experience, education and a short summary, via Gemini 3.5 Flash-Lite (`GEMINI_MODEL`)
- **Job descriptions**: "Extract with AI" turns a pasted job description into the role and its required skills
- **AI scoring**: every candidate scored 0–100 against the campaign, with strengths, gaps and a recommendation, and categorised strong / possible / unlikely
- **Candidate review**: ranked table with filters, sorting and bulk actions in the URL, a keyboard-first review panel, pipeline stages and notes
- **One person, many campaigns**: resumes resolve to one Person by email and phone; conflicts are recorded, never merged automatically
- **Insights and export**: score histogram, categories, top skills against the required ones, the processing funnel; CSV export of the shortlist
- **Home**: what needs a first look, the strong matches nobody has reviewed, and the open campaigns

**Talent search and the rediscovery agent** (per-agency features)
- **Search by meaning**: the Talent page finds people by what they did ("payments backend, Go"), not only by exact words: pgvector embeddings and full-text search fused with Reciprocal Rank Fusion
- **Incremental indexing**: each profile is split into sections and only changed sections are re-embedded; backfill, `reindex` and a daily check keep the index complete
- **Rediscovery agent**: for a campaign, a LangGraph agent reads the brief, searches the talent pool in up to three rounds, checks each likely person against every requirement, and suggests up to 10 people with a drafted first message
- **Verified evidence**: every "met" verdict quotes the person's profile, and code checks each quote against the stored text; a verdict without a valid quote counts for nothing
- **A person approves each suggestion**: approved people join the campaign as Sourced and are scored like an upload; nothing is sent for you
- **Resilient runs**: encrypted checkpoints in Postgres, resume after a restart, wait out provider limits, a budget per run and per-agency limits

**Fairness and safety**
- **Neutral writing**: summaries and reports never use gendered pronouns or guess age, ethnicity or other personal characteristics
- **Protected attributes ignored**: requirements about age, gender, nationality and similar grounds are left out of the agent's brief and shown as "Ignored", backed by a keyword check in code
- **Prompt-injection fencing**: resume and job text go into prompts inside random boundaries
- **Cost control**: AI usage recorded per agency per day; a run's cost is priced from `AI_PRICES_USD_PER_MTOKEN`; a paid-tier guard keeps real agencies off Gemini's free tier

**Platform**
- **Agencies, clients and roles**: sign in with email, Google or Microsoft; a team invited as owner, admin, recruiter or viewer, optionally limited to some clients
- **Tenant isolation in the database**: Postgres row-level security on every agency-owned table, checked in CI
- **Fake AI provider**: `AI_PROVIDER=fake` runs everything offline and deterministically, for development, tests and CI
- **Reliability**: every step is safe to re-run; transient errors retry, and a quota error retries after the provider's delay
- **Monitoring**: Flower dashboard at `localhost:5555`; structured JSON logs

---

## Quick Start

### 1. Prerequisites
- Docker + Docker Compose
- Google Gemini API key ([get one here](https://aistudio.google.com/app/apikey)), or set
  `AI_PROVIDER=fake` to run without Gemini

### 2. Configure environment
```bash
cp .env.example .env
# Edit .env and set your GEMINI_API_KEY (or AI_PROVIDER=fake to run without one)
```

**Gemini models.** The models are settings (`GEMINI_MODEL`, `GEMINI_JD_MODEL`,
`GEMINI_AGENT_MODEL`, `GEMINI_EMBEDDING_MODEL`, "Environment Variables" below). `gemini-2.5-flash`, the default until
E6-01, was shut down on 2026-12-01 and Google now routes its requests to `gemini-3.5-flash-lite`:
an older `.env` that still sets `GEMINI_MODEL=gemini-2.5-flash` should say
`gemini-3.5-flash-lite`. After changing the key or a model, check both with one embedding and
one generation call (a few hundred tokens; it prints the usage, never the key):
```bash
docker compose exec backend python -m app.modules.ai.check
```
Before changing the agent's prompts or `GEMINI_AGENT_MODEL`, run each of its four prompts once on
fictional golden-set data (seven requests; the report shows every answer, the quotes checked and
the tokens used):
```bash
docker compose exec backend python -m app.devtools.check_agent_prompts
```
To see a whole rediscovery run on the real model, run one on the golden set (load it first:
`make eval-search`). About ten requests with the default five candidates; the report gives the
duration, the calls, the tokens and the cost, every step, and each suggestion with its quotes. The
run and its campaign are deleted afterwards unless `--keep`:
```bash
docker compose exec backend python -m app.devtools.run_rediscovery --max-candidates 5
```

If a default host port (5432, 6379, 9000, 9001, 8000, 3000, 5555, 8025, 1025) is already
used on your machine, change the matching `*_HOST_PORT` variable in `.env`.

### 3. Start the stack and run migrations
```bash
make setup
```

This creates the database roles (`make db-roles`), builds the images, starts every service,
waits until they report healthy, runs `alembic upgrade head`, and then seeds fake data with
`make seed` (skipped if the database already has applications). Without `make`, run the same
steps:

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres bash /docker-entrypoint-initdb.d/10-roles.sh
docker compose up --build -d --wait
docker compose exec backend alembic upgrade head
docker compose exec -T backend python -m app.devtools.seed --people 800 --campaigns 15 --seed 42 --if-empty
```

#### Seed data
`make seed` runs `python -m app.devtools.seed` inside the backend container. With the defaults
(`--people 800 --campaigns 15 --seed 42`) it creates 15 campaigns and about 1,100 processed
resumes generated with Faker, and runs each through the upload pipeline's matching and scoring
services (without the AI: the scoring is generated too), which creates the People and
Applications (about 800 people and 1,100 applications). No files are uploaded, so downloads of
seeded resumes do not work. The same `--seed` always produces the same data.

- It refuses to run when `APP_ENV=production`.
- It refuses if any application already exists. `make seed SEED_FLAGS=--reset` first deletes
  **every** campaign, resume, application and person (and prints how many); nothing else is
  touched.
- Change sizes with `make seed SEED_ARGS="--people 100 --campaigns 4 --seed 7"`.
- The data deliberately contains the identity edge cases of the person split (spec §6.4):
  emails differing only in case, Gmail dot and `+tag` variants, phone format variants, people
  applying to several campaigns or twice to one, an email/phone conflict between two people,
  and resumes without contact details.
- It writes `backend/seed-manifest.json` (gitignored) with the rows it created and the number
  of People, Applications and identity conflicts the matching rules must produce, derived
  without running the matching code (documented in `backend/app/devtools/seed.py`). Check them
  with `docker compose exec backend python -m app.modules.ingestion.verify_people_applications
  --manifest /app/seed-manifest.json`.

> Database roles (EPIC-02, E2-04): the API and the workers connect as `hireflow_app`, which
> row-level security limits to one agency's rows; Alembic and the operator commands connect as
> `hireflow_owner`, which owns the tables. Compose builds the URLs from `POSTGRES_DB` and
> `HIREFLOW_OWNER_PASSWORD` / `HIREFLOW_APP_PASSWORD` (defaults in `docker-compose.yml`). A stack
> created before E2-04 keeps its `.env` but needs `make db-roles` once: see
> [the RLS runbook](docs/runbooks/tenancy-rls.md#8-your-local-dev-stack)
> for the exact upgrade steps.

> Upgrading from an older checkout? The Postgres image moved from 15 to 16
> (`pgvector/pgvector:1.0.0-pg16-bookworm`), so run `docker compose down -v` once to drop the
> old local volume. Local data is thrown away.

> **Upgrading an existing database: the pgvector extension (E6-02).** The talent search index
> (`profile_chunks`) needs the `vector` extension, and only a superuser can create it (the
> migration role `hireflow_owner` cannot). A new volume gets it from the init script
> (`docker/postgres/roles.sql`); a volume created before E6-02 needs it once, before
> `alembic upgrade head` (which otherwise stops with this same command):
>
> ```bash
> docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE EXTENSION IF NOT EXISTS vector"'
> ```
>
> (`make db-roles` does the same, with the roles.) No data changes. To check it:
> `docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dx vector"'`
> lists `vector` at version `1.0.0`.

#### Demo data
```bash
make release-demo                      # the release stack (or: bash scripts/release.sh demo --if-empty)
make demo-data                         # the dev stack
make release-demo DEMO_FLAGS=--reset   # delete the demo data and load it again
```
A pitch-ready dataset, made **through the real pipeline** rather than inserted:
`python -m app.devtools.seed_demo` (inside the backend container) signs in to the API like a
browser, creates the structure, uploads a generated PDF resume per application and waits until
the workers have stored, extracted, scored and matched every one, then moves candidates through
the stages with notes, as a recruiter would. Both seeded agencies get data, each seeing only its
own:

| | Default agency | Northbank Talent |
|---|---|---|
| Clients (besides "General") | Harbourline Logistics, Quillfield Health | Corvane Payments, Tidewell Energy |
| Campaigns | Senior Backend Engineer, Frontend Engineer (React), Machine Learning Engineer (closed, with a hire), DevOps Engineer | Platform Engineer (Go), Java Backend Developer, Mobile Engineer (Android and iOS) |
| Candidates | 24 (28 applications, 29 resumes) | 16 (19 applications, 19 resumes) |
| Recruiter limited to one client | `client.recruiter@default.example` (Quillfield Health) | `client.recruiter@northbank.example` (Corvane Payments) |
| Pending invitation | `invited.recruiter@default.example` | `invited.recruiter@northbank.example` |

Every campaign has strong, moderate, weak and rejected candidates; some people apply to two
campaigns, and one sends a revised resume (the email in other letter case, the phone written
differently) that the matching resolves to the same person and application. The best strong
and moderate matches of each ranked table are in the later stages (offer, or a hire in the closed
campaign, then technical, phone call, screened), the rejected ones rejected, the weak ones not
reviewed yet, and a second strong match waits for a first look (Home's "Ready for review").
Everything is fictional: invented names and companies, emails on `.example` domains, phones in
the US `555-01xx` range kept for fiction, and every PDF says so in its footer. The run prints the sign-in accounts: the eight of "Signing in locally" plus
the client-limited recruiters (same password; `SEED_USERS_PASSWORD` on the release stack).

- **The AI** is the stack's `AI_PROVIDER`: `fake` by default (deterministic, no key; the resumes
  are written so its scores spread over every category), Gemini with `AI_PROVIDER=gemini` and a key
  (about 100 model calls: a free-tier key may hit its quota, which the run retries twice, then
  reports).
- **Idempotent.** `--if-empty` (the default of the make targets) does nothing when the demo data
  is there; `--reset` deletes it (every campaign of the demo's clients with its applications,
  resumes and PDFs, through the API; then the demo's People, clients and invitations) and loads it
  again; no flag refuses when it is there. It never touches anything else, so in the dev stack it
  sits next to `make seed`'s data in the default agency.
- **Refused with `APP_ENV=production`**, like the other seeds. It waits for the workers at most
  `--timeout` seconds (600) per wave of uploads and says which step failed; after a failure, run
  it again with `--reset`.
- **Time and memory** (release stack, fake provider, Docker Desktop, 2026-11-30): 15–25 seconds
  on a fresh stack, of which the workers take about 10; about the same with `--reset`, and 5
  seconds for an `--if-empty` that finds the data. It runs inside the backend container, which
  grows by about 150 MB while it does (to about 290 MB); the workers peak as for any 50 uploads
  ("Memory and startup" under "Release check").

How each step is done (the API where an endpoint exists, the services where none does) is in the
module docstring of `backend/app/devtools/seed_demo.py`; the plan (people, resumes, tiers, stages)
in `demo_data.py`.

#### Signing in locally
Every `/api/v2` request needs a signed-in session, in every environment, the local stack
included: a server-side session in an HttpOnly cookie (`hf_session` over http in development,
`__Host-hf_session` with Secure cookies), plus a CSRF token in the `X-CSRF-Token` header on
POST, PUT, PATCH and DELETE (EPIC-02 §4). There is no anonymous or "development owner" access:
a request without a session is a 401. (The temporary `AUTH_REQUIRED=false` of E2-05 is gone
since E2-11; a `.env` that still sets it is ignored.)

The seed creates two agencies and one account per role in each, all with the
**development-only** password `hireflow-dev-password`. Outside `APP_ENV=development` or `test`
the seed uses `SEED_USERS_PASSWORD` instead (the release stack generates one, see "Release check"),
refuses without it, and never creates them with `APP_ENV=production`:

| Agency | Owner | Admin | Recruiter | Viewer |
|---|---|---|---|---|
| Default agency (the seeded campaigns) | `owner@default.example` | `admin@default.example` | `recruiter@default.example` | `viewer@default.example` |
| Northbank Talent (empty) | `owner@northbank.example` | `admin@northbank.example` | `recruiter@northbank.example` | `viewer@northbank.example` |

Both agencies have a client named "General" to run campaigns for; owners and admins add more in
Settings → Clients (or `/api/v2/clients`). What each account may do is under "Roles" below.

**Sign in at http://localhost:3000/login** (or the port your `next dev` runs on) with one of
these accounts. The app sends a signed-out visitor there and back to the page they asked for
afterwards; the user menu at the foot of the sidebar shows who you are and signs you out. Open the
app on `localhost`, not `127.0.0.1`: the session cookie belongs to the API's host, and the browser
sends it only to the same site. "Forgot password?" emails a reset link, and Settings → Team sends
invitations: both land in **Mailpit at http://localhost:8025** (below), never in a real inbox.
With Google or Microsoft set up ("Enable Google/Microsoft sign-in", below) the page offers those
too.

#### Roles
Each member of an agency has one role (EPIC-02
[§5.1](docs/specs/EPIC-02-identity-tenancy.md#51-roles) and the full permission matrix,
[§5.2](docs/specs/EPIC-02-identity-tenancy.md#52-permission-matrix), which
`app.modules.identity.permissions` implements and a test compares with the spec):

| Role | Meant for | Can |
|---|---|---|
| **Owner** | The agency's principal | Everything: campaigns, uploads, review, deletes and exports; clients; the team, including other owners and admins; renaming the agency. An agency always keeps at least one active owner |
| **Admin** | Runs the workspace | The same as an owner, except owners and admins on the team (they invite and manage recruiters and viewers) and renaming the agency |
| **Recruiter** | Day-to-day screening | Create and edit campaigns, upload resumes, review, delete and export applications, within their clients; no deleting campaigns, no clients or team settings |
| **Viewer** | Read-only (an account manager, a junior shadowing) | See campaigns, candidates, People, Home and Insights, within their clients; nothing else |

**Client-limited access:** recruiters and viewers can be limited to some of the agency's clients
("Only some clients" when inviting, or "Change client access…" in Settings → Team; the API:
`all_clients: false` and `client_ids` on `POST /api/v2/team/invitations` or
`PATCH /api/v2/team/members/{id}`). They then see only those clients' campaigns and their
applications, and any other campaign, application or client is a 404, exactly like another
agency's. The talent pool (People) stays agency-wide, without the applications outside their
clients (spec §5.3). Owners and admins always see every client. `GET /api/v2/me` lists your
`permissions` and `client_scope`; the app hides what your role can't do, and the API refuses it
anyway.

For scripts, sign in with `curl` (or the API docs, http://localhost:8000/api/v2/docs):

```bash
API=http://localhost:8000/api/v2
curl -s -c jar -b jar $API/auth/csrf                        # {"csrf_token": "..."} + hf_csrf cookie
TOKEN=$(grep hf_csrf jar | cut -f7)
curl -s -c jar -b jar -H "X-CSRF-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"email":"owner@default.example","password":"hireflow-dev-password"}' $API/auth/login
curl -s -b jar $API/me                                      # the signed-in user and agency
```

Without the cookie jar, `curl $API/campaigns` is a 401 `Not signed in`. Outside development and
test the API refuses to start with `SESSION_COOKIE_SECURE=false`, `EMAIL_BACKEND=console` or a
weak or template `SECRET_KEY`, and anywhere with a wildcard in `CORS_ORIGINS`.

Agencies and their owners are created by an operator command (there is no sign-up):

```bash
docker compose exec backend python -m app.modules.identity.cli create-agency \
  --name "Rao Recruiting" --owner-email you@example.com          # asks for the owner's password
docker compose exec backend python -m app.modules.identity.cli create-owner \
  --email you@example.com --agency-name "Rao Recruiting"         # owner of the default agency, renamed
```

Talent search and the rediscovery agent are **per-agency feature flags** (`semantic_search`,
`talent_rediscovery`, which needs the first), turned on and off by the same command; with
neither option it shows them. `make demo-data` turns both on for its two demo agencies. For any
other agency, turning one on is refused unless `AI_PAID_TIER=true`: these features send profile
text to the AI provider, and Gemini's free tier may use what it receives (spec EPIC-06-08 §10.6).

```bash
docker compose exec backend python -m app.modules.identity.cli features --agency northbank \
  --enable semantic_search talent_rediscovery      # or --disable …; no option: show them
```

With `semantic_search` on, every upload also **indexes** the Person for talent search (the
`ingestion.index_person` task on `worker_ai`: their profile cut into chunks, and only the chunks
whose text changed are sent to the embedding model). Turning the flag on queues the agency's
**backfill**, which indexes the People already there at `INDEX_BACKFILL_PEOPLE_PER_MINUTE`
(30 a minute, under Gemini's free-tier limits). The same by hand, e.g. after changing the
embedding model, or for People a failed indexing left out (a daily check logs
`unindexed_people` for them):

```bash
docker compose exec backend python -m app.modules.ingestion.reindex \
  [--agency northbank] [--only-missing] [--model OLD_MODEL@768] [--rate 30] [--dry-run]
```

It queues one task per Person, under that Person's agency, paced at `--rate` a minute, and
refuses to start when `EMBEDDING_DIMENSIONS` is not the vector column's size. What indexing
used is counted per agency, day and model in `ai_usage_daily` (requests and tokens).

The indexed People are searchable by meaning and by words at `GET /api/v2/talent/search?q=`
(hybrid search with Reciprocal Rank Fusion; an email- or phone-like `q` searches names and
contact details instead). To measure the search on a synthetic agency of 50,000 chunks (it
deletes its rows afterwards; refused with `APP_ENV=production`; a few minutes):

```bash
docker compose exec backend python -m app.devtools.bench_search [--chunks 50000] [--runs 100]
```

To measure how **good** the search is, `make eval-search` loads a golden set of 144 fictional
People with known right answers (through the API and the workers, in its own agency `golden`)
and scores 40 queries for word, vector and hybrid search (recall@10, MRR, nDCG@10).
`EVAL_PROVIDER=gemini` measures the real model; CI checks the fake provider's numbers against a
committed baseline. See [docs/evals](docs/evals/README.md).

#### Emails in development (Mailpit)
Invitations, password-reset links and "your password was changed" notices are emailed
(EPIC-02 §4.4). The Compose stack sends them to **[Mailpit](https://mailpit.axllent.org)**, which
catches every message: read them at **http://localhost:8025** (`MAILPIT_UI_HOST_PORT`). Nothing
leaves your machine. The API renders a message, and the `worker_default` service (Celery queue
`default`) sends it, so an email shows up a second or two after the request. Its links point at
`FRONTEND_URL` (default `http://localhost:3000`; set it in `.env` if you run the frontend on
another port, e.g. `http://localhost:3001`). The token is in the link's `#fragment`. Without
Compose, `EMAIL_BACKEND=console` logs the messages instead (development and test only).

#### Inviting a teammate locally
Sign in as an owner or admin (for example `owner@default.example`) and open **Settings → Team**:
"Invite a teammate" takes the email address, the role and, for a recruiter or viewer, all
clients or only some. The pending invitation shows under the members, with Resend and Revoke.
For scripts, send it with `curl` (or http://localhost:8000/api/v2/docs), signed in as above:

```bash
API=http://localhost:8000/api/v2
TOKEN=$(grep hf_csrf jar | cut -f7)
curl -s -b jar -H "X-CSRF-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"email":"nina@example.com","role":"recruiter"}' $API/team/invitations      # 201
```

Then open the email in Mailpit (http://localhost:8025) and follow its link
(`/accept-invite#token=…`, in a private window if you are signed in as someone else): the page
shows the agency, who invited you and the role, and creates the account with a name and a
password (an address that already has an account signs in first, then joins).

Admins invite recruiters and viewers; owners invite any role. An invitation link works for 7
days (resend it for a new one), a reset link for 30 minutes, once. Settings → Team changes a
member's role and client access and deactivates or reactivates them (the API:
`GET /team/members`, `PATCH /team/members/{id}`, `POST /team/members/{id}/deactivate` and
`/reactivate`, spec §8.2). Nobody changes their own row, only owners change owners and admins,
and the last active owner stays an owner; the screen says which rule holds a row back. A
forgotten password: "Forgot password?" on the login page emails a link (the answer is the same
whether or not the account exists; the API is `POST /auth/password-reset`), and the link's page
(`/reset-password#token=…`) sets the new password and signs the account out everywhere.

#### Enable Google/Microsoft sign-in
"Continue with Google" and "Continue with Microsoft" (EPIC-02 §4.3, E2-08) are optional and off
by default: without credentials `GET /api/v2/auth/providers` lists nothing, the buttons are
hidden and the provider's endpoints answer 404. To offer one, register an app with the provider,
put its client id **and** secret in `.env` (never commit them) and restart the backend
(`docker compose up -d backend`). There is no self sign-up: the button signs in people who have
an account (the first time it is linked by the address the provider **verified**, and they get
an email about it) or accepts an invitation; anyone else is told there is no account.

The redirect URI to register is `{API_PUBLIC_URL}/api/v2/auth/oidc/{provider}/callback`,
locally `http://localhost:8000/api/v2/auth/oidc/google/callback` and
`…/microsoft/callback`. `API_PUBLIC_URL` (default `http://localhost:8000`) is the API as the
browser reaches it (`NEXT_PUBLIC_API_URL`). Google and Microsoft accept plain `http` redirect
URIs for `localhost` only: anywhere else the API must be served over **HTTPS** (outside
development the settings refuse a provider with a non-https `API_PUBLIC_URL`). Scopes:
`openid email profile`.

**Google** ([Google Cloud console](https://console.cloud.google.com/apis/credentials)):
1. In a project, **APIs & Services → OAuth consent screen**: user type External (or Internal
   for one Workspace organisation), app name and support email, scopes `openid`, `email`,
   `profile`. While the app is in *Testing*, add your Google accounts as test users.
2. **Credentials → Create credentials → OAuth client ID**, type *Web application*, authorized
   redirect URI `http://localhost:8000/api/v2/auth/oidc/google/callback` (no JavaScript origin
   is needed: only the API talks to Google).
3. `.env`: `OIDC_GOOGLE_CLIENT_ID=<client id>`, `OIDC_GOOGLE_CLIENT_SECRET=<client secret>`.

**Microsoft** ([Microsoft Entra admin center](https://entra.microsoft.com), work and school
accounts only):
1. **App registrations → New registration**: supported account types *Accounts in any
   organizational directory* (multitenant, for `OIDC_MICROSOFT_TENANT=organizations`), or *this
   organizational directory only* with `OIDC_MICROSOFT_TENANT=<your tenant id>`. Redirect URI:
   platform *Web*, `http://localhost:8000/api/v2/auth/oidc/microsoft/callback`.
2. **Certificates & secrets → New client secret**: `.env` gets `OIDC_MICROSOFT_CLIENT_SECRET=<the
   secret's value>` and `OIDC_MICROSOFT_CLIENT_ID=<Application (client) ID>`.
3. **Token configuration → Add optional claim → ID**: `email` and `xms_edov` (or in the
   **Manifest**, `optionalClaims.idToken`: `{"name": "xms_edov", "essential": false}`). HireFlow
   trusts a Microsoft address only with `xms_edov` true (the tenant verified the email's
   domain), so without it an identity that is not linked yet can only join through an
   invitation. **API permissions**: Microsoft Graph `openid`, `email`, `profile` (delegated).

`GET http://localhost:8000/api/v2/auth/providers` then lists the provider, and the login page
(and an invitation's page) shows **Continue with Google / Microsoft** above the email form. The
button starts the flow and opens the provider; you come back to `FRONTEND_URL` signed in (on the
page you asked for), or to `/login?error=…`, which says what went wrong (no account for the
address, no agency access, the address not verified by the provider, a used invitation, a
cancelled or expired sign-in, too many attempts). `FRONTEND_URL` must be the address your
frontend runs on, since that is where the API sends you back.

### 4. Open the app
| Service | URL |
|---|---|
| Frontend (Next.js) | http://localhost:3000 |
| Backend API Docs | http://localhost:8000/docs |
| Flower (Celery) | http://localhost:5555 |
| MinIO Console | http://localhost:9001 |
| Mailpit (emails) | http://localhost:8025 |

---

## Development (without Docker)

### Backend
```bash
cd backend
uv sync                 # creates .venv from uv.lock (incl. dev tools); install uv: https://docs.astral.sh/uv/
source .venv/bin/activate
pre-commit install      # optional: run ruff + mypy + import-linter on every commit (make lint / format / typecheck / test)

# Start services locally (need redis + postgres + minio running).
# AI_PROVIDER=fake runs the whole pipeline without a Gemini key (deterministic answers).
uvicorn app.main:app --reload --port 8000

# Worker 1 (PDF extraction)
celery -A app.platform.celery_app worker -Q extract_queue --concurrency=4 --loglevel=info

# Worker 2 (AI processing)
celery -A app.platform.celery_app worker -Q ai_queue --concurrency=2 --loglevel=info

# Worker 3 (email and the daily purge; EMAIL_BACKEND=console logs the emails)
celery -A app.platform.celery_app worker -Q default --concurrency=2 --loglevel=info

# Worker 4 (agent runs: rediscovery, its approvals and their daily expiry)
celery -A app.platform.celery_app worker -Q agent_queue --concurrency=1 --loglevel=info

# Beat: the daily purge, the talent-search index check and the agent runs' expiry
celery -A app.platform.celery_app beat --loglevel=info
```

### Backend tests
```bash
make test               # or, from backend/: uv run pytest
```
Tests need only **Docker** running. The session starts a throwaway `pgvector/pgvector:1.0.0-pg16-bookworm`
container with [testcontainers](https://testcontainers.com/), creates the roles and the `vector`
extension (`docker/postgres/roles.sql`, as its superuser), runs `alembic upgrade head` on it,
and wraps every test in a transaction that is rolled back. Celery dispatch, MinIO, Redis and
Gemini are replaced with in-memory fakes; no Redis, MinIO or Gemini access is needed (tests that
don't pin Gemini specifics use `AI_PROVIDER=fake` through the `fake_ai` fixture). Coverage is
printed after each run. Fixtures are documented at the top of `backend/tests/conftest.py`.

`backend/tests/contract_v2/` holds snapshot tests that record what every `/api/v2` endpoint
returns, and the whole OpenAPI document; they define the API contract. Read its
[README](backend/tests/contract_v2/README.md) before running `--snapshot-update`.

### Frontend
```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev

npm run lint              # ESLint, incl. feature-folder boundaries (src/features/README.md)
npx tsc --noEmit          # type check
npm test                  # Vitest + Testing Library (npm run test:watch to watch)
npm run check:contrast    # WCAG AA contrast of the design tokens, light and dark
```

Node 22 LTS or newer (`engines` in `package.json`; CI and the Docker image use Node 22).

**API client.** New screens call `/api/v2` through a client generated from the backend's OpenAPI
document ([ADR 0006](docs/adr/0006-contract-first-api-client.md)): `src/lib/api/client.ts`
(`openapi-fetch`, errors as a typed `ApiProblem`), the generated `src/lib/api/schema.d.ts` and the
TanStack Query keys in `src/lib/api/query-keys.ts`. After changing a v2 endpoint or schema, run
`make api-client` (exports the document without a server, then `npm run api:generate`) and commit
both files in `src/lib/api/`; CI fails if they are stale. How state is split between Query, the URL
and React is in [ADR 0007](docs/adr/0007-frontend-state-model.md).

The design system lives in `src/styles/tokens.css` (colour, radius and type tokens, light and dark)
and `src/components/ui` (shadcn/ui primitives). Open **http://localhost:3000/dev/ui** in a dev build
to see every component in every state, in both themes. Press **⌘K / Ctrl+K** anywhere for the
command palette.

### End-to-end tests
```bash
cd frontend && npm ci && npx playwright install chromium   # once
make e2e                  # or: bash scripts/e2e.sh (no make needed, e.g. Git Bash on Windows)
```
[Playwright](https://playwright.dev) runs the hero flow in Chromium (`frontend/e2e/`): create a
campaign with JD extraction, upload 3 PDFs and watch them reach Done, filter the ranked table,
change a candidate's stage in the review panel, open the Person profile, export CSV, then the
campaign's Insights, Talent (with a search) and Home. It runs signed in as the seeded
`recruiter@default.example`: a `setup` project signs in once per role the specs start as (the
recruiter, the Default agency's viewer, Northbank's admin) through the login page and saves each
browser state (`frontend/e2e/auth.setup.ts`, `STATE` in `e2e/support/users.ts`). The other specs
(EPIC-02 §11.4):

- `auth.spec.ts` starts signed out: sign in and out, a wrong password then the right one, the back
  button after signing out (no data), coming back to the page you asked for, a password reset
  and an admin's invitation read from Mailpit.
- `team.spec.ts`: an owner adds a client and invites a recruiter limited to it from Settings →
  Team, who then sees only that client's campaigns (another client's campaign URL is not found)
  and switches to a second agency; the viewer gets no write action, and a write page's URL shows
  the no-access state.
- `isolation.spec.ts`: Northbank's admin sees none of the Default agency's campaigns or People,
  and its campaign, candidate and Person URLs are not-found pages, with nothing of the other
  agency in any API answer.
- `talent-pool.spec.ts` (Northbank, which has `talent_rediscovery`): three resumes uploaded to an
  earlier campaign are indexed; on a new campaign's Talent pool tab the admin runs the agent on
  the fake AI, reads the brief (an age requirement ignored) and the evidence, approves one person
  and skips another, and finds the approved one in the Sourced stage, scored; the suggestions are
  checked again at 390 px.

Data is arranged through the API (with the user's cookie and CSRF header) or taken from the
seed, not clicked through. Every page these visit is checked with
[axe](https://github.com/dequelabs/axe-core) in light and dark (no serious or critical violations)
and screenshotted in both themes.

`make e2e` starts its own Compose project, **`hireflow-e2e`**, next to your dev stack without
touching it: its own containers and volumes, the frontend on port **13000** and the API on
**18000** (`E2E_FRONTEND_PORT`, `E2E_BACKEND_PORT`), its own Mailpit on **18025**
(`E2E_MAILPIT_PORT`, by default the API port + 25; Playwright gets it as `E2E_MAILPIT_URL` to read
invitation and reset links), `AI_PROVIDER=fake`, configured from
`.env.example` (your `.env` is not read) and a production build of the frontend
(`docker-compose.e2e.yml`). It migrates, seeds a small deterministic dataset, runs the suite and
removes the project again. The tests create the data they check (a new campaign, generated PDFs
with the run's id), so they don't depend on earlier runs; a few read the seed's campaigns (the
viewer's, and the other agency's in `isolation.spec.ts`).

- **Debug:** `E2E_KEEP=1 make e2e` keeps the stack up; then `make e2e-test E2E_ARGS="--ui"` (or
  `--headed`, `--debug`) re-runs against it, and `make e2e-down` removes it.
- **Results** in `frontend/e2e-results/`: `screenshots/{light,dark}/`, the HTML report
  (`npm run e2e:report`) and, for a failure, traces, videos and `compose.log`. CI's **`e2e`** job
  runs the same script and uploads the screenshots (and on failure the report) as artifacts.
- **README screenshots:** `E2E_SCREENSHOT_DIR=docs/screenshots make e2e` (a path from the repo
  root) also writes the product tour's screenshots, cropped to the 1440 × 900 viewport, over the
  ones in `docs/screenshots/`. Which screens and themes go there is the `docs` option of
  `checkScreen` in `frontend/e2e/hero-flow.spec.ts` and `team.spec.ts`. That run uses friendly demo names (no run
  id in the campaign title, e-mails or file names), so run it on a fresh stack, the default.

### Release check
```bash
make release-up      # or: bash scripts/release.sh up   (Git Bash on Windows, no make needed)
make release-check   # prove it behaves like production
make release-down    # stop it (data kept)   ·   make release-reset: delete its data
```
The **release stack** runs HireFlow AI the way it will run in the cloud (E5), on this machine:
**https://hireflow.localhost**, one origin with `/api/*` routed to the backend and everything else
to the Next.js production build, under `APP_ENV=staging`, so every production check of the
settings applies (a real `SECRET_KEY`, Secure `__Host-` cookies, SMTP email, CORS for that one
origin). It is its own Compose project, **`hireflow-release`** (`docker-compose.release.yml`): its
own containers, network and volumes, next to your dev stack without touching it, and it never
reads `.env`.

| Service | What runs | Reached at |
|---|---|---|
| `caddy` | Caddy 2.11 with its own local CA (`tls internal`; `docker/caddy/Caddyfile`) | **https://hireflow.localhost** (127.0.0.1:443, `RELEASE_HTTPS_PORT`; its port 80 on 8080, `RELEASE_HTTP_PORT`, redirects) |
| `frontend` | The standalone production build (`frontend/Dockerfile.e2e`), built with `NEXT_PUBLIC_API_URL=/`: every API call is relative, on the page's own origin | through Caddy |
| `backend` | uvicorn without `--reload` or an access log, as the image's unprivileged user `hireflow`; the client's address and scheme from Caddy's `X-Forwarded-For` / `-Proto`, one hop from the right (`TRUSTED_PROXY_HOPS=1`; uvicorn's own `--proxy-headers` is off) | through Caddy, `/api/*` |
| `worker_extract`, `worker_ai`, `worker_default`, `worker_agent`, `celery_beat` | The four Celery workers (`worker_agent`: agent runs, E8-02) and beat, from the backend image (also as `hireflow`); the workers get 60 s to finish their tasks when stopped | — |
| `postgres` | pgvector Postgres 16 with `hireflow_owner` and `hireflow_app` (`docker/postgres/init/10-roles.sh`) | inside the stack only |
| `redis`, `minio` | Redis (with a password) and MinIO | inside the stack only |
| `mailpit` | The SMTP server: every email (invitations, resets) is caught here | http://localhost:8026 (`RELEASE_MAILPIT_PORT`) |
| `flower` | Optional: `RELEASE_PROFILES=tools make release-up` | http://localhost:15555 (`RELEASE_FLOWER_PORT`) |

**Secrets.** The first `release-up` writes **`.env.release`** (gitignored) with generated values:
`SECRET_KEY`, the database passwords (`POSTGRES_PASSWORD`, `HIREFLOW_OWNER_PASSWORD`,
`HIREFLOW_APP_PASSWORD`), `REDIS_PASSWORD`, MinIO's root user and password, Flower's user and
password, and `SEED_USERS_PASSWORD`. Nothing in the stack has a default credential, and the
scripts never print a secret. A later `release-up` only adds a value that is missing; delete a line
to have it generated again (the database and MinIO passwords after a `release-reset`, since the
volumes keep the old ones).

**Signing in.** `release-up` migrates (as `hireflow_owner`) and seeds the same eight accounts as
the dev seed ("Signing in locally"), with the password **`SEED_USERS_PASSWORD` from
`.env.release`** instead of the development one. The release stack has no campaigns until you
make some, or load the demo data: `make release-demo` ("Demo data" above).

**The AI.** `AI_PROVIDER=fake` by default: deterministic, offline, no key. To try Gemini, add your
own key to `.env.release` (the stack never reads `.env`) and run `make release-up` again:
```bash
AI_PROVIDER=gemini
GEMINI_API_KEY=<your key>
```

**The certificate (Windows).** Caddy signs `hireflow.localhost` with its own local CA, which no
browser trusts yet: either accept the warning once per browser ("Advanced → Continue"), or trust
the CA for your Windows user. The CA lives in the `caddy_data` volume: `release-reset` keeps it,
`release-purge` deletes it. Neither the stack nor the scripts install it anywhere. To trust it:
```bash
make release-ca      # or: bash scripts/release.sh ca   → hireflow-release-root.crt (gitignored)
```
then double-click `hireflow-release-root.crt` → **Install Certificate…** → **Current User** →
**Place all certificates in the following store** → **Trusted Root Certification Authorities**,
and accept the prompt (or in PowerShell:
`Import-Certificate -FilePath .\hireflow-release-root.crt -CertStoreLocation Cert:\CurrentUser\Root`).
Chrome and Edge use that store (restart them); Firefox has its own (Settings → Certificates →
Import, or `security.enterprise_roots.enabled`). Delete the `.crt` afterwards (it is not a
secret, but it is not for the repo either). To remove the trust later: `certmgr.msc` → Trusted Root
Certification Authorities → Certificates → "Caddy Local Authority - …" → Delete. Chrome, Edge and
Firefox resolve `*.localhost` to your machine themselves; nothing goes in the hosts file.

**Hostname and TLS are configuration** (`.env.release`; the file lists every option), so the same
stack and images serve a deployment too (E5):

| `RELEASE_TLS` | For | Caddy | Also set |
|---|---|---|---|
| `internal` (default) | this machine | HTTPS for `RELEASE_HOST` (default `hireflow.localhost`) with its local CA | — |
| `acme` | a server with a public hostname | HTTPS with a Let's Encrypt certificate | `RELEASE_HOST`, `RELEASE_BIND=0.0.0.0`, `RELEASE_HTTP_PORT=80` |
| `off` | behind a tunnel that serves https (Cloudflare) | plain HTTP on its port 80 for any hostname; tells the app the browser used https | `RELEASE_HOST` (the tunnel's hostname), `CADDY_TRUSTED_PROXIES` (the tunnel's address, e.g. `private_ranges`), `CADDY_CLIENT_IP_HEADERS=CF-Connecting-IP` |

`RELEASE_HOST` becomes the app's origin (`CORS_ORIGINS`, `FRONTEND_URL` for email links,
`API_PUBLIC_URL`) and Caddy's site; the frontend image does not depend on it. Caddy caps a request
body at 100 MB (`RELEASE_MAX_REQUEST_BODY`), what Cloudflare's free plan allows; the API itself
answers 413 above `MAX_UPLOAD_REQUEST_MB` (25 MB) before reading the body. Behind a tunnel Caddy
takes the client's address from the tunnel's header (`CADDY_CLIENT_IP_HEADERS`, from
`CADDY_TRUSTED_PROXIES` only, the right-most untrusted entry of an `X-Forwarded-For`) and passes
that one address on, so the API's `TRUSTED_PROXY_HOPS` stays 1 in every mode. Email goes to
Mailpit unless `SMTP_HOST` and friends say otherwise (a server that must deliver real email also
sets `SMTP_ALLOW_MAIL_CATCHER=false`, so a forgotten `SMTP_HOST` stops the API instead). Every
container's log is rotated (3 × 10 MB) and every line the backend writes is JSON with `severity`.

**`make release-check`** (`scripts/release-check.sh`) proves it behaves like production, and
exits non-zero otherwise:
- over HTTPS with curl: the pages and the API on one origin (a signed-out page redirects to
  `https://…/login`, Next's static files are served); the API's and the pages' security headers
  (`X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store` on the API,
  `X-Frame-Options` and `Strict-Transport-Security` on the pages; no `Server`, `Via` or
  `X-Powered-By`); the event stream arrives through the proxy at once; a 26 MB upload is the
  API's 413 problem; the CSRF
  and session cookies are `__Host-hf_csrf` and `__Host-hf_session`, `Secure`, host-only, `Path=/`;
  a sign-in or a signed-in write from a foreign origin is a 403, and so is `http://` for the same
  host (which shows the API sees `https` through Caddy), and the CORS preflight gets no
  `Access-Control-Allow-Origin`;
- inside the stack: the API records the browser's address, not Caddy's and not a made-up
  `X-Forwarded-For`; `APP_ENV=staging`, `check_rls: OK`, and the API and the three workers log
  `database_role_checked role=hireflow_app`; the API, the workers and beat run as the
  unprivileged `hireflow`, and the API's lines are JSON with `severity`;
- in Chromium (Playwright, `frontend/release-check/`; needs `npx playwright install chromium`
  once, as for the E2E tests): signing in through the login page keeps the `__Host-` cookies with
  an untrusted certificate, a campaign is created, an uploaded PDF is processed by the workers to a
  scored candidate (live, over the event stream), an invitation email arrives in Mailpit with an
  `https://hireflow.localhost/accept-invite` link that opens, and no request leaves the origin.
  Screenshots (light and dark) go to `frontend/release-check-results/screenshots/`.
- build once, deploy anywhere (`scripts/web-image-check.sh`, below): the stack's own frontend
  image on two more hostnames.

Each run creates its own campaign and invitation, so it can run again on the same stack.

**Build once, deploy anywhere** (E5-02). The production web image is built without arguments and
names no host: in same-origin mode (`NEXT_PUBLIC_API_URL=/`, `frontend/Dockerfile.e2e`'s default)
the browser calls `/api/v2/…` on whatever host served the page, `src/proxy.ts` treats the API as
being on that host, and `next.config.ts` adds its `/api` rewrite only for an absolute API URL
(development's `http://localhost:8000`, unchanged, and the E2E stack's). So the same image serves
`hireflow.localhost`, a tunnel's changing hostname and a VM's domain. `scripts/web-image-check.sh`
proves it next to a running stack: it serves the image on `alpha.localhost` and `beta.localhost`
(127.0.0.1:8098, `WEB_CHECK_PORT`) behind a Caddy with the release stack's routes, and checks on
each host the login page, the signed-out redirect (to `/login` on the same host) and an API call,
in curl and in Chromium, and that the client bundle names no API origin. `make release-check` runs
it on the release stack's image; CI runs it next to the E2E stack, building the image without
arguments (`WEB_CHECK_PROJECT=hireflow-e2e`). Its two containers join the stack's Compose project
for the check and are removed afterwards.

**`make release-walkthrough`** (`scripts/release.sh walkthrough`) is the release walkthrough
([docs/release/walkthrough.md](docs/release/walkthrough.md)): with the demo data loaded, Playwright
follows its checklist over every screen and role (sign-in, invitation and reset through Mailpit,
the agency switch, a campaign from brief to shortlist, each role, light and dark, phone width) and
saves a screenshot of each screen in both themes, with axe's and the console's findings, to
`frontend/walkthrough-results/` (open `index.html` there). **`make release-lighthouse`** runs
Lighthouse (performance, accessibility, best practices) on Home, a campaign and the review panel,
signed in, into `frontend/walkthrough-results/lighthouse/`. Neither is a gate; `release-check` is.

**Memory and startup** (measured with `make release-stats` on Docker Desktop, 2026-11-30): about
**1.05 GB idle** and **1.15 GB** at the peak of processing 100 uploaded resumes (each container's
own peak, added up): the workers about 125–265 MB each (`worker_extract` with 2 processes is the
largest), beat 100 MB, the API 140 MB, MinIO 125 MB, Next 80 MB, Postgres 60 MB, Caddy, Redis and
Mailpit under 30 MB each. Next to the dev stack (about 0.8 GB) that fits the 5.7 GB Docker VM,
but don't run an E2E project at the same time. Flower (+50 MB) stays off unless
`RELEASE_PROFILES=tools`; fewer worker processes (`WORKER_EXTRACT_CONCURRENCY=1`, ...) save about
50 MB each. `release-up` takes about 2 minutes on a new volume with cached images (healthy 35 s
after the build, then the migrations and the seed), about 4 minutes with the first image build.

**Commands:** `release-up`, `release-check`, `release-down` (stop; data kept), `release-reset`
(delete the data: database, Redis, files; keeps Caddy's CA and `.env.release`), `release-purge`
(everything of the project, the CA and images included), `release-stats` (`docker stats` of its
containers), `release-logs`, `release-ca` (Caddy's root certificate, above), `release-walkthrough` and `release-lighthouse`. Without
make: `bash scripts/release.sh up|check|walkthrough|lighthouse|down|reset|purge|stats|logs|ca`.
Always pass `--env-file .env.release` to a `docker compose` command of your own against
`docker-compose.release.yml`: without it Compose would read your `.env` for its `${...}` values.

**Registry images instead of a local build.** `release-up` builds the backend and web images on
this machine by default. With **`HIREFLOW_TAG`** set, in the environment or in `.env.release`, it
pulls the ones CI published instead ("Images on GHCR", below) and builds nothing:
```bash
HIREFLOW_TAG=stage2 bash scripts/release.sh up                       # what the stage-2 VM runs
HIREFLOW_TAG=sha-$(git rev-parse HEAD) bash scripts/release.sh up    # one merge to master, pinned
```
The script then adds the override **`docker-compose.images.yml`** (`-f docker-compose.release.yml
-f docker-compose.images.yml`): every app service takes
`image: ghcr.io/pavanraut131/hireflow-backend:${HIREFLOW_TAG}` (or `hireflow-web`) and its `build:`
is removed (`!reset`, Compose 2.24 or later), so Compose only ever pulls them; `HIREFLOW_REGISTRY`
points at a fork's images. Remove `HIREFLOW_TAG` to build locally again. A `sha-` tag exists once
that commit's Images run on `master` has finished.

### Images on GHCR
`.github/workflows/images.yml` publishes **`ghcr.io/pavanraut131/hireflow-backend`** and
**`ghcr.io/pavanraut131/hireflow-web`** for **linux/amd64 and linux/arm64** on every merge to
`master` (EPIC-05 §6.3–6.4). The backend image runs the API, the workers, beat and Flower; the web
image is the standalone production build (`frontend/Dockerfile.e2e`) with `NEXT_PUBLIC_API_URL=/`,
the release stack's, so one image serves any hostname behind Caddy. Neither holds configuration or
secrets: everything comes from the environment at run time (`.env.release`).

- **How:** each image is built **natively** on an amd64 runner (`ubuntu-latest`) and an arm64 one
  (`ubuntu-24.04-arm`, free for public repositories), with BuildKit's GitHub Actions cache, checked,
  and pushed by digest; a merge job joins the two digests into one multi-architecture tag. Docker
  pulls the right one for the machine.
- **Tags:** **`sha-<full git sha>`** for every merge (never moved), and **`stage2`**, moved to the
  new `sha-` tag once both images have it, if that commit is still `master`'s head (a slower, older
  run never moves it back).
- **Checks, on both architectures:** the image's architecture; **no secrets**
  (`scripts/check-image-secrets.sh IMAGE`, over the image's `ENV`, its build history and its files:
  no variable named like a secret, no `.env` or key file, no private key or token of a known format
  such as a Google API key, no HireFlow secret given a value in a config file); the backend's
  compiled packages (`python -c "import fitz, argon2, cryptography, asyncpg"` and more),
  `tesseract --version` and `pdftotext -v`; the web image serving `/login`.
- **Pull requests** that change what goes into the images (the Dockerfiles, `.dockerignore`, the
  lock files, the workflow or its scripts) run the same builds and checks **without pushing**, so
  the PR shows arm64 still works. They are not required checks (they don't run on every PR).
- **Cleanup:** every Monday, `scripts/ghcr-cleanup.sh` keeps the newest **30 `sha-` versions** of
  each package, `stage2` and any other tag, and the untagged per-architecture images they point at;
  it deletes the rest. To see what it would delete: Actions → **Images** → **Run workflow** →
  `cleanup-dry-run`.
- Actions are pinned to commit SHAs (the release in a comment); this is the only workflow with
  `packages: write`, and it pushes only from `master`. Nothing is pushed from a laptop.

**One-time steps for the repository owner**, after the first Images run on `master`:
1. **Make both packages public** (GHCR creates them private): GitHub → your profile → **Packages** →
   `hireflow-backend` → **Package settings** → **Danger Zone** → **Change visibility** → **Public**,
   and type the name to confirm. The same for `hireflow-web`. The VM then pulls without a token; to
   keep them private instead, give the VM a token with `read:packages` only (`docker login ghcr.io`).
2. **Check the link to the repository:** the package page should show it is connected to
   `pavanraut131/AI-Recruitment-Platform` (the images' `org.opencontainers.image.source` label does
   it). If not: **Package settings** → **Connect repository**.
3. **Check Actions access** (for the cleanup): **Package settings** → **Manage Actions access**
   should list the repository with the **Admin** role (GitHub gives it to the repository whose
   workflow created the package). Without it the cleanup can't delete versions, and fails saying so.

---

## Project Structure

```
.
├── backend/
│   ├── app/
│   │   ├── platform/         # Shared kernel (no imports from modules/)
│   │   │   ├── config.py     # Pydantic settings
│   │   │   ├── database.py   # Async SQLAlchemy
│   │   │   ├── storage.py    # MinIO/S3 abstraction
│   │   │   ├── logging.py    # structlog setup
│   │   │   └── celery_app.py # Celery app + routing (`celery -A app.platform.celery_app`)
│   │   ├── modules/          # Domain modules (EPIC-00 §3); each exposes service.py + schemas.py
│   │   │   ├── agents/       # The rediscovery agent (E8)
│   │   │   │   ├── rediscovery.py  # The LangGraph graph: understand → plan → retrieve → check → select → draft
│   │   │   │   ├── evidence.py     # Verifies every quote against the stored profile; the scores
│   │   │   │   ├── checkpointer.py # Postgres checkpointer, encrypted (CHECKPOINT_ENCRYPTION_KEY), under RLS
│   │   │   │   ├── service.py      # Start, stop, read runs; approve or skip suggestions
│   │   │   │   ├── tasks.py        # Celery: run and resume a graph, expire undecided runs
│   │   │   │   └── router_v2.py    # /campaigns/{id}/agent-runs and /agent-runs/{id}: start, read, decide, cancel
│   │   │   ├── ingestion/    # Upload pipeline and search indexing
│   │   │   │   ├── tasks.py        # Celery: PDF → text → AI → Person + Application; index_person, backfill, daily check
│   │   │   │   ├── indexing.py     # Chunk, embed only what changed, store, meter
│   │   │   │   ├── reindex.py      # Ops: queue indexing for an agency (python -m app.modules.ingestion.reindex)
│   │   │   │   ├── events.py       # Redis pub/sub progress events, one channel per campaign (SSE source)
│   │   │   │   ├── pdf.py          # pdfplumber + PyMuPDF
│   │   │   │   ├── reset_stuck.py  # Ops: re-queue stuck resumes
│   │   │   │   └── verify_people_applications.py # Ops: cross-module consistency check
│   │   │   ├── hiring/       # Clients, campaigns, applications, JD parsing
│   │   │   ├── talent/       # People, identifiers, conflicts, resolve_person; chunks.py, search.py (hybrid search), index_store.py
│   │   │   ├── identity/     # Agencies, users, roles, sessions, invitations, Google/Microsoft sign-in, feature flags; cli.py (operator commands)
│   │   │   └── ai/           # All LLM access, behind the AIService protocol
│   │   │       ├── service.py      # AIService, errors, Usage and metered(), get_ai_service() (AI_PROVIDER)
│   │   │       ├── gemini.py       # Google Gemini implementation (google-genai SDK)
│   │   │       ├── fake.py         # Deterministic offline implementation (AI_PROVIDER=fake)
│   │   │       ├── prompts.py      # Prompt templates, the shared writing rules, prompt fencing
│   │   │       ├── agent_calls.py  # The agent's four model calls, validated and repaired
│   │   │       ├── protected.py    # The keyword check for protected attributes
│   │   │       └── check.py        # Smoke test of the configured provider (python -m app.modules.ai.check)
│   │   │   # Each module: router_v2.py (HTTP), service.py + schemas.py (public interface), repository.py, models.py
│   │   ├── api/v2/           # Composition layer: endpoints spanning several modules (campaigns, applications, people, talent, Home, clients, team)
│   │   ├── v2.py             # The /api/v2 sub-application: routers, CSRF, problem responses, OpenAPI
│   │   ├── devtools/         # Dev-only: seeds, demo data, golden sets, eval_search, bench_search, check_rls; never imported by app code
│   │   └── main.py           # FastAPI app + lifespan
│   └── alembic/              # Database migrations
├── frontend/
│   ├── e2e/                  # Playwright end-to-end tests (hero flow, axe, screenshots)
│   └── src/
│       ├── app/              # Next.js App Router routes (thin)
│       │   ├── layout.tsx            # Root layout: fonts, themes, toaster
│       │   ├── (auth)/               # Sign-in, agency choice, invitations, password reset
│       │   └── (app)/                # The signed-in app, inside the app shell
│       │       ├── page.tsx              # Home
│       │       ├── campaigns/            # List, new, and a campaign's workspace (candidates, uploads, insights, talent pool)
│       │       ├── people/[id]/          # Person profile
│       │       ├── talent/               # Everyone who applied; search by meaning
│       │       ├── settings/             # Profile, agency, team, clients
│       │       ├── candidates/[id]/      # Old /candidates/<id> links → the application in its campaign
│       │       └── dev/                  # Component gallery (dev builds only)
│       ├── components/
│       │   ├── ui/               # shadcn/ui primitives
│       │   ├── app-shell/        # Sidebar, top bar, ⌘K palette, theme toggle
│       │   └── …                 # Shared pieces used by several features (data states, badges)
│       ├── features/             # Product features (one folder each; see README there)
│       ├── styles/tokens.css     # Design tokens (light + dark)
│       └── lib/                  # Generated /api/v2 client, Query hooks, utilities
├── docs/                     # Roadmap, specs, sprints, ADRs, backlog; screenshots/ for this README
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## API Reference

There is one API, **`/api/v2`** (interactive docs at http://localhost:8000/api/v2/docs; the
spec is [EPIC-01 §6](docs/specs/EPIC-01-frontend.md#6-api-apiv2)). It requires a session (see
"Signing in locally"; sign-in endpoints in [EPIC-02 §8.2](docs/specs/EPIC-02-identity-tenancy.md#82-new-endpoints)),
and every operation declares the permission it needs. Its OpenAPI document
(`/api/v2/openapi.json`) is the source of the frontend's generated client. Outside it, the
backend serves only the health checks:

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health`, `/health/ready` | Liveness and readiness |

The unauthenticated **`/api/v1`** was removed in E2-12 (its paths answer 404); the frontend had
used only `/api/v2` since E1-10.

---

## Environment Variables

| Variable | Description | Default |
|---|---|---|
| `APP_ENV` | `development`, `test`, or anything else for a deployment (`production`, `staging`): deployments refuse the development-only settings below | `development` |
| `SECRET_KEY` | Signs the CSRF tokens and encrypts the Google/Microsoft sign-in cookie. Outside development/test it must be at least 32 bytes and not the template value (`openssl rand -hex 32`) | `change_me` |
| `CORS_ORIGINS` | The frontend's origins, comma-separated: CORS (with credentials) and the CSRF `Origin` check. Explicit origins only: a wildcard (`*`) or `null` is refused at start-up | `http://localhost:3000` (`.env.example` adds `http://localhost:8000`) |
| `SESSION_COOKIE_SECURE` | Secure session and CSRF cookies with the `__Host-` prefix; `false` only in development/test | on outside development/test |
| `SESSION_IDLE_TIMEOUT`, `SESSION_ABSOLUTE_TIMEOUT` | Session lifetimes (seconds or ISO 8601) | `PT8H`, `P7D` |
| `LOGIN_MAX_FAILURES_PER_EMAIL`, `LOGIN_MAX_ATTEMPTS_PER_IP`, `LOGIN_RATE_LIMIT_WINDOW` | Sign-in throttling (429 with `Retry-After`, never a lockout) | `5`, `30`, 15 min |
| `EMAIL_BACKEND` | `smtp` (sends through `SMTP_HOST:SMTP_PORT`) or `console` (logs the emails, links included; development and test only) | `console` (`smtp` with Mailpit in Compose) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_STARTTLS`, `EMAIL_FROM` | The mail server and the sender | `mailpit`, `1025` in Compose; `HireFlow AI <no-reply@hireflow.localhost>` |
| `FRONTEND_URL` | Where the links in emails point (`/accept-invite`, `/reset-password`) | `http://localhost:3000` |
| `INVITATION_TTL`, `PASSWORD_RESET_TTL` | How long an invitation and a reset link work | 7 days, 30 min |
| `PASSWORD_RESET_MAX_PER_EMAIL`, `PASSWORD_RESET_MAX_PER_IP`, `PASSWORD_RESET_RATE_LIMIT_WINDOW` | Reset requests (429 with `Retry-After`) | `3`, `10`, 1 h |
| `TOKEN_MAX_ATTEMPTS_PER_IP`, `TOKEN_RATE_LIMIT_WINDOW` | Invitation preview / accept and reset confirm, per IP | `20`, 15 min |
| `INVITATIONS_MAX_PER_AGENCY_PER_DAY` | Invitation emails (new and resent) an agency may send a day | `50` |
| `API_PUBLIC_URL` | The API as the browser reaches it; the Google/Microsoft redirect URIs are `{API_PUBLIC_URL}/api/v2/auth/oidc/{provider}/callback` (https outside development when a provider is set) | `http://localhost:8000` |
| `OIDC_GOOGLE_CLIENT_ID`, `OIDC_GOOGLE_CLIENT_SECRET` | Google sign-in ("Enable Google/Microsoft sign-in"); both or neither, empty hides it | empty |
| `OIDC_MICROSOFT_CLIENT_ID`, `OIDC_MICROSOFT_CLIENT_SECRET`, `OIDC_MICROSOFT_TENANT` | Microsoft sign-in, work and school accounts: `organizations` or one tenant's id or domain (`common` and `consumers` are refused) | empty, `organizations` |
| `OIDC_MAX_ATTEMPTS_PER_IP`, `OIDC_RATE_LIMIT_WINDOW` | Starts and callbacks of the Google/Microsoft flow per IP (each) | `30`, 15 min |
| `IDENTITY_PURGE_AFTER` | The daily `identity.purge_expired` deletes sessions and invitations this long after they ended | 30 days |
| `AI_PROVIDER` | `gemini` (Google Gemini) or `fake` (deterministic offline answers, no API key needed; for local dev and smoke tests) | `gemini` |
| `GEMINI_API_KEY` | Google Gemini API key. **Required** when `AI_PROVIDER=gemini` (start-up fails with a clear error without it); not needed with `AI_PROVIDER=fake` | — |
| `GEMINI_MODEL` | Gemini model for resumes: extraction, scoring and OCR of scanned PDFs (`gemini-2.5-flash` was shut down on 2026-12-01) | `gemini-3.5-flash-lite` |
| `GEMINI_JD_MODEL` | Gemini model that parses job descriptions | `gemini-3.5-flash-lite` |
| `GEMINI_AGENT_MODEL` | Gemini model for the rediscovery agent's calls: the brief, the search queries, the candidate assessments and the outreach draft | `gemini-3.5-flash-lite` |
| `GEMINI_EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | The embedding model and its output dimensions (128–3072) for talent search; changing either means re-embedding every profile | `gemini-embedding-2`, `768` |
| `AI_PRICES_USD_PER_MTOKEN` | What each model costs, in US dollars per million tokens, `[input, output]`, as JSON (e.g. `{"gemini-3.5-flash-lite": [0.30, 2.50]}`); it gives the agent runs' cost. A model missing from it costs 0 and is logged | Google's paid-tier prices of 2026-12-11 |
| `GEMINI_TIMEOUT_SECONDS` | Every Gemini request gives up after this long (then it is retried like any transient error) | `60` |
| `AI_PAID_TIER` | `true` only with a paid Gemini key: lets the operator command turn talent search and the agent on for an agency that is not a demo one (spec EPIC-06-08 §10.6) | `false` |
| `INDEX_BACKFILL_PEOPLE_PER_MINUTE` | How many People a minute the talent-search backfill and `reindex` queue for indexing (about one embedding request each); raise it with a paid key | `30` |
| `DATABASE_URL`, `SYNC_DATABASE_URL` | PostgreSQL URLs of the API (async) and the workers (sync), as `hireflow_app`; they refuse to start as a superuser, a `BYPASSRLS` role or a table owner. Built by `docker-compose.yml` | — |
| `MIGRATION_DATABASE_URL` | PostgreSQL URL as `hireflow_owner`, for Alembic and the operator commands (verify, `reset_stuck`, `storage_orphans`, `identity.cli`). Built by `docker-compose.yml` | — |
| `HIREFLOW_OWNER_PASSWORD`, `HIREFLOW_APP_PASSWORD` | Passwords of the two database roles (`make db-roles` sets them) | `hireflow_owner_secret`, `hireflow_app_secret` |
| `REDIS_URL` | Redis connection URL | `redis://redis:6379/0` |
| `MINIO_ENDPOINT` | MinIO host | `minio:9000` |
| `MAX_FILE_SIZE_MB` | Max PDF size | `10` |
| `MAX_FILES_PER_BATCH` | Max files per upload | `50` |
| `*_HOST_PORT` | Host ports for Postgres, Redis, MinIO API/console, backend, frontend, Flower, Mailpit web UI / SMTP | `5432`, `6379`, `9000`, `9001`, `8000`, `3000`, `5555`, `8025`, `1025` |

---

## What's next

Done since the original problem statement: authentication (server-side sessions, Google and
Microsoft sign-in, [ADR 0010](docs/adr/0010-server-side-sessions.md)), semantic search with
pgvector, duplicate detection (one Person per human), invitation emails, and a grounded agent
over the talent pool. Next, from the [roadmap](docs/roadmap.md) and the
[v1.0 plan](docs/specs/V1-features-and-access.md):

- [ ] **E7 · Defensible scores and privacy**: verified evidence on every score, integrity checks
  (hidden text, prompt injection), blind scoring, a reason for every rejection, retention and erasure
- [ ] **E6 part 2**: bulk import of an agency's existing database and a duplicate-person review queue
- [ ] **E12 · Deliver**: a client shortlist link with evidence and feedback, outcome emails
- [ ] **E10 · MCP server**: use HireFlow from Claude or ChatGPT, with a grounded "Ask" with citations
- [ ] **E11 · Commercial**: self-serve sign-up, billing, API keys and webhooks, one ATS connection
- [ ] **E5 · Hosting**: free first (laptop tunnel, Oracle Always Free VM), a paid VM with real data
