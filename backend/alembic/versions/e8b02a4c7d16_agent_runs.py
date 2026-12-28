"""agents: agent_runs, agent_suggestions, agent_decisions, agent_steps (E8-02)

Four new tables (spec EPIC-06-08 §8.2), owned by ``agents`` and under agency row-level security.
Nothing existing changes, so the upgrade takes no lock on a table in use.

- ``agent_runs``: one row per run on a campaign; ``thread_id`` (``{agency_id}:{id}``) names its
  LangGraph thread. **One active run per campaign:** the partial unique index
  ``uq_agent_runs_active_campaign`` on ``(agency_id, campaign_id)`` for the active statuses.
  ``(agency_id, idempotency_key)`` is unique, so a repeated start returns the same run.
- ``agent_suggestions``, ``agent_decisions``, ``agent_steps``: a run's suggestions (with the
  evidence copied in), the people's decisions on them, and its trace. Each refers to its run by
  the composite foreign key ``(agency_id, run_id) -> agent_runs(agency_id, id) ON DELETE
  CASCADE``, and a decision to its suggestion the same way.
- References to other modules (campaign, Person, application, users) are plain ids (ADR 0003).
- **Row-level security:** ``enable_tenant_rls`` on all four. **Grants:** E2-04's default
  privileges give ``hireflow_app`` ``SELECT, INSERT, UPDATE, DELETE``; ``agent_decisions`` is
  narrowed to ``SELECT, INSERT`` (append-only, like ``audit_events``). A run's deletion still
  removes its decisions: a cascade runs as the table's owner.

Downgrade drops the four tables (and their policies and indexes with them): the runs and their
records are lost.

Revision ID: e8b02a4c7d16
Revises: e8a01d6f3b52
Create Date: 2026-12-24 15:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import APP_ROLE, enable_tenant_rls

revision: str = "e8b02a4c7d16"
down_revision: str | None = "e8a01d6f3b52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("agent_runs", "agent_suggestions", "agent_decisions", "agent_steps")

RUN_STATUSES = (
    "queued",
    "running",
    "waiting_quota",
    "awaiting_approval",
    "applying",
    "completed",
    "failed",
    "expired",
    "cancelled",
)
ACTIVE_RUN_STATUSES = RUN_STATUSES[:5]
ERROR_CODES = ("provider", "budget_exceeded", "timeout", "internal")
SUGGESTION_STATUSES = (
    "pending",
    "approved",
    "skipped",
    "applied",
    "already_in_campaign",
    "cancelled",
    "failed",
)
STEP_STATUSES = ("ok", "retry", "error", "cancelled")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _run_fk(table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_agency_id_run_id_agent_runs FOREIGN KEY (agency_id, run_id) "
        "REFERENCES agent_runs (agency_id, id) ON DELETE CASCADE"
    )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"""
        CREATE TABLE agent_runs (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            campaign_id uuid NOT NULL,
            kind text NOT NULL,
            status text NOT NULL,
            step text,
            thread_id text NOT NULL,
            started_by_user_id uuid NOT NULL,
            idempotency_key text,
            brief jsonb,
            queries jsonb,
            outreach_template text,
            rounds smallint NOT NULL DEFAULT 0,
            candidates_checked smallint NOT NULL DEFAULT 0,
            suggestion_count smallint NOT NULL DEFAULT 0,
            error_code text,
            error_detail text,
            retry_at timestamptz,
            cancel_requested_at timestamptz,
            expires_at timestamptz,
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            embedding_tokens integer NOT NULL DEFAULT 0,
            model_calls integer NOT NULL DEFAULT 0,
            cost_usd numeric(10, 6) NOT NULL DEFAULT 0,
            models jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            prompt_versions jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            finished_at timestamptz,
            PRIMARY KEY (id),
            CONSTRAINT uq_agent_runs_agency_id_id UNIQUE (agency_id, id),
            CONSTRAINT uq_agent_runs_thread_id UNIQUE (thread_id),
            CONSTRAINT uq_agent_runs_agency_id_idempotency_key UNIQUE (agency_id, idempotency_key),
            CONSTRAINT ck_agent_runs_kind CHECK (kind IN ('rediscovery')),
            CONSTRAINT ck_agent_runs_status CHECK ({_in("status", RUN_STATUSES)}),
            CONSTRAINT ck_agent_runs_error_code CHECK ({_in("error_code", ERROR_CODES)})
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_agent_runs_agency_id_campaign_id_created_at "
        "ON agent_runs (agency_id, campaign_id, created_at DESC)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_agent_runs_active_campaign ON agent_runs (agency_id, campaign_id) "
        f"WHERE {_in('status', ACTIVE_RUN_STATUSES)}"
    )

    op.execute(
        f"""
        CREATE TABLE agent_suggestions (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            run_id uuid NOT NULL,
            person_id uuid NOT NULL,
            rank smallint NOT NULL,
            status text NOT NULL,
            verdicts jsonb NOT NULL DEFAULT '[]'::jsonb,
            met_count smallint NOT NULL DEFAULT 0,
            must_have_count smallint NOT NULL DEFAULT 0,
            must_have_score double precision,
            rrf double precision,
            dropped_quotes smallint NOT NULL DEFAULT 0,
            outreach_line text,
            application_id uuid,
            applied_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT uq_agent_suggestions_agency_id_id UNIQUE (agency_id, id),
            CONSTRAINT uq_agent_suggestions_run_id_person_id UNIQUE (run_id, person_id),
            CONSTRAINT ck_agent_suggestions_status CHECK ({_in("status", SUGGESTION_STATUSES)}),
            {_run_fk("agent_suggestions")}
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_agent_suggestions_agency_id_run_id ON agent_suggestions (agency_id, run_id)"
    )

    op.execute(
        f"""
        CREATE TABLE agent_decisions (
            id uuid NOT NULL,
            agency_id uuid NOT NULL,
            run_id uuid NOT NULL,
            suggestion_id uuid NOT NULL,
            seq bigint GENERATED ALWAYS AS IDENTITY,
            decision text NOT NULL,
            message text,
            evidence_opened boolean NOT NULL DEFAULT false,
            decided_by_user_id uuid NOT NULL,
            decided_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (id),
            CONSTRAINT uq_agent_decisions_seq UNIQUE (seq),
            CONSTRAINT ck_agent_decisions_decision CHECK (decision IN ('approve', 'skip')),
            {_run_fk("agent_decisions")},
            CONSTRAINT fk_agent_decisions_agency_id_suggestion_id_agent_suggestions
                FOREIGN KEY (agency_id, suggestion_id)
                REFERENCES agent_suggestions (agency_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_agent_decisions_agency_id_run_id_seq "
        "ON agent_decisions (agency_id, run_id, seq)"
    )
    op.execute(
        "CREATE INDEX ix_agent_decisions_agency_id_suggestion_id "
        "ON agent_decisions (agency_id, suggestion_id)"
    )
    # Append-only by grant (spec §8.2), like audit_events: a correction is a new row.
    op.execute(f"REVOKE UPDATE, DELETE ON agent_decisions FROM {APP_ROLE}")

    op.execute(
        f"""
        CREATE TABLE agent_steps (
            id bigint GENERATED ALWAYS AS IDENTITY,
            agency_id uuid NOT NULL,
            run_id uuid NOT NULL,
            seq integer NOT NULL,
            node text NOT NULL,
            attempt smallint NOT NULL DEFAULT 1,
            status text NOT NULL,
            started_at timestamptz NOT NULL,
            duration_ms integer,
            model text,
            prompt_version text,
            input_tokens integer NOT NULL DEFAULT 0,
            output_tokens integer NOT NULL DEFAULT 0,
            cost_usd numeric(10, 6) NOT NULL DEFAULT 0,
            detail jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            PRIMARY KEY (id),
            CONSTRAINT uq_agent_steps_run_id_seq UNIQUE (run_id, seq),
            CONSTRAINT ck_agent_steps_status CHECK ({_in("status", STEP_STATUSES)}),
            {_run_fk("agent_steps")}
        )
        """
    )
    op.execute("CREATE INDEX ix_agent_steps_agency_id_run_id ON agent_steps (agency_id, run_id)")

    for table in TABLES:
        for statement in enable_tenant_rls(table):
            op.execute(statement)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
