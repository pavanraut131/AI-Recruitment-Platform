.PHONY: up down build logs migrate shell-backend shell-frontend test lint setup

# ── Docker Compose ───────────────────────────────────────────
up:
	docker compose up --build -d

down:
	docker compose down

build:
	docker compose build

logs:
	docker compose logs -f

restart:
	docker compose restart

# ── Database ─────────────────────────────────────────────────
migrate-gen:
	docker compose exec backend alembic revision --autogenerate -m "$(msg)"

# Alembic connects as hireflow_owner (MIGRATION_DATABASE_URL, built by docker-compose.yml).
migrate-up:
	docker compose exec backend alembic upgrade head

migrate-down:
	docker compose exec backend alembic downgrade -1

# The row-level-security roles (EPIC-02 spec §7.2): creates hireflow_owner and hireflow_app if
# missing, resets their attributes and passwords, and hands the schema and every existing table
# to hireflow_owner. A new volume gets this from the init script; run it once on a volume
# created before E2-04 (then `make migrate-up` and restart). Idempotent; changes no data.
# Runbook: docs/runbooks/tenancy-rls.md.
.PHONY: db-roles
# (MSYS_NO_PATHCONV: Git Bash on Windows would rewrite the container path into a Windows one.)
db-roles:
	docker compose up -d --wait postgres
	MSYS_NO_PATHCONV=1 docker compose exec -T postgres bash /docker-entrypoint-initdb.d/10-roles.sh

# ── Seed data (dev only; refuses when APP_ENV=production) ────
# Fake campaigns and processed resumes, run through the pipeline's matching and scoring
# services (People + Applications), plus backend/seed-manifest.json (expected results; check
# with `make verify`). Refuses if applications exist; `make seed SEED_FLAGS=--reset` deletes
# campaigns, resumes, applications and people first. Override sizes with e.g.
# `make seed SEED_ARGS="--people 100 --campaigns 4"`.
.PHONY: seed
SEED_ARGS ?= --people 800 --campaigns 15 --seed 42
SEED_FLAGS ?=
seed:
	docker compose exec -T backend python -m app.devtools.seed $(SEED_ARGS) $(SEED_FLAGS)

# ── Demo data (sprint 9, R2; README "Demo data"; refuses when APP_ENV=production) ──
# Two agencies with clients, campaigns, a client-limited recruiter, a pending invitation and 40
# fictional candidates whose generated PDF resumes are uploaded through the API and processed by
# the workers, then staged with notes (python -m app.devtools.seed_demo). DEMO_FLAGS: --if-empty
# (the default: nothing to do if it is loaded), --reset (delete it and load it again), or empty
# (refuse if it is loaded). demo-data: the dev stack; release-demo: the release stack.
.PHONY: demo-data release-demo
DEMO_FLAGS ?= --if-empty
demo-data:
	docker compose exec -T backend python -m app.devtools.seed_demo $(DEMO_FLAGS)

release-demo:
	bash scripts/release.sh demo $(DEMO_FLAGS)

# ── Search evaluation (E6-05; spec EPIC-06-08 §11.3; README "Search evaluation") ──
# Loads the golden set (144 fictional People in the "golden" agency) through the API and the
# workers if it is not there, then scores 40 queries for word, vector and hybrid search
# (recall@10, MRR, nDCG@10). EVAL_PROVIDER is the provider the stack must run (refused
# otherwise): fake (deterministic, no key) or gemini (the owner's key; results go to docs/evals/).
# The full report: backend/eval-search-$(EVAL_PROVIDER).json (gitignored).
.PHONY: eval-search
EVAL_PROVIDER ?= fake
eval-search:
	docker compose exec -T backend python -m app.devtools.golden_talent --if-empty --expect-provider $(EVAL_PROVIDER)
	docker compose exec -T backend python -m app.devtools.eval_search --expect-provider $(EVAL_PROVIDER) --json /app/eval-search-$(EVAL_PROVIDER).json

# ── Agent evaluation (E8-08; spec EPIC-06-08 §11.3; docs/evals/README.md) ──
# Runs the rediscovery agent on the golden set's ten briefs and ten injection twins and reports
# recall, verdict accuracy, quote validity, protected requirements, injection and cost. With
# EVAL_PROVIDER=gemini it uses the owner's key (about 110 requests with the defaults; fewer with
# AGENT_EVAL_FLAGS="--briefs b01,b05 --twins 4"). The numbers: backend/eval-agent-*.json (gitignored).
.PHONY: eval-agent
AGENT_EVAL_FLAGS ?=
eval-agent:
	docker compose exec -T backend python -m app.devtools.golden_talent --if-empty --expect-provider $(EVAL_PROVIDER)
	docker compose exec -T backend python -m app.devtools.eval_agent --expect-provider $(EVAL_PROVIDER) --json /app/eval-agent-$(EVAL_PROVIDER).json $(AGENT_EVAL_FLAGS)

# ── Scoring evaluation (E7-09; spec EPIC-07 §11; docs/evals/README.md) ──
# Scores the golden People of three briefs through the upload's scoring flow, in the backend
# container (no database, no worker), and checks 35 integrity twins. Reports ranking, verdict
# accuracy, quote validity, protected requirements, identity in passages, cost and other weights.
# With EVAL_PROVIDER=gemini it uses the owner's key: about 120 requests with the defaults (fewer
# with SCORING_EVAL_FLAGS="--briefs b07 --people 10"). The numbers: backend/eval-scoring-*.json.
.PHONY: eval-scoring
SCORING_EVAL_FLAGS ?=
eval-scoring:
	docker compose exec -T backend python -m app.devtools.eval_scoring --expect-provider $(EVAL_PROVIDER) --json /app/eval-scoring-$(EVAL_PROVIDER).json $(SCORING_EVAL_FLAGS)

# Cross-module consistency of People, Applications and resumes (spec §6.3), against the seed
# manifest; and stored PDFs that no resume refers to any more (add `--delete` to remove them).
.PHONY: verify storage-orphans
verify:
	docker compose exec -T backend python -m app.modules.ingestion.verify_people_applications --manifest /app/seed-manifest.json

storage-orphans:
	docker compose exec -T backend python -m app.devtools.storage_orphans

# ── Shell access ─────────────────────────────────────────────
shell-backend:
	docker compose exec backend bash

shell-db:
	docker compose exec postgres psql -U resumeai -d resumeai

# ── Backend quality & tests (run on the host via uv) ─────────
# `uv run` syncs backend/.venv from uv.lock (incl. the dev group) before each command.
# Override the uv command if it isn't on PATH, e.g. `make lint UV="python -m uv"`.
.PHONY: lint format typecheck test
UV ?= uv
BACKEND_RUN = $(UV) run --directory backend

lint:
	$(BACKEND_RUN) ruff check .
	$(BACKEND_RUN) ruff format --check .
	$(BACKEND_RUN) lint-imports

format:
	$(BACKEND_RUN) ruff check --fix .
	$(BACKEND_RUN) ruff format .

typecheck:
	$(BACKEND_RUN) mypy app

test:
	$(BACKEND_RUN) pytest -v

# The full suite, then CI's coverage gate: app/modules/ must stay >= COVERAGE_MIN % (the whole
# app's coverage is printed by pytest; only the modules are gated, spec EPIC-00 §8).
.PHONY: coverage
COVERAGE_MIN ?= 80
coverage:
	$(BACKEND_RUN) pytest
	$(BACKEND_RUN) coverage report --include='app/modules/*' --skip-covered --fail-under=$(COVERAGE_MIN)

# ── Frontend ─────────────────────────────────────────────────
# The generated /api/v2 client (E1-03, ADR 0006): export the v2 OpenAPI document without a
# server (no database, Redis or AI key) and regenerate the TypeScript types from it. Commit
# both files; CI runs the same two steps and fails if they differ from what is committed.
.PHONY: api-client
api-client:
	$(BACKEND_RUN) python -m app.devtools.export_openapi
	cd frontend && npm run api:generate

frontend-install:
	cd frontend && npm install

frontend-dev:
	cd frontend && npm run dev

# ── End-to-end tests (Playwright + axe, EPIC-01 §9) ─────────
# An isolated Compose project (hireflow-e2e: its own containers, volumes and ports 13000/18000,
# configured from .env.example with AI_PROVIDER=fake) next to the dev stack, never touching it.
# `make e2e` starts it, migrates, seeds, runs the suite and removes it; E2E_KEEP=1 keeps it up
# (then `make e2e-test` to re-run, `make e2e-down` to remove). Playwright args: E2E_ARGS="--headed".
# Needs Node and Chromium on the host once: cd frontend && npm ci && npx playwright install chromium
.PHONY: e2e e2e-up e2e-test e2e-down
E2E_ARGS ?=
e2e:
	bash scripts/e2e.sh run $(E2E_ARGS)

e2e-up:
	bash scripts/e2e.sh up

e2e-test:
	bash scripts/e2e.sh test $(E2E_ARGS)

e2e-down:
	bash scripts/e2e.sh down

# ── Release check (sprint 9, R1; README "Release check") ────
# HireFlow AI under production settings on https://hireflow.localhost: its own Compose project
# (hireflow-release: own containers, volumes and ports; it never touches the dev stack or reads
# .env), APP_ENV=staging, Caddy with its local CA in front (/api/* to the backend, the rest to the
# Next.js production build), and secrets generated into .env.release (gitignored) on the first
# release-up. release-up builds, starts, migrates (as hireflow_owner) and seeds the sign-in
# accounts; release-check proves it behaves like production (scripts/release-check.sh, Playwright
# included); release-down stops it (data kept); release-reset deletes its data (keeps Caddy's CA
# and .env.release); release-purge deletes everything of it. Flower: RELEASE_PROFILES=tools.
# Plain bash, so `bash scripts/release.sh up` etc. work without make (Git Bash on Windows).
.PHONY: release-up release-down release-reset release-purge release-check release-stats release-logs release-ca release-walkthrough release-lighthouse
release-up:
	bash scripts/release.sh up

release-down:
	bash scripts/release.sh down

release-reset:
	bash scripts/release.sh reset

release-purge:
	bash scripts/release.sh purge

release-check:
	bash scripts/release.sh check

# The release walkthrough (docs/release/walkthrough.md): every screen and role in Chromium, with
# screenshots in frontend/walkthrough-results/ (needs the demo data); Lighthouse on three pages.
release-walkthrough:
	bash scripts/release.sh walkthrough

release-lighthouse:
	bash scripts/release.sh lighthouse

release-stats:
	bash scripts/release.sh stats

release-logs:
	bash scripts/release.sh logs

# Caddy's root certificate as hireflow-release-root.crt, to trust by hand (installs nothing).
release-ca:
	bash scripts/release.sh ca

# ── Cleanup ──────────────────────────────────────────────────
clean:
	docker compose down -v --remove-orphans
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete 2>/dev/null || true

# ── Quick start ──────────────────────────────────────────────
# `--wait` blocks until every service with a healthcheck is healthy
# (and the rest are running), failing if any becomes unhealthy.
setup:
	$(MAKE) db-roles
	docker compose up --build -d --wait
	$(MAKE) migrate-up
	$(MAKE) seed SEED_FLAGS=--if-empty
	@echo ""
	@echo "✅ HireFlow AI is ready! (ports below are the defaults; see .env)"
	@echo "   Frontend:  http://localhost:3000"
	@echo "   API Docs:  http://localhost:8000/docs"
	@echo "   Flower:    http://localhost:5555"
	@echo "   MinIO:     http://localhost:9001"
