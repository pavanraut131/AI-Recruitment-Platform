"""The toy graph (E8-01, ADR 0014): ``a → Send × 3 → b → c (interrupt)``, run by one Celery task
and resumed by another, with ``durability="sync"``; a worker killed between steps continues
without running finished steps again; what is stored is encrypted, and deleting the thread
removes it."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import uuid
from collections.abc import Callable
from pathlib import Path

from app.modules.agents import checkpointer, tasks, toy
from tests import postgres
from tests.agents.helpers import raw_rows

NewRun = Callable[[uuid.UUID], uuid.UUID]

FIRST_SEGMENT = ["a", "b:x", "b:y", "b:z", "c:start"]


def _thread_rows(agency: uuid.UUID, run: uuid.UUID, table: str) -> list[dict[str, object]]:
    return raw_rows(
        agency,
        f"SELECT * FROM {table} WHERE thread_id = %s",
        checkpointer.thread_id(agency, run),
    )


def test_one_task_runs_it_to_the_interrupt_and_another_resumes_it(
    agency: uuid.UUID, threads: NewRun, steps: list[str]
) -> None:
    run = threads(agency)

    started = tasks.toy_start.apply(args=[str(run)], kwargs={"agency_id": str(agency)})
    assert started.get() == "waiting"
    assert steps[0] == "a"
    assert sorted(steps[1:4]) == ["b:x", "b:y", "b:z"]  # the fan-out, in any order
    assert steps[4:] == ["c:start"]
    assert toy.result(agency, run) is None

    resumed = tasks.toy_resume.apply(
        args=[str(run)], kwargs={"agency_id": str(agency), "approval": "approved"}
    )
    assert resumed.get() == "done"
    # The interrupted node runs again from its start; nothing before it does.
    assert steps[5:] == ["c:start", "c:resumed"]
    assert toy.result(agency, run) == {"approval": "approved", "done": ["X", "Y", "Z"]}


def test_starting_or_resuming_again_changes_nothing(
    agency: uuid.UUID, threads: NewRun, steps: list[str]
) -> None:
    """A redelivered task (acks_late after a worker died) must not run the graph again."""
    run = threads(agency)
    assert toy.resume(agency, run, "early") == "done"  # nothing to resume: a new thread
    assert steps == []
    assert toy.start(agency, run) == "waiting"
    assert toy.start(agency, run) == "waiting"
    assert steps == FIRST_SEGMENT
    assert toy.resume(agency, run, "ok") == "done"
    assert toy.resume(agency, run, "twice") == "done"
    assert toy.start(agency, run) == "done"
    assert steps == [*FIRST_SEGMENT, "c:start", "c:resumed"]
    assert toy.result(agency, run) == {"approval": "ok", "done": ["X", "Y", "Z"]}


KILLED_WORKER = textwrap.dedent(
    """
    import os, sys, uuid
    from app.modules.agents import toy

    log = open(sys.argv[3], "a", encoding="utf-8")

    def record(step):
        log.write(step + "\\n")
        log.flush()
        if step == "c:start":
            os._exit(9)  # the worker dies: no exception, no clean-up, no checkpointer close

    toy.record_step = record
    toy.start(uuid.UUID(sys.argv[1]), uuid.UUID(sys.argv[2]))
    """
)


def test_a_worker_killed_between_steps_resumes_without_repeating_them(
    agency: uuid.UUID, threads: NewRun, steps: list[str], tmp_path: Path
) -> None:
    run = threads(agency)
    log = tmp_path / "steps.log"

    killed = subprocess.run(  # noqa: S603 (the test's own interpreter and script)
        [sys.executable, "-c", KILLED_WORKER, str(agency), str(run), str(log)],
        cwd=postgres.BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert killed.returncode == 9, killed.stderr
    before = log.read_text(encoding="utf-8").split()
    assert before[0] == "a" and sorted(before[1:4]) == ["b:x", "b:y", "b:z"]
    assert before[4:] == ["c:start"]

    # The task redelivered to another worker: a and the three b's were saved, so only c runs.
    assert toy.start(agency, run) == "waiting"
    assert steps == ["c:start"]
    assert toy.resume(agency, run, "after the crash") == "done"
    assert toy.result(agency, run) == {"approval": "after the crash", "done": ["X", "Y", "Z"]}


MARKER = "approved-by-the-encryption-test"


def test_what_is_stored_is_encrypted(agency: uuid.UUID, threads: NewRun, steps: list[str]) -> None:
    """The resume value and the result (a dict) go through the serializer, so they are stored
    encrypted, as blobs and writes; nothing of them is in the checkpoint rows' JSON."""
    run = threads(agency)
    toy.start(agency, run)
    toy.resume(agency, run, MARKER)

    blobs = _thread_rows(agency, run, "checkpoint_blobs")
    writes = _thread_rows(agency, run, "checkpoint_writes")
    checkpoints = _thread_rows(agency, run, "checkpoints")
    assert blobs and writes and checkpoints
    serde = checkpointer.serializer()
    decrypted = []
    for row in [*blobs, *writes]:
        assert str(row["type"]).endswith("+aesgcm"), row["type"]
        assert row["agency_id"] == agency
        if row["blob"] is not None:
            stored = bytes(row["blob"])  # type: ignore[arg-type]
            assert MARKER.encode() not in stored
            decrypted.append(serde.loads_typed((str(row["type"]), stored)))
    assert {"approval": MARKER, "done": ["X", "Y", "Z"]} in decrypted  # the result, as a blob
    for row in checkpoints:
        assert MARKER not in json.dumps([row["checkpoint"], row["metadata"]])


def test_deleting_the_thread_removes_every_row(
    agency: uuid.UUID, threads: NewRun, steps: list[str]
) -> None:
    run = threads(agency)
    toy.start(agency, run)
    toy.delete(agency, run)
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        assert _thread_rows(agency, run, table) == []
    assert toy.result(agency, run) is None
