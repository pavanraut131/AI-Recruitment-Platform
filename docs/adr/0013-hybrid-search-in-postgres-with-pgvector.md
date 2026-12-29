# 0013 · Hybrid talent search in Postgres: pgvector and full-text search, fused with Reciprocal Rank Fusion
**Status:** accepted (E8-08, 2026-12-29)  ·  **Date:** 2026-12-11

## Context
E6 makes the talent pool searchable by meaning as well as by words ([spec §6](../specs/EPIC-06-08-agentic-talent.md#6-talent-search-e6)), and E8's rediscovery agent retrieves candidates through the same search. We need somewhere to keep embeddings and a way to combine them with keyword matching.

The forces:
- **Tenant isolation is non-negotiable.** Every row the product stores is under Postgres row-level security ([ADR 0009](0009-tenant-isolation-row-level-security.md)), and the isolation suite proves it. A second data store would need its own isolation, its own proof, and its own copy of every deletion.
- **$0 and one 12 GB arm64 VM** ([ADR 0011](0011-hosting-on-one-vm-with-compose.md)). The stack already uses about 4–5 GB.
- **The scale is small:** thousands to tens of thousands of chunks per agency; tens of agencies at first. Exact terms matter in recruitment ("C++", "Node.js", a certification), and so do paraphrases ("card processing" for payments).
- **The database image is already `pgvector/pgvector:pg16`**, unused until now. pgvector 1.0.0 shipped on 2026-12-08, with iterative HNSW scans on by default, which addresses filtered vector queries.
- **One person operates it.**

## Decision
- **Embeddings live in Postgres**, in `profile_chunks` next to the People they describe, as `halfvec(768)` with an HNSW index (`m` 16, `ef_construction` 64, `ef_search` 100 per query). Gemini's `gemini-embedding-2` at 768 dimensions produces them; the model's name is stored per chunk.
- **Full-text search in the same table:** a generated `tsvector` combining unstemmed, normalised technology terms (`simple`) and stemmed prose (`english`), with a GIN index. Terms such as "C++" are normalised in the application before Postgres tokenises them.
- **Hybrid retrieval in one SQL statement:** the top 100 by vector distance and the top 100 by text rank, fused with **Reciprocal Rank Fusion** (k = 60) and grouped by Person.
- **Under RLS like everything else**, with an explicit agency predicate as well, so the full-text side stays a filter over one agency's rows (text-search operators are not leakproof, so their GIN index is not used under a policy).
- **No reranker in v1**; a CPU cross-encoder is the first candidate if the golden set shows weak precision.
- **Measured:** a generated golden set with relevance known by construction; recall@10, MRR and nDCG@10 in CI with deterministic fake embeddings, and on the real model on demand.

## Alternatives considered
- **A dedicated vector database** (Qdrant, Weaviate, Milvus; or a hosted one such as Pinecone). Better tooling and filtered-search engines, but one more service in 12 GB, a second store for tenant isolation (collections or payload filters, outside our RLS proof), double writes and deletes on every profile change, and for the hosted ones a new processor of candidate data. Not justified at tens of thousands of vectors per agency.
- **Vectors only, no keyword search.** Simpler, but embeddings blur exact terms: "C#" and "C++", or a specific certification, are where recruiters need precision.
- **Keyword search only, improved.** Cheap and exact, but misses paraphrases, which is the point of rediscovery.
- **Elasticsearch or OpenSearch** with BM25 and vectors. Strong hybrid search, but the heaviest service we could add (a JVM, gigabytes of heap) and the same second-store problems.
- **`vector(3072)` at full size.** HNSW can't index `vector` above 2,000 dimensions, and Google's own figures show 768 dimensions within 0.2 MTEB points of 1,536. `halfvec(768)` costs a quarter of the memory; moving up later is a re-embed.
- **Score normalisation and weighted sums** instead of RRF. Needs tuning per query type; RRF needs none and is the usual baseline.

## Consequences
- **Easier:** one store, one isolation model, one backup, transactional consistency between People and their chunks (a cascade deletes chunks with a Person), and search is plain SQL that the owner can `EXPLAIN`.
- **Harder:** Postgres does more work on the same VM; index builds need `maintenance_work_mem` and shared memory sized for them. Tuning HNSW is ours to do.
- **Watch:**
  - query plans as the application role under RLS, as agencies grow (the GIN caveat);
  - recall for small agencies in a shared HNSW index (per-agency partial indexes or list partitioning are the next step);
  - the embedding model's lifecycle: `embedding_model` per chunk and a `reindex` command make a model change a backfill, not a migration;
  - the Postgres image: pin a tag with a fixed Debian base (the floating `pg16` tag moved to Trixie with pgvector 1.0).

## Implementation notes (E6-01 to E6-07)
- **As decided:** `profile_chunks` holds `halfvec(768)` from `gemini-embedding-2` with an HNSW index, a generated `tsvector` (normalised technology terms plus English prose) with a GIN index, and the model's name per chunk (`gemini-embedding-2@768`). It is under agency RLS and the isolation suite. One SQL statement fuses the top 100 of each side with RRF (k = 60), then groups by Person (`app/modules/talent/search.py`). The Postgres image is pinned to `pgvector/pgvector:1.0.0-pg16-bookworm` in every Compose file and in CI.
- **Learned about the plan (E6-04):** the vector side must order by the distance alone, to a parameter. `ORDER BY distance, id`, or a vector held in a CTE, turned the HNSW scan into a sequential scan. Under RLS, as the application role, the full-text side filters the agency's chunks sequentially (the GIN caveat). On the seed (3,232 chunks) the statement takes p50 8 ms and p95 21 ms.
- **Measured (E6-05):** on the golden set with `gemini-embedding-2`, hybrid recall@10 is **0.949** on all queries and **0.842** on paraphrases. Vector alone scores 0.946 and words alone 0.496 (0 on paraphrases). The bar is ≥ 0.9 and ≥ 0.8 (spec §16 (10)). A Person is scored by their best chunk (`max`; `top3_sum` scored 0.789). CI holds the fake provider's numbers to a committed baseline. [docs/evals/search-2026-12-23.md](../evals/search-2026-12-23.md).
- **No reranker,** as decided: on the real model, precision gives no reason for one yet.
- **The model's lifecycle** is a backfill, not a migration: `python -m app.modules.ingestion.reindex --model <old>`, and search reads only chunks of the configured model ([runbook](../runbooks/agents.md#5-re-indexing-after-a-model-change)).
- **Indexing** runs after each processed upload and once per agency when `semantic_search` is turned on. Only changed chunks are re-embedded, and a second full run made no embedding request. The agency's flag guards it, and a paid-tier guard protects real agencies (E6-07).
- **Still to watch:** recall for small agencies in the shared HNSW index, and the plans as agencies grow. Both are in the backlog.
