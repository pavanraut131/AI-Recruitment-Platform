# Evaluations

Measurements of HireFlow's AI features on fictional data with known right answers (spec
[EPIC-06-08 §11](../specs/EPIC-06-08-agentic-talent.md#11-evaluation-and-observability)). One file
per run on the real model, named `<what>-<YYYY-MM-DD>.md`.

## Talent search (E6-05)

**The golden set:** 144 fictional People in their own agency ("Golden Test Agency", slug
`golden`), from `backend/app/devtools/golden_data.py`.
- **People:** three for each of 8 domains × 6 roles: a junior, a mid-level and a senior one.
- **Phrasings:** each (domain, role) is written three ways. One résumé names the domain
  ("payments platform"); the other two use synonyms ("card processing", "merchant
  settlement").
- **Queries:** 40, graded by construction. A Person scores 2 with every fact the query asks
  for, 1 with some, 0 with none.
  - 14 name the facts (*words*);
  - 13 describe them in words no résumé uses (*paraphrase*);
  - 13 list technologies (*skills*).

**The metrics**, for word search alone (`text`), vector search alone (`vector`) and the
product's fusion (`hybrid`), each with both ways of scoring a Person (`max`: the best chunk;
`top3_sum`: the sum of the best three):
- **recall@10:** the share of fully relevant People in the top 10, out of at most 10.
- **MRR:** 1 / the rank of the first fully relevant Person.
- **nDCG@10:** the order of the top 10, with partly relevant People counting a little.

### Running it

```bash
make eval-search                        # the stack's AI_PROVIDER must be fake
make eval-search EVAL_PROVIDER=gemini   # the owner's key; the stack must run AI_PROVIDER=gemini
```

The first run loads the golden set through the API and the workers. Its 144 résumés are
extracted, matched and embedded by the stack's provider. After switching providers, reload it
with `docker compose exec backend python -m app.devtools.golden_talent --reset`. Expect about
144 extraction and 144 scoring calls, 144 embedding requests for the People and 40 for the
queries.

The command prints a Markdown table. The full report, including every query, is in
`backend/eval-search-<provider>.json` (gitignored).

Two loads of the set give slightly different numbers. The search breaks ties between equally
close chunks by chunk id, and the ids are new on every load. With the fake provider ties are
common and the numbers move by a few hundredths. With a real model exact ties are rare. Through
the API, the fake's numbers also differ from CI's: the PDF wraps long job lines, and the fake
extraction keeps only a role line's first part. A real model reads the whole line.

### What CI checks

`tests/talent/test_search_quality.py` loads the golden set in-process with the **fake** provider
and requires every number to equal `backend/app/devtools/search_baseline_fake.json` (within
0.001). A lower number fails the test as a regression. A higher number is welcome, but it must be
committed: run `UPDATE_SEARCH_BASELINE=1 pytest tests/talent/test_search_quality.py` and commit
the file.

The fake numbers test the plumbing, not quality. The fake's vectors only count shared words, so
neither side finds the paraphrases, and word search scores 0 on them by construction.

### Runs

- [2026-12-23](search-2026-12-23.md): `gemini-embedding-2`, embeddings only. Hybrid recall@10
  0.949; person scoring `max`.

### Loading without the extraction quota

`python -m app.devtools.golden_talent --reset --in-process` skips the upload. The fake provider
extracts the résumés' text, and the stack's provider embeds the chunks, paced at
`INDEX_BACKFILL_PEOPLE_PER_MINUTE`, waiting out quota errors. This measures the embedding model's
search without about 288 extraction and scoring calls. Gemini's free tier cannot take those as
144 simultaneous uploads.

### Writing up a real-model run

Add `search-<date>.md` with:
- the table and the embedding model;
- the stack's commit;
- the decision on person scoring (`max` or `top3_sum`), from hybrid's recall@10 and nDCG@10;
- whether hybrid beats both single methods;
- the recall@10 bar proposed for spec §16 (10).
