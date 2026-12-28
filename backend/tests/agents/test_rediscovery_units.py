"""The rediscovery graph's pure parts (E8-04): what is retried, Reciprocal Rank Fusion,
coverage, the chunks given to the model, and the cost of a call."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import IntegrityError, OperationalError

from app.modules.agents import rediscovery
from app.modules.agents.rediscovery import (
    BudgetExceeded,
    RunCancelled,
    _chosen_chunks,
    _cost,
    _retryable,
    coverage,
    fuse,
)
from app.modules.ai.schemas import JobBrief, Requirement
from app.modules.ai.service import (
    AIConfigurationError,
    AIError,
    AIInvalidOutput,
    AIQuotaExceeded,
    Usage,
)
from app.modules.talent.schemas import StoredProfileChunk
from app.platform.config import settings


@pytest.mark.parametrize(
    ("exc", "again"),
    [
        (AIInvalidOutput("invalid twice"), True),
        (AIError("the provider timed out"), True),
        (ConnectionError("reset"), True),
        (OperationalError("SELECT 1", {}, Exception("server closed the connection")), True),
        (AIQuotaExceeded("quota"), False),  # the run waits instead (waiting_quota)
        (AIConfigurationError("no key"), False),
        (RunCancelled(), False),
        (BudgetExceeded(), False),
        (SoftTimeLimitExceeded(), False),
        (IntegrityError("INSERT", {}, Exception("duplicate key")), False),  # a bug
        (KeyError("m1"), False),
        (TypeError("bad call"), False),
    ],
)
def test_what_a_node_tries_again(exc: BaseException, again: bool) -> None:
    assert _retryable(exc) is again


def test_reciprocal_rank_fusion_sums_over_the_lists_and_keeps_the_best_chunks_first() -> None:
    hits = [
        [["ana", ["a1", "a2"]], ["bo", ["b1"]]],  # query 1
        [["bo", ["b2"]], ["cy", ["c1"]], ["ana", ["a3"]]],  # query 2
    ]
    shortlist = fuse(hits)
    assert [c["person_id"] for c in shortlist] == ["bo", "ana", "cy"]
    bo, ana, cy = shortlist
    assert bo["rrf"] == pytest.approx(1 / 62 + 1 / 61)
    assert ana["rrf"] == pytest.approx(1 / 61 + 1 / 63)
    assert cy["rrf"] == pytest.approx(1 / 62)
    # A Person's chunks by their best list position: rank 1 of query 1, then rank 3 of query 2.
    assert ana["chunk_ids"] == ["a1", "a2", "a3"]
    assert bo["chunk_ids"] == ["b2", "b1"]  # rank 1 in query 2 before rank 2 in query 1


def test_the_shortlist_is_capped_and_each_candidate_keeps_at_most_seven_chunks() -> None:
    hits = [[[f"p{i:02}", [f"c{i}-{j}" for j in range(10)]] for i in range(20)]]
    shortlist = fuse(hits)
    assert len(shortlist) == rediscovery.SHORTLIST
    assert all(len(c["chunk_ids"]) == rediscovery.RETRIEVED_CHUNKS for c in shortlist)


def _chunk(text: str, section: str = "experience", terms: str = "") -> StoredProfileChunk:
    return StoredProfileChunk(
        id=uuid.uuid4(), person_id=uuid.uuid4(), section=section, ordinal=0,  # type: ignore[arg-type]
        label=section, text=text, search_text=text.lower(), terms=terms, verbatim=True,
    )  # fmt: skip


BRIEF = JobBrief(
    role="Backend Engineer",
    must_haves=[
        Requirement(id="m1", text="Go", kind="skill"),
        Requirement(id="m2", text="payment systems", kind="domain"),
        Requirement(id="m3", text="Right to work in the UK", kind="credential", searchable=False),
    ],
)


def test_coverage_is_the_share_of_searchable_must_haves_found_in_the_chunks() -> None:
    share, covered = coverage(BRIEF, [_chunk("Built payment APIs in Go")])
    # "payment systems": half its words ("payment") is enough; work authorisation is not counted.
    assert (share, covered) == (1.0, {"m1", "m2"})
    assert coverage(BRIEF, [_chunk("Java developer")]) == (0.0, set())
    assert coverage(BRIEF, [_chunk("Skills", terms="go")])[1] == {"m1"}


def test_the_model_gets_the_retrieved_chunks_then_the_skills_chunk() -> None:
    skills = _chunk("Go, Kafka", section="skills")
    retrieved = [_chunk(f"job {i}") for i in range(9)]
    stored = [*retrieved, skills]
    chosen = _chosen_chunks(stored, [str(c.id) for c in reversed(retrieved)])
    assert chosen[:7] == list(reversed(retrieved))[:7]
    assert chosen[-1] == skills and len(chosen) == 8
    # Already retrieved: not given twice.
    assert _chosen_chunks(stored, [str(skills.id)]) == [skills]


def test_the_cost_of_a_call_uses_the_models_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(settings.AI_PRICES_USD_PER_MTOKEN, "m", (0.30, 2.50))
    usage = Usage(model="m", input_tokens=10_000, output_tokens=1_000)
    assert _cost(usage) == Decimal("0.0055")  # 10k × 0.30 / 1M + 1k × 2.50 / 1M
    embedding = Usage(model="m", embedding_tokens=1_000_000)
    assert _cost(embedding) == Decimal("0.3")
    assert _cost(Usage(model="unknown", input_tokens=5)) == Decimal(0)
