# Roadmap

**Product:** an AI hiring-intelligence layer for **recruitment agencies**. It turns every resume an agency has ever received into a searchable, explainable, reusable talent pool.

**Approach:** a modular monolith (see [ADR 0001](adr/0001-modular-monolith.md)). We build each layer properly before pitching to clients. Working process is described in [process.md](process.md).

**Tenancy model:** Agency → Clients → Campaigns. People live in the agency-wide talent pool, and each one can have Applications to many campaigns.

## Epics

Status values: ⬜ not started · 🟦 designing · 🟨 in progress · ✅ done

| # | Epic | Status | Core concepts | Spec |
|---|---|---|---|---|
| E0 | **Platform core**: modular restructure, Person/Application split, Postgres test infra, working CI | ✅ | DDD, testcontainers, data migrations | [spec](specs/EPIC-00-platform-core.md) |
| E1 | **Product design & frontend foundation (HireFlow AI)**: agency-model screen structure, design system (shadcn/ui, tokens, light/dark), TanStack Query, API client generated from OpenAPI, rebuild existing screens, Playwright | ✅ | Product/UX design, design systems, frontend architecture | [spec](specs/EPIC-01-frontend.md) |
| E2 | **Identity & tenancy**: Agency → Clients → users, roles, Postgres row-level security | ✅ | OAuth/OIDC, RBAC, multi-tenant isolation | [spec](specs/EPIC-02-identity-tenancy.md) |
| E3 | **AI gateway**: Gemini/Claude/OpenAI behind one interface, structured outputs, fallback, per-tenant cost logging | ⬜ | Provider abstraction, resilience, metering | — |
| E4 | **AI quality & observability**: golden-set evals, prompt regression in CI, tracing | ⬜ | LLM evals, Langfuse, OpenTelemetry | — |
| E5 | **Infrastructure & delivery**: free hosting first (laptop tunnel, Oracle Always Free VM), paid VM and GCP later | 🟨 | Running one Linux server, tunnels, multi-arch images, CI/CD, encrypted backups | [spec](specs/EPIC-05-infrastructure.md) |
| E6 | **Talent search**: pgvector, hybrid search (full-text + vectors, RRF), golden-set evals; reranking measured, not built. **Part 1 done** (Sprint 12, closed 2026-12-24: [search eval](evals/search-2026-12-23.md)). Part 2: bulk import of an agency's database and the duplicate-person review queue | 🟨 | Embeddings, retrieval quality | [spec](specs/EPIC-06-08-agentic-talent.md) (with E8) |
| E7 | **Defensible scores and privacy**: part 1, verified evidence on every score, integrity checks (hidden text, prompt injection), blind scoring, a person and a reason for every rejection, the decision log, blind review; **part 1 done** (Sprints 15–16, closed 2027-01-01: [scoring eval](evals/scoring-2027-01-01.md), [runbook](runbooks/scoring.md)). Part 2: retention and erasure, privacy requests, the audit log viewer, the trust page | 🟨 | Grounding, AI security, PII redaction, compliance | [part 1 spec](specs/EPIC-07-defensible-scores.md), [v1 plan](specs/V1-features-and-access.md) |
| E8 | **Agents with human-in-the-loop approval**: talent rediscovery (suggestions with quoted evidence, a person approves each), done in Sprints 13–14, closed 2026-12-29 ([agent eval](evals/agent-2026-12-29.md), [runbook](runbooks/agents.md)). A screening agent is a later use of the same runtime (spec §18), not scheduled | ✅ | LangGraph, checkpoints, grounding | [spec](specs/EPIC-06-08-agentic-talent.md) (with E6) |
| E9 | ~~"Ask your pipeline": RAG chat over candidates~~ Merged into E10: "Ask" is an MCP tool with citations, not a chat screen ([v1 plan §8](specs/V1-features-and-access.md#8-decisions-2026-12-22)) | — | — | — |
| E10 | **MCP server**: use the platform from Claude or ChatGPT, with OAuth 2.1 and per-tool scopes; grounded "Ask" with citations; notifications and the results dashboard | ⬜ | MCP, OAuth 2.1, RAG | [v1 plan](specs/V1-features-and-access.md) |
| E11 | **Commercial**: self-serve sign-up, Stripe billing, usage metering, support access, API keys and webhooks, one ATS connection | ⬜ | Webhooks, OAuth integrations | [v1 plan](specs/V1-features-and-access.md) |
| E12 | **Deliver**: the client shortlist link with evidence and client feedback, the "already submitted to this client" warning, outcome emails and consent to stay in the pool | ⬜ | Signed links, email, privacy | [v1 plan](specs/V1-features-and-access.md) |

Ordering notes:
- E1 follows E0 so that the generated API client targets the settled Person/Application API.
- E1 precedes E2 so that login and the agency/client switcher are built on the new design system.
- E5 follows E2 so that nothing is deployed publicly until authentication and tenant isolation exist.
- E6 and E8 come before E3 and E4 and take only the slices of them they need: the `google-genai` SDK, embeddings and token metering (E3), a golden-set harness and a trace table (E4). The [E6/E8 spec](specs/EPIC-06-08-agentic-talent.md) §2 lists what stays with E3 and E4.
- After E8 come E7 (it reuses E8's quote check and E6's chunks), E6 part 2, E12 and E10: together the **v1.0 demo** on a prospect's own data ([v1 plan](specs/V1-features-and-access.md), decided 2026-12-22). New features after v1.0 come from design partners. E7 part 2 holds the product items of E5's real-data gate, so no real candidate data before it.
- E5 must serve the frontend and the API under one registrable domain, preferably one origin with `/api` routed to the backend, so E2's `SameSite=Lax` session cookie works (E2 spec §4.1). Flower's and MinIO's default credentials must not ship (E2 spec §10, reviewed in E2-11: Flower's basic auth `FLOWER_USER` / `FLOWER_PASSWORD` is `admin` / `admin` and MinIO's root user `minioadmin`, both from `.env.example`), nor the template's database passwords (`POSTGRES_PASSWORD`, `HIREFLOW_OWNER_PASSWORD`, `HIREFLOW_APP_PASSWORD`) or Mailpit, which is for development only; Flower stays internal.

## Sprints

| Sprint | Dates | Goal | Status |
|---|---|---|---|
| [1](sprints/sprint-01.md) | 2026-10-13 (closed early) | Safety net & working CI: characterization tests on real Postgres, CI running on `master` | done |
| [2](sprints/sprint-02.md) | 2026-10-14 → 10-15 | Modules in place: modular layout with enforced boundaries; parse-jd and skill filter fixed | done |
| [3](sprints/sprint-03.md) | 2026-10-15 → 10-19 | People and applications side by side: expand, dual write, backfill, verify | done |
| [4](sprints/sprint-04.md) | 2026-10-19 (closed early) | Switch reads, contract, close E0 | done |
| [5](sprints/sprint-05.md) | 2026-11-17 (closed 11-18) | E1 foundation: design system & app shell, `/api/v2`, generated client, campaigns and the candidate table | done |
| [6](sprints/sprint-06.md) | 2026-11-18 (closed 11-19) | E1 hero flow end to end: uploads, review panel and Person profile, Home/Insights/Talent, Playwright E2E, old UI removed; close E1 | done |
| [7](sprints/sprint-07.md) | 2026-11-19 (closed 11-27) | E2 part 1: tenancy in the data, row-level security, sign-in core; backend dependency advisories; redesign (D1–D3) | done |
| [8](sprints/sprint-08.md) | 2026-11-27 (closed 11-30) | E2 part 2: roles and clients, invitations, Google/Microsoft sign-in, auth screens, `/api/v1` removed; close E2 | done |
| [9](sprints/sprint-09.md) | 2026-11-30 (closed 12-11) | Release check, locally: a production-like stack on one HTTPS origin, curated demo data in two agencies, the walkthrough and its fixes; the E5 spec | done |
| [10](sprints/sprint-10.md) | 2026-12-11 → 12-18 | E5 stages 1–2: the laptop demo works over a tunnel, and the Oracle VM serves HireFlow on a public HTTPS URL with nightly backups | in progress |
| 11 | 2026-12-18 → 12-25 | E5 stages 1–2, closed: real email, Google and Microsoft sign-in with real accounts, monitoring, a rebuild drill and launch check; the real-data gate ([spec §11](specs/EPIC-05-infrastructure.md#11-plan-sprints-1011)) | planned |
| 12 | 2026-12-11 (closed 12-24) | E6: the talent pool searchable by meaning on the Talent page, measured on a golden set ([spec §14](specs/EPIC-06-08-agentic-talent.md#14-plan)) | done |
| 13 | 2026-12-24 (closed 12-28) | E8 part 1: an agent run reaches suggestions with verified evidence, end to end in the API ([spec §14](specs/EPIC-06-08-agentic-talent.md#14-plan)) | done |
| 14 | 2026-12-28 (closed 12-29) | E8 part 2: recruiters approve suggestions on the campaign page and the people land in Sourced; close E6 part 1 and E8 ([spec §14](specs/EPIC-06-08-agentic-talent.md#14-plan)) | done |
| 15 | 2026-12-29 (closed 12-30) | E7 part 1: every new upload scored from verified verdicts on passages with no identity in them, and hidden text never reaches the model ([spec §15](specs/EPIC-07-defensible-scores.md#15-plan)) | done |
| 16 | 2026-12-30 (closed 2027-01-01) | E7 part 1: a recruiter reads the evidence and decides with a reason, owners read the decision log, blind review, the scoring eval; close E7 part 1 ([spec §15](specs/EPIC-07-defensible-scores.md#15-plan)) | done |
| 17 | 2027-01-29 → 02-05 | E7 part 2: retention, erasure, privacy requests, the audit log viewer and the trust page ([v1 plan §7](specs/V1-features-and-access.md#7-phases)) | planned |
| 18 | 2027-02-05 → 02-12 | E6 part 2: a prospect's database imported and deduplicated, 10,000 resumes measured ([v1 plan §7](specs/V1-features-and-access.md#7-phases)) | planned |
| 19 | 2027-02-12 → 02-19 | E12: a shortlist the client opens and answers ([v1 plan §7](specs/V1-features-and-access.md#7-phases)) | planned |
| 20 | 2027-02-19 → 02-26 | E10: the MCP server; the v1.0 demo ([v1 plan §1](specs/V1-features-and-access.md#1-the-finish-line)) | planned |

Sprints 12–16 (E6 part 1, E8 and E7 part 1) ran ahead of their planned dates, alongside Sprints 10–11 (E5), which stay open. E7 part 1 took two sprints, not the one the plan gave it (spec §15), so each later sprint moves by one week; the dates of Sprints 17–20 are the plan of 2026-12-22 moved so.

Open follow-ups (bugs, upgrades, small debts) that no sprint has taken yet: [backlog.md](backlog.md).

## Out of scope for now

The workflow breadth described in the [PRD](../HireFlow_AI_PRD.md) (candidate portal, video screens, scheduling, offers, e-sign) is out of scope. We revisit it only if a real client asks, and we prefer integrating existing tools (e.g. Cal.com) over building these ourselves.
