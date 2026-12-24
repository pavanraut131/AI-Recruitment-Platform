"""The toy graph (E8-01): ADR 0014's assumptions, proven before the real graph (E8-04) replaces it.

``a → Send × 3 → b → c``, where ``c`` waits for a person with ``interrupt()``:

- ``a`` plans three items;
- ``b`` runs once per item, in parallel (``Send``: the fan-out the agent uses to check
  candidates), and the results join in ``done`` (a reducer);
- ``c`` asks for approval (``interrupt``) and, once resumed with ``Command(resume=…)``, writes
  the result.

:func:`start` runs it from one Celery task and :func:`resume` continues it from another, each on
its own checkpointer connection (:func:`app.modules.agents.checkpointer.open_for`), with
``durability="sync"``: every step is saved before the next starts. So a worker killed between
steps loses nothing: :func:`start` run again for the same thread continues from the last saved
step, and finished steps do not run again. (A node interrupted mid-way, or resumed, runs again
from its start: ``c`` records ``c:start`` twice.)

Every node calls :func:`record_step` (a log line), which the tests replace to count the steps.
"""

from __future__ import annotations

import operator
import uuid
from typing import Annotated, Any, Final, Literal, TypedDict

import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, Send, interrupt

from app.modules.agents import checkpointer

logger = structlog.get_logger()

ITEMS: Final = ("x", "y", "z")
MAX_CONCURRENCY: Final = 3

Outcome = Literal["waiting", "done"]


class ToyState(TypedDict, total=False):
    items: list[str]
    done: Annotated[list[str], operator.add]  # one entry per b; the reducer joins the fan-out
    result: dict[str, Any]  # a dict, so the saver stores it encrypted (not inline)


class Item(TypedDict):
    item: str


def record_step(step: str) -> None:
    """A step ran (a log line; tests replace it to count)."""
    logger.info("toy_graph_step", step=step)


def _a(state: ToyState) -> ToyState:
    record_step("a")
    return {"items": list(ITEMS)}


def _fan_out(state: ToyState) -> list[Send]:
    return [Send("b", Item(item=item)) for item in state["items"]]


def _b(state: Item) -> ToyState:  # one Send's payload, not the graph's state
    record_step(f"b:{state['item']}")
    return {"done": [state["item"].upper()]}


def _c(state: ToyState) -> ToyState:
    record_step("c:start")
    # Pauses the run here; the value given to Command(resume=…) is what interrupt() returns when
    # the node runs again from its start.
    approval = interrupt({"done": sorted(state["done"])})
    record_step("c:resumed")
    return {"result": {"approval": approval, "done": sorted(state["done"])}}


def graph(saver: BaseCheckpointSaver[Any]) -> CompiledStateGraph[Any, Any, Any, Any]:
    builder = StateGraph(ToyState)
    builder.add_node("a", _a)
    builder.add_node("b", _b, input_schema=Item)  # its input is a Send's payload, not the state
    builder.add_node("c", _c)
    builder.add_edge(START, "a")
    builder.add_conditional_edges("a", _fan_out, ["b"])
    builder.add_edge("b", "c")
    builder.add_edge("c", END)
    return builder.compile(checkpointer=saver)


def _config(agency_id: uuid.UUID, run_id: uuid.UUID) -> Any:
    return {
        "configurable": {"thread_id": checkpointer.thread_id(agency_id, run_id)},
        "max_concurrency": MAX_CONCURRENCY,
    }


def _outcome(compiled: CompiledStateGraph[Any, Any, Any, Any], config: Any) -> Outcome:
    return "waiting" if compiled.get_state(config).interrupts else "done"


def start(agency_id: uuid.UUID, run_id: uuid.UUID) -> Outcome:
    """Run the thread until it waits for approval, or finishes. Idempotent: a thread that
    already started (the task redelivered after a worker died) continues from its last saved
    step, a waiting one keeps waiting, and a finished one stays finished."""
    with checkpointer.open_for(agency_id) as saver:
        compiled = graph(saver)
        config = _config(agency_id, run_id)
        snapshot = compiled.get_state(config)
        if snapshot.interrupts:
            return "waiting"
        if snapshot.values and not snapshot.next:
            return "done"
        # A new thread starts from its input; a started one continues from None (its checkpoint).
        compiled.invoke({} if not snapshot.values else None, config, durability="sync")
        return _outcome(compiled, config)


def resume(agency_id: uuid.UUID, run_id: uuid.UUID, approval: str) -> Outcome:
    """Answer the thread's interrupt with ``approval`` and run it on. A thread that is not
    waiting is left as it is."""
    with checkpointer.open_for(agency_id) as saver:
        compiled = graph(saver)
        config = _config(agency_id, run_id)
        if not compiled.get_state(config).interrupts:
            return _outcome(compiled, config)
        compiled.invoke(Command(resume=approval), config, durability="sync")
        return _outcome(compiled, config)


def result(agency_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any] | None:
    """The finished thread's result, or ``None``."""
    with checkpointer.open_for(agency_id) as saver:
        values = graph(saver).get_state(_config(agency_id, run_id)).values
        return values.get("result") if isinstance(values, dict) else None


def delete(agency_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """Delete the thread's checkpoints (a run's are deleted when it ends, spec §10.5)."""
    with checkpointer.open_for(agency_id) as saver:
        saver.delete_thread(checkpointer.thread_id(agency_id, run_id))
