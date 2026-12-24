"""The tables LangGraph's Postgres checkpointer uses (spec EPIC-06-08 §8, E8-01).

Created by Alembic (revision ``e8a01d6f3b52``), not by the library's ``setup()``, and owned by
``agents``, but with no SQLAlchemy model: the library reads and writes them with its own SQL.
``alembic/env.py`` leaves them out of the model comparison (``alembic check``), and the table
ownership test counts them as ``agents``' without a model.

No ``langgraph`` import here: ``alembic/env.py`` and the tests read these names without loading
the library.
"""

from typing import Final

CHECKPOINT_MIGRATIONS: Final = "checkpoint_migrations"
"""The library's migration bookkeeping, like ``alembic_version``: global, no grant to the
application role (``app.platform.rls.GLOBAL_TABLES``)."""

CHECKPOINT_DATA_TABLES: Final = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
"""A thread's checkpoints, channel values and pending writes: under agency row-level security
through their generated ``agency_id`` (the thread id's prefix)."""

UNMODELLED_TABLES: Final = frozenset({CHECKPOINT_MIGRATIONS, *CHECKPOINT_DATA_TABLES})

MIRRORED_LIBRARY_MIGRATIONS: Final = 10
"""How many of ``langgraph-checkpoint-postgres``'s ``MIGRATIONS`` the Alembic revision
reproduces (and records in ``checkpoint_migrations``). A test compares it with the library's: an
upgrade that adds one fails CI until a matching revision exists."""
