"""Agent checkpoints under row-level security (spec EPIC-06-08 §10, E8-01): agency A's
checkpointer connection reads none of agency B's threads, through the saver itself, and cannot
write a checkpoint into a thread of B's.

The checkpoint tables' ``agency_id`` is generated from the thread id's prefix
(``{agency_id}:{run_id}``), so the standard tenant policy filters them like any other table.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import psycopg
import pytest

from app.modules.agents import checkpointer, toy
from tests.agents.conftest import agency, other_agency, steps, threads  # noqa: F401
from tests.agents.helpers import raw_rows

NewRun = Callable[[uuid.UUID], uuid.UUID]


def _config(agency_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, object]:
    return {"configurable": {"thread_id": checkpointer.thread_id(agency_id, run_id)}}


def test_an_agency_reads_no_checkpoint_of_another(
    agency: uuid.UUID,  # noqa: F811
    other_agency: uuid.UUID,  # noqa: F811
    threads: NewRun,  # noqa: F811
    steps: list[str],  # noqa: F811
) -> None:
    run = threads(other_agency)
    assert toy.start(other_agency, run) == "waiting"
    b_thread = _config(other_agency, run)

    with checkpointer.open_for(agency) as saver:
        assert saver.get_tuple(b_thread) is None  # type: ignore[arg-type]
        assert list(saver.list(b_thread)) == []  # type: ignore[arg-type]
        assert list(saver.list(None)) == []  # A has no threads at all
        snapshot = toy.graph(saver).get_state(b_thread)  # type: ignore[arg-type]
        assert not snapshot.values and not snapshot.next
    # Raw rows too: A sees none of B's, B sees its own.
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        assert raw_rows(agency, f"SELECT 1 FROM {table}") == []
        assert raw_rows(other_agency, f"SELECT 1 FROM {table}")
    # And A's resume of B's run does nothing to it.
    assert toy.resume(agency, run, "hijacked") == "done"
    assert toy.resume(other_agency, run, "approved") == "done"
    assert toy.result(other_agency, run) == {"approval": "approved", "done": ["X", "Y", "Z"]}


def test_an_agency_cannot_write_into_another_agencys_thread(
    agency: uuid.UUID,  # noqa: F811
    other_agency: uuid.UUID,  # noqa: F811
    threads: NewRun,  # noqa: F811
    steps: list[str],  # noqa: F811
) -> None:
    run = threads(other_agency)
    with (
        checkpointer.open_for(agency) as saver,
        pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"),
    ):
        toy.graph(saver).invoke({}, _config(other_agency, run), durability="sync")  # type: ignore[arg-type]
    assert raw_rows(other_agency, "SELECT 1 FROM checkpoints") == []
