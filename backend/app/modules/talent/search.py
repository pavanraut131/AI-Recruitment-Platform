"""Hybrid talent search (spec EPIC-06-08 §6.4, E6-04). Private to talent: callers use
``talent.service.search`` (async, the API) or ``talent.service.search_sync`` (sync, the agent).

**One statement** finds a Person's profile chunks two ways and fuses the two rankings:

1. **By meaning:** the 100 chunks nearest to the query's embedding (cosine distance on the HNSW
   index), among the vectors of the same embedding model only.
2. **By words:** the 100 chunks whose ``tsv`` matches the query best (``ts_rank_cd``).
3. **Reciprocal Rank Fusion** (k = 60): a chunk's score is the sum of ``1 / (60 + rank)`` over the
   lists it appears in. RRF needs no normalisation between the two kinds of score, which is why
   it is used.
4. **Grouped by Person:** a Person's score is their best chunk's (``max``) or the sum of their
   three best (``top3_sum``); E6-05 measures both on the golden set (:data:`PersonScoring`).
   The Person's three best chunks come back with a highlighted snippet each.

``method="vector"`` or ``"text"`` runs one side alone through the same statement (the other
side's CTE is empty): the golden-set evaluation (E6-05, ``app.devtools.eval_search``) compares
each with the fusion.

**The query's text** is normalised as the chunks were (``talent.text``, §6.3). The ``english``
half of the text query reads it as prose (stemmed: "payments" meets "payment"); the ``simple``
half reads it as skill names (unstemmed: "Go" is the skill ``golang``, as in the chunks' terms).
``websearch_to_tsquery`` never raises on user input.

**Tenancy.** The statement names the session's agency explicitly as well as running under
row-level security (``app.platform.tenancy``). The vector side keeps the HNSW index under RLS
(an ``ORDER BY`` is not a filter; pgvector 1.0's iterative index scans refill the rows that the
agency filter removes); the text side cannot use the GIN index under RLS (text-search operators
are not leakproof) and filters the agency's chunks instead: ``test_search_plans`` reads both
plans as the application role.

**Snippets** are ``ts_headline`` fragments of the chunk's text with the matched words between
:data:`START` and :data:`STOP`, two characters removed from the text first, then split into
:class:`SnippetPart` values here: callers get plain text and flags, never markup to render.
Technology terms that the normalisation rewrites ("C++" is ``cplusplus`` in the index) match but
are not highlighted, because the snippet shows the original text.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy import Boolean, Integer, Text, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from app.modules.talent.models import EMBEDDING_DIMENSIONS
from app.modules.talent.text import normalise_terms
from app.modules.talent.vector import to_text
from app.platform.tenancy import AnySession, agency_id_of

PersonScoring = Literal["max", "top3_sum"]
"""How a Person's score comes from their chunks' RRF scores: the best chunk (``max``, the spec's
default) or the sum of the best three (``top3_sum``, which rewards matching in several sections).
Left switchable for E6-05's measurement."""

SearchMethod = Literal["hybrid", "vector", "text"]
"""Both rankings fused (``hybrid``, what the product uses), or one of them alone (the
evaluation's baselines)."""

PER_METHOD: Final = 100
"""Chunks taken from each ranking before fusing (§6.4)."""

RRF_K: Final = 60
"""The RRF constant of the original paper [R1]."""

EF_SEARCH: Final = 100
"""``hnsw.ef_search`` for the search's transaction (pgvector's default is 40): candidates the
HNSW scan keeps, at least the 100 rows the vector side asks for."""

CHUNKS_PER_PERSON: Final = 3
"""The best chunks returned with each Person, as their matches."""

START: Final = "\u27e6"  # ⟦
STOP: Final = "\u27e7"  # ⟧
_HEADLINE: Final = f'StartSel={START}, StopSel={STOP}, MaxWords=30, MinWords=12, MaxFragments=2, FragmentDelimiter=" … "'

# The vector and the text query are parameters, not columns of a CTE: pgvector uses the HNSW
# index only for an ORDER BY on the distance alone, to a constant or a parameter.
_DISTANCE: Final = f"c.embedding <=> CAST(:embedding AS halfvec({EMBEDDING_DIMENSIONS}))"
_TSQUERY: Final = (
    "(websearch_to_tsquery('english', :q_prose) || websearch_to_tsquery('simple', :q_skills))"
)

_STATEMENT: Final = f"""
WITH vec AS (
    SELECT id, person_id, row_number() OVER (ORDER BY distance, id) AS r
    FROM (
        SELECT c.id, c.person_id, {_DISTANCE} AS distance
        FROM profile_chunks c
        WHERE :use_vector AND c.agency_id = :agency AND c.embedding_model = :model
        ORDER BY {_DISTANCE}
        LIMIT :per_method
    ) nearest
),
fts AS (
    SELECT c.id, c.person_id,
           row_number() OVER (ORDER BY ts_rank_cd(c.tsv, {_TSQUERY}) DESC, c.id) AS r
    FROM profile_chunks c
    WHERE :use_text AND c.agency_id = :agency AND c.tsv @@ {_TSQUERY}
    ORDER BY ts_rank_cd(c.tsv, {_TSQUERY}) DESC, c.id
    LIMIT :per_method
),
fused AS (
    SELECT id, person_id, sum(1.0 / (:rrf_k + r)) AS rrf
    FROM (SELECT id, person_id, r FROM vec UNION ALL SELECT id, person_id, r FROM fts) ranked
    WHERE NOT (person_id = ANY(:exclude))
    GROUP BY id, person_id
),
numbered AS (
    SELECT id, person_id, rrf,
           row_number() OVER (PARTITION BY person_id ORDER BY rrf DESC, id) AS n
    FROM fused
),
best AS (
    SELECT person_id,
           CASE WHEN :scoring = 'top3_sum'
                THEN sum(rrf) FILTER (WHERE n <= {CHUNKS_PER_PERSON})
                ELSE max(rrf) END AS score,
           array_agg(id ORDER BY n) FILTER (WHERE n <= {CHUNKS_PER_PERSON}) AS chunk_ids
    FROM numbered
    GROUP BY person_id
    ORDER BY score DESC, person_id
    LIMIT :k
)
SELECT p.person_id, p.score, c.id AS chunk_id, c.section, c.label,
       ts_headline('english', translate(c.text, '{START}{STOP}', ''), {_TSQUERY}, '{_HEADLINE}')
           AS snippet
FROM best p
CROSS JOIN LATERAL unnest(p.chunk_ids) WITH ORDINALITY AS m(chunk_id, ord)
JOIN profile_chunks c ON c.id = m.chunk_id AND c.agency_id = :agency
ORDER BY p.score DESC, p.person_id, m.ord
"""


def statement(prefix: str = "") -> TextClause:
    """The search statement, after ``prefix`` (``"EXPLAIN (ANALYZE, BUFFERS) "`` for the plan
    tests and the benchmark), with its parameters' types."""
    return text(prefix + _STATEMENT).bindparams(
        bindparam("embedding", type_=Text()),
        bindparam("q_prose", type_=Text()),
        bindparam("q_skills", type_=Text()),
        bindparam("agency", type_=UUID(as_uuid=True)),
        bindparam("model", type_=Text()),
        bindparam("exclude", type_=ARRAY(UUID(as_uuid=True))),
        bindparam("per_method", type_=Integer()),
        bindparam("rrf_k", type_=Integer()),
        bindparam("scoring", type_=Text()),
        bindparam("k", type_=Integer()),
        bindparam("use_vector", type_=Boolean()),
        bindparam("use_text", type_=Boolean()),
    )


SEARCH: Final[TextClause] = statement()

SET_EF_SEARCH: Final = text("SELECT set_config('hnsw.ef_search', :value, true)").bindparams(
    value=str(EF_SEARCH)
)
"""Sets ``hnsw.ef_search`` for the current transaction only (``SET LOCAL``)."""


@dataclass(frozen=True, slots=True)
class SnippetPart:
    """A piece of a snippet: ``matched`` when it is a word the query matched."""

    text: str
    matched: bool


@dataclass(frozen=True, slots=True)
class ChunkMatch:
    """One of a Person's best-matching chunks: where it comes from and the snippet to show."""

    chunk_id: uuid.UUID
    section: str
    label: str
    snippet: tuple[SnippetPart, ...]


@dataclass(frozen=True, slots=True)
class SearchHit:
    """A Person found by the search, with their score and best chunks (best first)."""

    person_id: uuid.UUID
    score: float
    matches: tuple[ChunkMatch, ...]


def snippet_parts(headline: str) -> tuple[SnippetPart, ...]:
    """``ts_headline``'s output (matched words between :data:`START` and :data:`STOP`) as parts,
    in order; empty parts dropped and neighbours of the same kind joined."""
    parts: list[SnippetPart] = []

    def add(value: str, matched: bool) -> None:
        if not value:
            return
        if parts and parts[-1].matched == matched:
            parts[-1] = SnippetPart(parts[-1].text + value, matched)
        else:
            parts.append(SnippetPart(value, matched))

    rest = headline
    while (start := rest.find(START)) != -1:
        add(rest[:start], False)
        stop = rest.find(STOP, start + 1)
        if stop == -1:  # no closing marker: the rest is plain text
            rest = rest[start + 1 :]
            break
        add(rest[start + 1 : stop], True)
        rest = rest[stop + 1 :]
    add(rest, False)
    return tuple(parts)


def parameters(
    session: AnySession,
    query: str,
    embedding: list[float],
    *,
    model: str,
    k: int,
    exclude: Collection[uuid.UUID] = (),
    scoring: PersonScoring = "max",
    method: SearchMethod = "hybrid",
) -> dict[str, object]:
    """The bind parameters of :data:`SEARCH` for ``session``'s agency."""
    if len(embedding) != EMBEDDING_DIMENSIONS:
        raise ValueError(f"expected {EMBEDDING_DIMENSIONS} dimensions, not {len(embedding)}")
    if k < 1:
        raise ValueError("k must be at least 1")
    return {
        "embedding": to_text(embedding),
        "q_prose": normalise_terms(query),
        "q_skills": normalise_terms(query, skill=True),
        "agency": agency_id_of(session),
        "model": model,
        "exclude": list(exclude),
        "per_method": PER_METHOD,
        "rrf_k": RRF_K,
        "scoring": scoring,
        "k": k,
        "use_vector": method != "text",
        "use_text": method != "vector",
    }


def _hits(rows: list[tuple[uuid.UUID, float, uuid.UUID, str, str, str]]) -> list[SearchHit]:
    """The statement's rows (one per chunk, Persons best first) grouped into hits."""
    hits: list[SearchHit] = []
    for person_id, score, chunk_id, section, label, headline in rows:
        match = ChunkMatch(chunk_id, section, label, snippet_parts(headline))
        if hits and hits[-1].person_id == person_id:
            last = hits[-1]
            hits[-1] = SearchHit(person_id, last.score, (*last.matches, match))
        else:
            hits.append(SearchHit(person_id, float(score), (match,)))
    return hits


def search_sync(
    session: Session,
    query: str,
    embedding: list[float],
    *,
    model: str,
    k: int,
    exclude: Collection[uuid.UUID] = (),
    scoring: PersonScoring = "max",
    method: SearchMethod = "hybrid",
) -> list[SearchHit]:
    """The ``k`` best People for ``query`` (its text) and ``embedding`` (its vector, made by
    ``model``) in the session's agency, best first; ``exclude``\\ d People are left out."""
    params = parameters(
        session,
        query,
        embedding,
        model=model,
        k=k,
        exclude=exclude,
        scoring=scoring,
        method=method,
    )
    session.execute(SET_EF_SEARCH)
    rows = session.execute(SEARCH, params).tuples().all()
    return _hits(list(rows))


async def search(
    db: AsyncSession,
    query: str,
    embedding: list[float],
    *,
    model: str,
    k: int,
    exclude: Collection[uuid.UUID] = (),
    scoring: PersonScoring = "max",
    method: SearchMethod = "hybrid",
) -> list[SearchHit]:
    """:func:`search_sync` for an ``AsyncSession`` (the API)."""
    params = parameters(
        db,
        query,
        embedding,
        model=model,
        k=k,
        exclude=exclude,
        scoring=scoring,
        method=method,
    )
    await db.execute(SET_EF_SEARCH)
    rows = (await db.execute(SEARCH, params)).tuples().all()
    return _hits(list(rows))
