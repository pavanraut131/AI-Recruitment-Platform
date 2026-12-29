# 0014 · LangGraph as the agent runtime, with its Postgres checkpointer under our row-level security
**Status:** accepted (E8-08, 2026-12-29)  ·  **Date:** 2026-12-11

## Context
E8's first agent, talent rediscovery ([spec §7](../specs/EPIC-06-08-agentic-talent.md#7-the-rediscovery-agent-e8)), reads a campaign's brief, searches the talent pool in up to three rounds, checks up to fifteen candidates in parallel against the must-haves with quoted evidence, drafts a message, and then **waits for a person to approve each suggestion: for minutes or for days**. Approval resumes it, a few decisions at a time, until every suggestion is decided. Later agents (screening, "Ask your pipeline") need the same shape.

The forces:
- **Durable pauses.** A run must survive deploys, worker restarts and days of waiting, and resume exactly where it stopped without paying for finished model calls again.
- **The stack:** sync Celery workers (prefork, no event loop), SQLAlchemy with asyncpg in the API, Postgres with row-level security and a transaction-local tenant setting ([ADR 0009](0009-tenant-isolation-row-level-security.md)), one VM ([ADR 0011](0011-hosting-on-one-vm-with-compose.md)).
- **Our `ai` module** is the only place that calls a model: it has a deterministic fake provider that CI depends on, maps provider errors, and is enforced by import-linter.
- **The owner wants to learn agent engineering** with tools the industry uses, and needs it to stay operable by one person.

## Decision
- **LangGraph** (`langgraph` 1.x, MIT, the open-source library only; no LangGraph or LangSmith server) for the agent's graph: `StateGraph`, conditional edges with loop limits, `Send` for the per-candidate fan-out, `interrupt()` and `Command(resume=…)` for approval, `RetryPolicy` per node, `durability="sync"`.
- **No LangChain.** Nodes are plain functions that call our `ai` service's typed methods. `langchain-core` is installed as LangGraph's dependency; an import-linter contract keeps it unimported, and `langgraph` itself is imported only by `app.modules.agents`.
- **The official `PostgresSaver`** (`langgraph-checkpoint-postgres`, psycopg 3), sync, with **one dedicated psycopg connection per Celery task** (never pooled): autocommit, `dict_row`, and a **session-level** `app.agency_id` set when it opens. Because the connection dies with the task, the setting cannot leak; it is the one reasoned exception to the "no session-level settings" rule.
- **Its tables live in `public`, created by Alembic** (mirroring the library's migrations, with its bookkeeping table filled so `setup()` is a no-op). A test fails when a library upgrade adds a migration.
- **Tenant isolation of checkpoints:** thread ids are `{agency_id}:{run_id}`, and each checkpoint table gets a generated `agency_id` column from that prefix, so the standard RLS policy and the catalogue check apply unchanged.
- **Checkpoints hold control flow, not facts.** Nodes write what users see (brief, suggestions, evidence, decisions, traces) to our own `agent_*` tables; the API never reads checkpoints, and they are deleted when a run ends. They are encrypted (`EncryptedSerializer`) with strict msgpack deserialisation.
- **Runs execute on their own queue** (`agent_queue`, a `worker_agent` service), so a run never delays resume processing.
- **Side effects after approval are plain code**, idempotent, outside the model's reach.

## Alternatives considered
- **Plain Celery chains with a state table.** No new dependency, and our team already knows Celery. But we would hand-build what the graph gives: resumable steps, a fan-out with a join, per-step retries, loop limits, and the resume-after-approval semantics, and an E9 chat agent would need it all again. As learning, it teaches less of what agent frameworks share.
- **DBOS Transact** (MIT; durable workflows stored in Postgres, `recv` waits up to a week for an approval). The closest fit to a Postgres-only stack, but it replaces Celery for these flows and has its own psycopg connections and schema; less material to learn agent patterns from. The best alternative if LangGraph disappoints.
- **Temporal.** Excellent durability, but it needs a Temporal server cluster: too much to run on the free VM.
- **Pydantic AI.** Good typed agents; durable human-in-the-loop waits rely on Temporal, DBOS or similar integrations, so it doesn't remove the runtime question.
- **LlamaIndex Workflows.** Human-in-the-loop events exist; durable resume after a restart is less documented.
- **A custom SQLAlchemy/asyncpg checkpointer.** One database driver instead of two, but the saver interface keeps growing (blob versions, pending sends, delta channels, allowlists), and no maintained one exists.
- **`AsyncPostgresSaver` with `asyncio.run` per task.** It binds to the event loop it is created in, which a sync prefork worker would recreate per task; sync is simpler and matches the workers.
- **A pooled checkpointer connection with a reset hook.** One mistake in the hook and a connection carries one agency's setting into another's task. A connection per task removes the failure mode.
- **A separate `langgraph` schema.** Cleaner names, but the owner role can't create schemas, the library has no schema option in Python, and the RLS catalogue check covers `public` only.

## Consequences
- **Easier:** durable pauses and resumes, parallel checks with partial-failure semantics, retries, and a graph the owner can draw. The fake provider runs the whole graph in CI. The next agents reuse the runtime, tables and rules.
- **Harder:** two Postgres drivers (asyncpg and psycopg 3); a fast-moving dependency (three minor releases in a week in December 2026, a new JSON dependency with a fixed maintenance window); checkpoint format and migrations owned by someone else; LangGraph's semantics to learn (a resumed node re-runs from its start, a failed branch discards its whole superstep).
- **Watch:**
  - deserialisation advisories in the checkpointer (three since 2025): keep minimum versions and strict mode;
  - the migration-count guard on every upgrade;
  - that every task path closes its checkpointer connection;
  - the checkpoint tables' size and the deletion of finished threads;
  - LangSmith tracing stays off (`LANGSMITH_TRACING` unset): nothing leaves the stack through LangChain's tooling.

## E8-01 findings (2026-12-24)
The toy graph proved the assumptions with `langgraph` 1.3.6 and `langgraph-checkpoint-postgres` 3.3.0:
- the saver's inserts name their columns, so the generated `agency_id` works;
- the standard tenant policy isolates threads, through the saver itself;
- an interrupt answered from another Celery task resumes the run;
- a worker killed between steps continues without repeating finished steps;
- Alembic owns the tables, and `setup()` finds nothing to do.

Two things the decision did not foresee:
- **Encryption covers blobs and writes, not everything.** The saver stores primitive channel values (strings, numbers, booleans, `None`) inline in the `checkpoints` row's JSON, unencrypted. "Checkpoints hold control flow, not facts" is therefore also what keeps facts out of the clear: state keeps them out of primitive top-level keys.
- **The library's `EncryptedSerializer` reads unencrypted values as plain msgpack.** Ours refuses them. The cipher is AES-256-GCM on `cryptography` (no pycryptodome), keyed by `CHECKPOINT_ENCRYPTION_KEY`.

Details: the spec's E8-01 notes ([EPIC-06-08 §14](../specs/EPIC-06-08-agentic-talent.md#e8-01--langgraph-runtime-under-rls)).

## Implementation notes (E8-02 to E8-08)
- **The graph** (`app/modules/agents/rediscovery.py`):
  - `understand → plan_search → retrieve → evaluate` loops up to 3 rounds, then `check_each` fans out with `Send` to at most 15 candidates, 4 at a time.
  - Then `select → draft → wait ⇄ apply`. `wait` interrupts, and each batch of decisions resumes it from another Celery task.
  - The model calls go through the `ai` service's typed methods (four prompts, versioned). LangChain is not imported.
- **Checkpoints hold ids and scores only;** brief, queries, suggestions, evidence, decisions and steps are rows in `agent_*` tables under RLS. `agent_decisions` is append-only by grant. The API never reads a checkpoint.
- **Every node attempt writes an `agent_steps` row** with tokens, model, prompt version and cost; the run keeps the totals. That is the trace, the cost record and the AI Act log (Art. 12), with no tracing service. Per-agency cost is one query ([runbook](../runbooks/agents.md#6-reading-a-runs-trace-and-cost)).
- **Budgets and failure:** 40 model calls and 150,000 tokens per run, then the run fails (`budget_exceeded`) and its suggestions are discarded. A quota error parks the run (`waiting_quota`) and its task is requeued with the provider's delay. The soft time limit continues the run once from its checkpoint. A worker that dies mid-run continues from the last step on redelivery, and finished model calls are not paid for again.
- **Side effects are plain code after a person's approval:** a copy of the Person's resume in the campaign and an application in `sourced`, scored like an upload. Each step is safe to repeat after a crash (E8-05 found and fixed a resume path that skipped `apply`).
- **Retention (E8-08):**
  - a run's checkpoints are deleted when it ends, a failed run's after 7 days;
  - `agents.delete_unneeded_threads` sweeps whatever is left daily;
  - `agents.purge_old_runs` deletes finished runs and their records after `AGENT_RETENTION_DAYS` (365, at least 183 for the AI Act's six months).
- **Evaluated (E8-08):** `app.devtools.eval_agent` runs the graph on ten golden briefs and ten injection twins. It measures recall, verdict accuracy against known facts, quote validity, protected requirements, injection and cost. CI runs it on the fake provider; the owner's real-model runs are in [docs/evals](../evals/README.md).
- **The dependency held up:** `langgraph` 1.3.6 and `langgraph-checkpoint-postgres` 3.3.0, pinned exactly (`pip-audit` found nothing in them at E8-01), and the migration-count guard hasn't fired. Upgrading is a ticket of its own: read the changelog, run the toy graph's kill test, then the golden run.
- **Operating it:** [docs/runbooks/agents.md](../runbooks/agents.md) (enabling, the kill switch, stuck and failed runs, re-indexing, traces and cost).
