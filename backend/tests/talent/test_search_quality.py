"""Search quality on the golden set, with the fake provider (E6-05, spec EPIC-06-08 §11.3).

The golden set (:mod:`app.devtools.golden_data`) is loaded into a throwaway database the way the
pipeline would (fake extraction, matching, chunking, fake embeddings: ``load_in_process``), then
``eval_search`` scores the 40 queries for every method and scoring. The fake's numbers are
deterministic, so they must equal the committed baseline (``app/devtools/
search_baseline_fake.json``) within ``eval_search.TOLERANCE``:

- **lower** is a regression: the change made the search rank worse (or broke a side of it);
- **higher** is fine, but the baseline must be updated so the gain is kept:
  ``UPDATE_SEARCH_BASELINE=1 pytest tests/talent/test_search_quality.py``, then commit the file.

These numbers test the plumbing, not quality: the fake's vectors count shared words only, so
paraphrases are found by neither side. The real model's run is ``make eval-search
EVAL_PROVIDER=gemini`` (``docs/evals/``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, func, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.devtools import eval_search, golden_data, golden_talent
from app.devtools.golden_data import GoldenSet
from app.modules.ai.fake import FakeAIService
from app.modules.identity.models import Agency
from app.modules.talent.models import Person, ProfileChunk
from app.platform.config import settings
from app.platform.tenancy import bind
from tests import postgres
from tests.default_agency import DEFAULT_AGENCY_ID


@pytest.fixture(scope="module")
def loaded() -> Iterator[tuple[Engine, GoldenSet]]:
    """The golden set in a throwaway database's default agency; the app role's engine."""
    with (
        pytest.MonkeyPatch.context() as patch,
        postgres.throwaway_database("e6_05") as owner,
    ):
        patch.setattr(settings, "AI_PROVIDER", "fake")
        with owner.begin() as connection:
            connection.execute(
                update(Agency)
                .where(Agency.id == DEFAULT_AGENCY_ID)
                .values(features=["semantic_search"])
            )
        app = create_engine(postgres.as_role(owner, postgres.APP_ROLE), poolclass=NullPool)

        def open_session() -> Session:
            session = Session(app)
            bind(session, DEFAULT_AGENCY_ID)
            return session

        golden = golden_data.build()
        golden_talent.load_in_process(open_session, golden)
        # Chunk ids derived from the data. The search breaks ties by chunk id, and the fake's
        # vectors tie often (chunks sharing the same words with a query are exactly as far
        # from it): with random ids two runs differ by up to 0.1 on a metric, with these they
        # are identical. (The HNSW scan gives the same results as an exact one here.)
        with owner.begin() as connection:
            connection.execute(
                text(
                    "UPDATE profile_chunks c SET id = md5(i.value_normalized || '/' || c.section "
                    "|| '/' || c.ordinal)::uuid FROM person_identifiers i "
                    "WHERE i.person_id = c.person_id AND i.kind = 'email'"
                )
            )
        try:
            yield app, golden
        finally:
            app.dispose()


def _session(app: Engine) -> Session:
    session = Session(app)
    bind(session, DEFAULT_AGENCY_ID)
    return session


def test_every_golden_person_is_matched_and_indexed(loaded: tuple[Engine, GoldenSet]) -> None:
    app, golden = loaded
    with _session(app) as session:
        assert session.scalar(select(func.count()).select_from(Person)) == len(golden.people)
        emails = eval_search.golden_emails(session)
        assert sorted(emails.values()) == sorted(golden.by_email)
        texts: dict[str, list[str]] = {}
        for person_id, text in session.execute(select(ProfileChunk.person_id, ProfileChunk.text)):
            texts.setdefault(emails[person_id], []).append(text)
    for person in golden.people:
        # The fake extraction kept the facts: the current job's phrasing is in a chunk.
        assert any(person.jobs[0].phrase in t for t in texts[person.email]), person.email


def _report(app: Engine, golden: GoldenSet) -> dict[str, Any]:
    with _session(app) as session:
        runs = eval_search.run_queries(session, golden, FakeAIService())
    return eval_search.report(golden, runs, model=FakeAIService().embedding_model)


def test_the_metrics_equal_the_committed_baseline(loaded: tuple[Engine, GoldenSet]) -> None:
    app, golden = loaded
    data = _report(app, golden)
    print("\n" + eval_search.table(data))
    if os.environ.get("UPDATE_SEARCH_BASELINE"):
        eval_search.FAKE_BASELINE.write_text(
            json.dumps(eval_search.baseline_of(data), indent=2) + "\n", encoding="utf-8"
        )
    baseline = json.loads(eval_search.FAKE_BASELINE.read_text(encoding="utf-8"))
    assert baseline["embedding_model"] == data["embedding_model"]
    worse = eval_search.regressions(data, baseline)
    assert not worse, "search quality regressed on the golden set:\n" + "\n".join(worse)
    better = eval_search.regressions(baseline, data)
    assert not better, (
        "better than the baseline: keep the gain with UPDATE_SEARCH_BASELINE=1 pytest "
        "tests/talent/test_search_quality.py, then commit the file:\n" + "\n".join(better)
    )


def test_hybrid_is_never_worse_than_both_sides(loaded: tuple[Engine, GoldenSet]) -> None:
    """Fusion keeps what either side finds: on every kind of query its recall@10 is at least
    the better single side's minus a little (RRF may reorder within the top 10)."""
    app, golden = loaded
    results = _report(app, golden)["results"]
    for group in ("all", "words", "paraphrase", "skills"):
        hybrid = results["hybrid/max"][group]["recall@10"]
        best = max(results[f"{m}/max"][group]["recall@10"] for m in ("text", "vector"))
        assert hybrid >= best - 0.1, (group, hybrid, best)
