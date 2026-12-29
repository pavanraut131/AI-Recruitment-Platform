# Runbook · The talent-pool agent (EPIC-06/08, E8-08)

How to operate the rediscovery agent, which searches an agency's talent pool for a campaign and suggests people for a recruiter to approve or skip. Spec: [EPIC-06-08](../specs/EPIC-06-08-agentic-talent.md) (§7 the agent, §10 security and retention, §11 evaluation, §13 rollout). Decisions: [ADR 0013](../adr/0013-hybrid-search-in-postgres-with-pgvector.md) (search) and [ADR 0014](../adr/0014-langgraph-agent-runtime-with-postgres-checkpointer.md) (the runtime). Code: `backend/app/modules/agents/` (the docstrings of `rediscovery.py`, `tasks.py` and `service.py` hold the details).

**Contents:** [1. What runs where](#1-what-runs-where) · [2. Enabling it for an agency](#2-enabling-it-for-an-agency) · [3. The kill switch](#3-the-kill-switch) · [4. A stuck or failed run](#4-a-stuck-or-failed-run) · [5. Re-indexing after a model change](#5-re-indexing-after-a-model-change) · [6. Reading a run's trace and cost](#6-reading-a-runs-trace-and-cost) · [7. Retention](#7-retention) · [8. Logs](#8-logs)

## 1. What runs where

| Piece | Where | Notes |
|---|---|---|
| The API (`/api/v2/campaigns/{id}/agent-runs`, `/agent-runs/{id}`) | `backend` | Starting a run needs `talent:source` and the agency's `talent_rediscovery` flag. Reading, deciding and stopping don't need the flag, so turning it off never strands a run |
| The run itself | `worker_agent`, queue `agent_queue` (`WORKER_AGENT_CONCURRENCY`, default 1) | Its own worker, so a run never waits behind resume processing |
| Scoring the people a recruiter approves | `worker_ai` | Like any upload |
| Daily sweeps | `celery_beat`, then `worker_agent` | 04:07 UTC `agents.expire_runs`, 04:27 `agents.delete_unneeded_threads`, 04:47 `agents.purge_old_runs` |
| Search index (chunks and vectors) | `worker_ai` (`ingestion.index_person`) | Needs `semantic_search`; see section 5 |

**Settings** (`.env`; restart the containers that read them, see the commands below):

| Setting | Default | What it does |
|---|---|---|
| `AGENTS_ENABLED` | `true` | The global kill switch (section 3) |
| `AGENT_RUNS_PER_AGENCY_PER_DAY` | 20 | Runs an agency may start per UTC day (429 beyond) |
| `AGENT_MAX_RUNNING_PER_AGENCY` | 2 | Runs of one agency executing at once; the rest wait `queued` |
| `AGENT_APPROVAL_DAYS` | 14 | How long a run waits for decisions before it expires |
| `AGENT_FAILED_THREAD_DAYS` | 7 | How long a failed run's checkpoints are kept |
| `AGENT_RETENTION_DAYS` | 365 (at least 183) | When finished runs and their records are purged |
| `GEMINI_AGENT_MODEL` | `gemini-3.5-flash-lite` | The model for every agent call |
| `AI_PRICES_USD_PER_MTOKEN` | see `config.py` | Prices per model, used for `cost_usd` (JSON in `.env`) |
| `CHECKPOINT_ENCRYPTION_KEY` | dev only | Encrypts checkpoints. Changing it makes in-progress runs unreadable: let them finish first |
| `AI_PAID_TIER` | `false` | Must be `true` to enable either feature for a real (non-demo) agency (section 2) |

```bash
docker compose up -d backend worker_agent worker_ai celery_beat   # after editing .env
```

## 2. Enabling it for an agency

1. **Check the AI provider's terms.** The search and the agent send profile text (never names, contacts or links) to the provider. Gemini's free tier may use what it receives and is not allowed for EEA, Swiss or UK users. For any real agency, use a paid key and set `AI_PAID_TIER=true` (spec §10.6). Without it, the command below refuses for every agency that `seed_demo` didn't create.
2. **Turn on search first,** which queues the agency's backfill (a few people a minute, `INDEX_BACKFILL_PEOPLE_PER_MINUTE`):

   ```bash
   docker compose exec backend python -m app.modules.identity.cli features --agency <slug> --enable semantic_search
   ```

3. **Wait until the pool is indexed.** `ingestion.check_unindexed` logs `unindexed_people` daily for agencies with gaps. To count now (`--dry-run` only counts the missing people):

   ```bash
   docker compose exec backend python -m app.modules.ingestion.reindex --agency <slug> --only-missing --dry-run
   ```

4. **Turn on the agent:**

   ```bash
   docker compose exec backend python -m app.modules.identity.cli features --agency <slug> --enable talent_rediscovery
   ```

   The campaign page shows the **Talent pool** tab. Owners, admins and recruiters (`talent:source`, limited to their clients) can start runs and decide; viewers can only read. Every flag change is audited (`agency.features_changed`).

5. **Tell the agency what it is** (EU AI Act Art. 26). The tab's explainer says what the agent does, what is sent and that a person decides. As deployers, agencies must assign people to oversee it, keep its logs for six months (we keep them 12) and inform the people it is used on.

## 3. The kill switch

| To stop | Do | Effect |
|---|---|---|
| **Every new run, everywhere** | `AGENTS_ENABLED=false` in `.env`, then `docker compose up -d backend` | `POST …/agent-runs` answers 503. Runs already running finish, and decisions on waiting runs still apply |
| **One agency** | `cli features --agency <slug> --disable talent_rediscovery` | Takes effect at once. Starting answers 404 and the tab is hidden; Home stops listing its suggestions. Existing runs can still be read, decided and stopped through the API |
| **One run** | The tab's **Stop search**, or `POST /api/v2/agent-runs/{id}/cancel` as a member with `talent:source` | A waiting run ends at once (undecided suggestions cancelled, checkpoints deleted). A running one stops at its next step |
| **Everything the agent does, at once** | `docker compose stop worker_agent` | Queued and running runs wait until it starts again, then continue from their last checkpoint. Use this only if a run is doing harm, since it also stops applying approvals |

Turn the switch back on in reverse. Nothing needs cleaning up afterwards.

## 4. A stuck or failed run

Find the run first (as the superuser, `make shell-db`; the app role only sees one agency):

```sql
SELECT r.id, a.slug, r.status, r.step, r.error_code, r.error_detail, r.retry_at,
       r.created_at, r.started_at, r.finished_at, r.candidates_checked, r.model_calls
FROM agent_runs r JOIN agencies a ON a.id = r.agency_id
WHERE r.status NOT IN ('completed', 'cancelled', 'expired')
ORDER BY r.created_at DESC LIMIT 20;
```

| What you see | Why | What to do |
|---|---|---|
| `queued` for minutes | The agency already runs `AGENT_MAX_RUNNING_PER_AGENCY` runs, or `worker_agent` is down | `docker compose ps worker_agent`; its logs show `agent_run_started`. A queued run's task looks again every 15 s |
| `waiting_quota` | The provider's quota is used up. The run continues by itself at `retry_at` (at most 15 minutes away) | Nothing. If it repeats every day, the free tier's daily allowance is too small: move to the paid key |
| `running` for a long time | A slow provider, or the worker died mid-run | The soft time limit (10 min) continues the run once in a new task (`agent_run_continues`), then fails it with `timeout`. A dead worker's message is delivered again after the visibility timeout (52 min) and continues from the last checkpoint (`agent_run_continues_after_crash`) |
| `awaiting_approval` for days | No one has decided | Nothing: it expires after `AGENT_APPROVAL_DAYS` (`agent_run_expired`). Home lists it for people who can decide it |
| `applying` for minutes | Approvals are being copied into the campaign | Check `worker_agent`'s logs. The step is safe to repeat after a crash |
| `failed`, `error_code` `provider` | The model kept answering invalidly, or the provider errored after 3 attempts | Look at the steps (section 6). **Try again** on the tab starts a new run. The failed run's checkpoints are kept `AGENT_FAILED_THREAD_DAYS` |
| `failed`, `budget_exceeded` | More than 40 model calls or 150,000 tokens. The suggestions are discarded, since they aren't trusted | A loop or a very long brief: read the steps before trying again |
| `failed`, `internal` | A bug | The traceback is in `worker_agent`'s logs at the run's time (`agent_run_failed`) |

Never edit a run's `status` by hand: the checkpoint and the row would disagree. Stop it (section 3) and start a new one.

## 5. Re-indexing after a model change

**A new embedding model** (`GEMINI_EMBEDDING_MODEL`):
1. It must give vectors of `EMBEDDING_DIMENSIONS` (768), or `reindex` refuses. A different size needs a migration of the vector column, which is a new ticket.
2. Measure it first on the golden set: `make eval-search EVAL_PROVIDER=gemini` with the new model. Compare recall@10 with [docs/evals](../evals/README.md) (the bar: ≥ 0.9 overall, ≥ 0.8 on paraphrases).
3. Change the setting, restart `backend`, `worker_ai` and `worker_agent`, then re-index the people still on the old model:

   ```bash
   docker compose exec backend python -m app.modules.ingestion.reindex --model <old-model>@768
   ```

4. While it runs, search and the agent only find the people already re-indexed (each chunk records its model). Disable `talent_rediscovery` for large agencies until it finishes, or tell them.

**A new agent model** (`GEMINI_AGENT_MODEL`):
1. Run the prompt check and the evaluation on the golden set, and commit both reports under `docs/evals/`:

   ```bash
   docker compose exec backend python -m app.devtools.check_agent_prompts --expect-provider gemini --out agent-prompts.md
   make eval-agent EVAL_PROVIDER=gemini AGENT_EVAL_FLAGS="--out eval-agent.md"
   ```

2. Add its prices to `AI_PRICES_USD_PER_MTOKEN`, or its runs cost 0 (logged as `ai_price_unknown`).
3. Change the setting and restart `worker_agent`. Runs already started finish on the old model, and each run records its models and prompt versions.

## 6. Reading a run's trace and cost

Every node attempt writes an `agent_steps` row: the node, attempt, status, duration, model, prompt version, tokens, cost and a small `detail` (counts only, never text). The run holds the totals. For one run:

```sql
SELECT seq, node, attempt, status, duration_ms, model, prompt_version,
       input_tokens, output_tokens, cost_usd, detail
FROM agent_steps WHERE run_id = '<run id>' ORDER BY seq;
```

What to look for:
- `check_each` details hold `quotes`, `valid` and `dropped`. Many dropped quotes mean the model is inventing evidence.
- An `error` status with `detail.error` names a candidate who was dropped.
- `retrieve` details give `people` and `shortlist`.

The team sees the same totals in `GET /api/v2/agent-runs/{id}`. **Cost per agency per month** is one query:

```sql
SELECT a.slug, date_trunc('month', r.created_at) AS month, count(*) AS runs,
       sum(r.model_calls) AS calls, sum(r.input_tokens) AS tokens_in,
       sum(r.output_tokens) AS tokens_out, sum(r.cost_usd) AS usd
FROM agent_runs r JOIN agencies a ON a.id = r.agency_id
GROUP BY 1, 2 ORDER BY 2 DESC, usd DESC;
```

Indexing's embedding tokens are counted per agency per day in `ai_usage_daily`. The prices are the paid tier's: on the free tier, the dollars show what the runs would cost.

The decisions are the record of human oversight (who, when, whether they opened the evidence). They are append-only:

```sql
SELECT d.seq, d.decision, d.evidence_opened, d.decided_by_user_id, d.decided_at
FROM agent_decisions d WHERE d.run_id = '<run id>' ORDER BY d.seq;
```

## 7. Retention

| What | Kept | By |
|---|---|---|
| Checkpoints of a completed, cancelled or expired run | Until it ends | The run's ending; `agents.delete_unneeded_threads` catches any left behind |
| Checkpoints of a failed run | `AGENT_FAILED_THREAD_DAYS` (7) after it failed | `agents.delete_unneeded_threads` |
| Checkpoints with no run (a run deleted by a devtool, E8-01's toy graph) | Until the next sweep | `agents.delete_unneeded_threads` |
| `agent_runs` and their suggestions, decisions and steps | `AGENT_RETENTION_DAYS` (365) after the run ended | `agents.purge_old_runs` |
| A sourced application and its resume copy | Like any application | Deleting the application or the campaign |

After a purge, a sourced application keeps its `sourced_by_run_id`, which then names a deleted run (nothing reads it). Erasing a Person (E7) must also delete their `agent_suggestions`, because no foreign key crosses modules.

To run a sweep now (it is safe to repeat): `docker compose exec worker_agent celery -A app.platform.celery_app call agents.delete_unneeded_threads` (or `agents.purge_old_runs`). Each logs what it deleted per agency.

## 8. Logs

Structured lines with `run_id` and the agency; never a name, a quote or a query's text.
- **A run's life:** `agent_run_started`, `agent_run_waiting_quota`, `agent_run_continues`, `agent_run_continues_after_crash`, `agent_run_completed`, `agent_run_cancel_requested`, `agent_run_cancelled`, `agent_run_failed`, `agent_run_expired`.
- **Decisions:** `agent_decisions_recorded`.
- **The sweeps:** `agent_runs_expired`, `agent_threads_deleted`, `agent_runs_purged`.
- **Prices:** `ai_price_unknown` (a model missing from the price table).
- **Events:** `agent_event_not_published` (the live update was lost; the tab's polling catches up).
