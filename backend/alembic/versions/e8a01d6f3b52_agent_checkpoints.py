"""agents: LangGraph's checkpoint tables, under agency row-level security (E8-01)

New tables only (spec EPIC-06-08 §7.1, §8; ADR 0014), owned by ``agents``. Nothing existing
changes, so the upgrade takes no lock on a table in use.

**What the library's ``setup()`` would make**, reproduced here, because the application role
has no DDL rights and the schema is Alembic's: ``langgraph-checkpoint-postgres`` 3.3's
``MIGRATIONS`` (ten of them, versions 0 to 9), with their end result written directly:

- ``checkpoint_migrations (v)``: the library's bookkeeping, filled with versions 0 to 9, so an
  accidental ``setup()`` does nothing. Global (``app.platform.rls.GLOBAL_TABLES``); the
  application role gets no privilege on it.
- ``checkpoints``, ``checkpoint_blobs``, ``checkpoint_writes`` as the library's migrations leave
  them (``checkpoint_blobs.blob`` nullable, ``checkpoint_writes.task_path``), with their
  ``thread_id`` indexes under the library's names. Built non-concurrently: the tables are new.

**Tenant isolation:** each of the three gets ``agency_id uuid GENERATED ALWAYS AS
(split_part(thread_id, ':', 1)::uuid) STORED NOT NULL`` (thread ids are ``{agency_id}:{run_id}``)
and ``enable_tenant_rls``, and a ``ck_<table>_thread_id`` check of the thread id's shape. The
saver's inserts name their columns, so the generated column does not disturb them, and a thread
id of another shape fails the insert (the cast, or the check). No foreign key to
``agencies`` (ADR 0003: a plain id across modules).

A library upgrade that adds a migration fails ``tests/agents/test_checkpoint_tables.py`` until a
new revision mirrors it (``app.modules.agents.tables.MIRRORED_LIBRARY_MIGRATIONS``).

Downgrade drops the four tables: runs in progress lose their checkpoints.

Revision ID: e8a01d6f3b52
Revises: e6c03f7b2d64
Create Date: 2026-12-24 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from app.platform.rls import APP_ROLE, enable_tenant_rls

revision: str = "e8a01d6f3b52"
down_revision: str | None = "e6c03f7b2d64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIBRARY_MIGRATIONS = 10  # langgraph-checkpoint-postgres 3.3.0's len(MIGRATIONS)
DATA_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
AGENCY_FROM_THREAD = (
    "agency_id uuid GENERATED ALWAYS AS (split_part(thread_id, ':', 1)::uuid) STORED NOT NULL"
)
# "<agency uuid>:<run>": a bare agency id would pass the cast above, so the shape is checked too.
THREAD_SHAPE = "thread_id ~ '^[0-9a-fA-F-]{36}:.+$'"


def upgrade() -> None:
    op.execute("CREATE TABLE checkpoint_migrations (v INTEGER PRIMARY KEY)")
    op.execute(f"REVOKE ALL ON checkpoint_migrations FROM {APP_ROLE}")
    op.execute(
        f"INSERT INTO checkpoint_migrations (v) SELECT generate_series(0, {LIBRARY_MIGRATIONS - 1})"
    )
    op.execute(
        f"""
        CREATE TABLE checkpoints (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            parent_checkpoint_id TEXT,
            type TEXT,
            checkpoint JSONB NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{{}}',
            {AGENCY_FROM_THREAD},
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE checkpoint_blobs (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL,
            version TEXT NOT NULL,
            type TEXT NOT NULL,
            blob BYTEA,
            {AGENCY_FROM_THREAD},
            PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE checkpoint_writes (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            idx INTEGER NOT NULL,
            channel TEXT NOT NULL,
            type TEXT,
            blob BYTEA NOT NULL,
            task_path TEXT NOT NULL DEFAULT '',
            {AGENCY_FROM_THREAD},
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        )
        """
    )
    for table in DATA_TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_thread_id CHECK ({THREAD_SHAPE})"
        )
        op.execute(f"CREATE INDEX {table}_thread_id_idx ON {table} (thread_id)")
        for statement in enable_tenant_rls(table):
            op.execute(statement)


def downgrade() -> None:
    for table in reversed(DATA_TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP TABLE checkpoint_migrations")
