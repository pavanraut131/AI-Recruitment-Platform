"""Hybrid talent search on the real database (spec EPIC-06-08 §6.4, E6-04).

With the fake provider's embeddings (feature hashing: cosine similarity tracks shared words), so
these tests check the statement, not semantic quality (that is E6-05's golden set):

- a Person is found by words, by vector, or both, and **RRF fuses the two rankings exactly**: the
  score is ``1 / (60 + rank)`` summed over the lists, recomputed here from each list on its own;
- grouping by Person, ``k``, ``exclude``, the ``max`` / ``top3_sum`` switch, the embedding
  model filter, ``hnsw.ef_search``;
- snippets come back as plain parts with the matched words flagged;
- user input never breaks the statement; the sync and async variants agree.

Agency isolation of the search is in ``tests/tenancy/test_isolation.py``; the query plans in
``tests/talent/test_search_plans.py``. Everything runs as the application role, bound to the
default agency, in a rolled-back transaction.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.modules.ai.fake import FakeAIService
from app.modules.talent import search as search_module
from app.modules.talent import service as talent
from app.modules.talent.search import SnippetPart, snippet_parts
from app.modules.talent.text import normalise_terms
from tests.default_agency import DEFAULT_AGENCY_ID
from tests.talent.indexing import MODEL, index, index_sync, profile

FAKE = FakeAIService()


def _vector(query: str) -> list[float]:
    return FAKE.embed_query(query).values


async def _search(db: AsyncSession, query: str, **kwargs: object) -> list[talent.SearchHit]:
    options: dict[str, object] = {"model": MODEL, "k": 10, **kwargs}
    return await search_module.search(db, query, _vector(query), **options)  # type: ignore[arg-type]


@pytest.fixture
async def pool(db_session: AsyncSession) -> dict[str, uuid.UUID]:
    """Four engineers with distinct skills and stories."""
    people = {
        "payments": profile(
            "Pat Payments",
            ["Go", "Kafka", "PostgreSQL"],
            "Built payment rails and card issuing services in Go with Kafka streaming.",
            "Led the ledger team; reconciled payments across banks.",
        ),
        "frontend": profile(
            "Fran Front",
            ["React", "TypeScript"],
            "Designed accessible React interfaces for a design system.",
        ),
        "ml": profile(
            "Max Model",
            ["Python", "PyTorch"],
            "Trained ranking models for search relevance.",
        ),
        "data": profile(
            "Dana Data",
            ["Python", "Kafka", "Spark"],
            "Streaming pipelines with Kafka and Spark for analytics.",
        ),
    }
    return {key: (await index(db_session, DEFAULT_AGENCY_ID, p)).id for key, p in people.items()}


# ── Finding people ────────────────────────────────────────────
async def test_the_best_match_comes_first(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    hits = await _search(db_session, "payments Kafka Go")
    assert hits[0].person_id == pool["payments"]
    assert len({h.person_id for h in hits}) == len(hits)  # grouped by Person
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


async def test_rrf_fuses_the_two_rankings_exactly(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    query = "Kafka streaming"
    params = search_module.parameters(db_session, query, _vector(query), model=MODEL, k=10)
    vec = [
        row[0]
        for row in await db_session.execute(
            text(
                "SELECT id FROM profile_chunks WHERE embedding_model = :model "
                "ORDER BY embedding <=> CAST(:embedding AS halfvec(768)), id LIMIT 100"
            ),
            {"model": MODEL, "embedding": params["embedding"]},
        )
    ]
    tsquery = "websearch_to_tsquery('english', :p) || websearch_to_tsquery('simple', :s)"  # as §6.3
    fts = [
        row[0]
        for row in await db_session.execute(
            text(
                f"SELECT id FROM profile_chunks WHERE tsv @@ ({tsquery}) "
                f"ORDER BY ts_rank_cd(tsv, {tsquery}) DESC, id LIMIT 100"
            ),
            {"p": params["q_prose"], "s": params["q_skills"]},
        )
    ]
    assert fts, "the words match some chunks"

    def rrf(chunk_id: uuid.UUID) -> float:
        return sum(
            1.0 / (60 + ranking.index(chunk_id) + 1)
            for ranking in (vec, fts)
            if chunk_id in ranking
        )

    hits = await _search(db_session, query)
    for hit in hits:
        best = hit.matches[0].chunk_id
        assert hit.score == pytest.approx(rrf(best))
        # The matches are the Person's best chunks, best first.
        scores = [rrf(m.chunk_id) for m in hit.matches]
        assert scores == sorted(scores, reverse=True)
    assert [c for c in fts if c in vec], "some chunks are found both ways"


async def test_a_vector_only_match_is_found_too(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    # No chunk contains "ledgerish": the words find nothing, the vector side still ranks people.
    hits = await _search(db_session, "ledgerish reconciliation banks")
    assert hits
    assert hits[0].person_id == pool["payments"]


async def test_k_exclude_and_the_scoring_switch(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    everyone = await _search(db_session, "Kafka", k=50)
    assert len(everyone) == 4  # the vector side ranks every chunk of the model
    assert len(await _search(db_session, "Kafka", k=2)) == 2

    without = await _search(db_session, "Kafka", k=50, exclude=[pool["payments"], pool["data"]])
    assert {h.person_id for h in without} == {pool["frontend"], pool["ml"]}

    best = {h.person_id: h for h in await _search(db_session, "payments Kafka")}
    summed = {
        h.person_id: h for h in await _search(db_session, "payments Kafka", scoring="top3_sum")
    }
    payments_best, payments_sum = best[pool["payments"]], summed[pool["payments"]]
    assert len(payments_best.matches) >= 2
    assert payments_sum.score > payments_best.score  # the sum of several chunks' RRF


async def test_one_side_alone_for_the_evaluation(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    """``method="text"`` ranks by words only (People without the words are not found),
    ``method="vector"`` by vector only (everyone has a distance); each is RRF over one list, so
    the best Person scores 1/61."""
    words = await _search(db_session, "Kafka", k=50, method="text")
    assert {h.person_id for h in words} == {pool["payments"], pool["data"]}
    assert words[0].score == pytest.approx(1 / 61)

    vectors = await _search(db_session, "ledgerish reconciliation banks", k=50, method="vector")
    assert len(vectors) == 4
    assert vectors[0].person_id == pool["payments"]
    assert vectors[0].score == pytest.approx(1 / 61)
    assert await _search(db_session, "ledgerish reconciliation banks", method="text") == []

    both = await _search(db_session, "Kafka", k=50)
    assert both[0].score > 1 / 61  # found both ways: the two lists' terms add up


async def test_only_vectors_of_the_same_model_are_compared(db_session: AsyncSession) -> None:
    other = await index(
        db_session,
        DEFAULT_AGENCY_ID,
        profile("Ola Other", ["Elixir"], "Phoenix services."),
        model="another-model@768",
    )
    hits = await _search(db_session, "Phoenix services")
    # Found by its words, never by a vector of another model: only the text list ranks it.
    (hit,) = [h for h in hits if h.person_id == other.id]
    assert hit.score == pytest.approx(1 / 61)
    assert not [h for h in await _search(db_session, "zzz unrelated") if h.person_id == other.id]


async def test_the_matches_carry_labels_and_highlighted_snippets(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    (hit, *_) = await _search(db_session, "payments Kafka")
    assert 1 <= len(hit.matches) <= 3
    sections = {m.section for m in hit.matches}
    assert sections <= {"summary", "experience", "project", "education", "skills"}
    matched = [p.text for m in hit.matches for p in m.snippet if p.matched]
    assert "Kafka" in matched
    for match in hit.matches:
        assert match.label
        assert "".join(p.text for p in match.snippet).strip()


async def test_hnsw_ef_search_is_set_for_the_transaction(
    db_session: AsyncSession, pool: dict[str, uuid.UUID]
) -> None:
    await _search(db_session, "Kafka")
    assert await db_session.scalar(text("SHOW hnsw.ef_search")) == "100"


@pytest.mark.usefixtures("pool")
async def test_user_input_never_breaks_the_query(db_session: AsyncSession) -> None:
    for query in (
        '"C++',
        "C++ -C#",
        "or",
        "&|!():*",
        "the",
        "kafka OR",
        "'; DROP TABLE x;--",
        "⟦⟧",
    ):
        await _search(db_session, query)  # no exception


async def test_marker_characters_in_the_text_never_fake_a_highlight(
    db_session: AsyncSession,
) -> None:
    person = await index(
        db_session, DEFAULT_AGENCY_ID, profile("Mia Mark", ["Rust"], "Wrote ⟦Rust⟧ services.")
    )
    (hit,) = [h for h in await _search(db_session, "Rust") if h.person_id == person.id]
    text_ = "".join(p.text for m in hit.matches for p in m.snippet)
    assert "⟦" not in text_ and "⟧" not in text_


def test_the_sync_variant_finds_the_same(sync_session: Session) -> None:
    payments = index_sync(
        sync_session,
        DEFAULT_AGENCY_ID,
        profile("Pat Payments", ["Go", "Kafka"], "Payment rails in Go with Kafka."),
    )
    index_sync(sync_session, DEFAULT_AGENCY_ID, profile("Fran Front", ["React"], "React UIs."))
    hits = talent.search_sync(
        sync_session, "payments Kafka", _vector("payments Kafka"), model=MODEL, k=5
    )
    assert hits[0].person_id == payments.id
    assert hits[0].matches


def test_the_embedding_must_have_the_index_dimensions(sync_session: Session) -> None:
    with pytest.raises(ValueError, match="768"):
        talent.search_sync(sync_session, "x", [0.0] * 3, model=MODEL, k=5)


# ── Pure parts ────────────────────────────────────────────────
def test_snippet_parts() -> None:
    assert snippet_parts("Built ⟦payment⟧ rails and ⟦Kafka⟧ ⟦streaming⟧ jobs") == (
        SnippetPart("Built ", False),
        SnippetPart("payment", True),
        SnippetPart(" rails and ", False),
        SnippetPart("Kafka", True),
        SnippetPart(" ", False),
        SnippetPart("streaming", True),
        SnippetPart(" jobs", False),
    )
    assert snippet_parts("no match") == (SnippetPart("no match", False),)
    assert snippet_parts("") == ()
    assert snippet_parts("cut ⟦off") == (SnippetPart("cut off", False),)


@pytest.mark.parametrize(
    ("query", "contact"),
    [
        ("jane@example.com", True),
        ("@acme", True),
        ("+91 98765 43210", True),
        ("98765-43210", True),
        ("(020) 7946 0958", True),
        ("Go developer", False),
        ("Python 3.12", False),
        ("12345 payments", False),
    ],
)
def test_contact_queries(query: str, contact: bool) -> None:
    assert talent.is_contact_query(query) is contact


def test_the_query_is_normalised_like_the_chunks(sync_session: Session) -> None:
    params = search_module.parameters(
        sync_session, "C++ and Go", _vector("C++ and Go"), model=MODEL, k=5
    )
    # Prose for the stemmed half, skill names for the unstemmed half (as a chunk's two parts).
    assert params["q_prose"] == normalise_terms("C++ and Go") == "cplusplus and Go"
    assert params["q_skills"] == "cplusplus and golang"
    assert params["agency"] == DEFAULT_AGENCY_ID
