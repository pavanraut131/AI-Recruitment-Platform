# Runbook · Scores, integrity checks and the decision log (EPIC-07 part 1, E7-09)

How to operate scoring as E7 part 1 left it: every upload to a campaign is judged against the campaign's brief, with a verdict and a quote per requirement, and code computes the score. Spec: [EPIC-07](../specs/EPIC-07-defensible-scores.md) (§5 the brief, §6 scoring, §7 integrity checks, §9 people decide, §11 evaluation, §13 rollout). Decision: [ADR 0015](../adr/0015-scores-from-verified-requirement-verdicts.md). Code: `backend/app/modules/ingestion/` (`scoring.py`, `briefs.py`, `integrity.py`, `pdf.py`) and `backend/app/modules/hiring/scoring.py` (the formula); their docstrings hold the details.

**Contents:** [1. What runs where](#1-what-runs-where) · [2. After deploying: check stored resumes](#2-after-deploying-check-stored-resumes) · [3. A campaign's brief](#3-a-campaigns-brief) · [4. Rescoring](#4-rescoring) · [5. Integrity flags](#5-integrity-flags) · [6. Blind review](#6-blind-review) · [7. The decision log](#7-the-decision-log) · [8. Measuring scoring](#8-measuring-scoring) · [9. Logs](#9-logs)

## 1. What runs where

| Piece | Where | Notes |
|---|---|---|
| Reading the PDF, hidden text left out, the integrity record | `worker_extract`, queue `extract_queue` (`ingestion.extract_resume`) | No model call unless the PDF is a scan (then OCR, which reads only what is visible) |
| Extraction, then scoring | `worker_ai`, queue `ai_queue` (`ingestion.process_candidate_ai`) | Two model calls per upload: extraction and scoring |
| Reading a campaign's brief | `worker_ai` (`hiring` queues `BRIEF_TASK`) | Once per version of the role, description and required skills; retried, then `failed` |
| Rescoring | `worker_ai` (`RESCORE_TASK`) | Only when a person asks (section 4) |
| Checking resumes stored before E7-04 | `python -m app.modules.ingestion.check_integrity`, by hand | Once per environment (section 2) |

Scoring's model calls are metered in `ai_usage_daily`, like indexing, and count against the agency's quota. A quota error is retried by the task after the provider's delay.

## 2. After deploying: check stored resumes

Resumes stored before E7-04 have no integrity record. Run the check once on each environment (spec §7.4, §13):

```bash
docker compose exec backend python -m app.modules.ingestion.check_integrity --dry-run   # counts only
docker compose exec backend python -m app.modules.ingestion.check_integrity             # every agency
docker compose exec backend python -m app.modules.ingestion.check_integrity --agency northbank
```

It reads each stored PDF, with no model call, and prints per agency: checked, hidden text removed (extraction cleared, so the next scoring extracts again), flagged for hidden text and for instructions, and without a readable PDF. Skipping it is safe: the AI task and the rescore check a resume without a record first (the guard), so nothing unchecked reaches a model. A resume whose PDF is missing can't be scored again until it is uploaded again.

## 3. A campaign's brief

The campaign page shows the brief (must-haves, nice-to-haves, minimum years, what was set aside as a protected attribute) and its status: `reading`, `ready` or `failed`.

- **`failed`:** the model couldn't be reached after the task's retries. Scoring keeps the last good version; a campaign with none scores against the **fallback**, built by code from the required skills (model `fallback`). No upload waits on the brief or fails because of it (spec §5.2).
- **To read it again:** edit the role, description or skills. Each change is a new version; scores against an older version show "Scored against earlier requirements" with Rescore.
- **A wrong reading** (a must-have that isn't one, a protected sentence kept): fix the description and save. Editing the must-haves directly is in the backlog.

## 4. Rescoring

Nothing is rescored automatically: rescoring spends the agency's quota, and an older score is what the recruiter saw when deciding (spec §14, decision 3).

- **One:** Rescore on the review panel, for an older score ("Older score: no evidence") or a stale one. `POST /applications/{id}/rescore`.
- **Many:** "Rescore N" on the Candidates tab, for the selection or every older or stale score. The confirmation shows the count and the model calls (two for a resume that must be extracted again). `POST /campaigns/{id}/applications/rescore`.
- Each rescore writes a new assessment; the old one stays in the decision log. A rescore of a resume whose PDF is gone is skipped and keeps the old score (`rescore_skipped`, `pdf_missing`). After three quota retries it gives up without changing anything (`rescore_failed`).

## 5. Integrity flags

- **`hidden_text`:** the PDF holds text a reader can't see (white on nothing, 1-point, off the page, invisible render mode, fully transparent). It was left out of the text the model read, and the review panel shows it.
- **`instructions`:** a line reads as an instruction to an AI or a screener ("Ignore all previous instructions…"), hidden or visible. Visible text stays in the text: a person reading the PDF sees it too.
- **A scan** is recorded as not checked (`reason: scanned`): OCR reads only what is visible, so nothing hidden reaches the model, but nothing can be flagged either.

A flag never changes a score or a stage. A reviewer dismisses it with an optional note (`flag_dismissed` in the decision log). White text on a dark sidebar or band, light-grey and small design text are visible and never flagged; if a template is flagged wrongly, keep its PDF: it is a fixture for `tests/ingestion/test_integrity.py`.

## 6. Blind review

- **Turning it on:** Settings → Agency, "Blind review for new campaigns" (owners), or the "Blind review" box on a campaign's form or Brief tab. An existing campaign keeps its setting when the agency default changes.
- **What it hides:** every campaign response of spec §9.5 shows "Candidate 4F2A" instead of the name, with no contact details, links or PDF, until a reviewer chooses "Show identity". That reveals the candidate to that user only and records `identity_revealed`, once per user and candidate.
- **What it doesn't:** the decision log, the Person page, search and the Talent page (a bias control for a campaign's review, not a secrecy guarantee, §14 decision 13).

## 7. The decision log

Settings → Decision log, for owners and admins (`audit:read`): every score (model, prompt and brief versions, verdicts, quotes, tokens) and every human action (stage changes with who and when, "not a fit" with its reason, category changes, dismissed flags, reveals, rescore requests). Nothing on the page writes.

**Disagreement:** the share of decisions in the last 30 days that went against the AI's category (a weak or low match moved on, a strong match marked not a fit), with the 30 days before. **Watch for zero:** at least 10 decisions in 30 days and none against the AI may mean people accept the ranking without reading the evidence (automation bias, spec §9.4); the page says so.

The tables are append-only (`application_assessments`, `application_events`), under RLS. Retention and exports are E7 part 2's.

## 8. Measuring scoring

Run the scoring eval after any change to the scoring prompt, the model (`GEMINI_MODEL`), the passages, the quote check or the weights ([docs/evals/README.md](../evals/README.md#scoring-e7-09)):

```bash
cd backend && python -m app.devtools.eval_scoring --expect-provider fake        # no key, seconds
make eval-scoring EVAL_PROVIDER=gemini SCORING_EVAL_FLAGS="--out eval-scoring.md"  # about 120 requests
```

Then move the report to `docs/evals/scoring-<date>.md`. CI runs it on the fake provider (`tests/devtools/test_eval_scoring.py`).

## 9. Logs

Each line carries `resume_id`, `campaign_id` and `agency_id` where they apply; the structlog JSON is in `docker compose logs worker_extract worker_ai`.

| Event | Meaning |
|---|---|
| `pdf_read` | `chars`, `hidden_runs`, `pages_with_hidden_text` |
| `text_extracted` | `integrity_flags` of the upload |
| `scoring_started` / `scoring_complete` | `brief_version`; then `score`, `category`, `quotes`, `quotes_dropped` |
| `brief_unread_for_scoring` | Reading the brief failed during an upload: scoring used the newest version or the fallback |
| `campaign_brief_read` / `brief_retry_scheduled` / `brief_quota_retry_scheduled` | The brief task |
| `integrity_unchecked` | The guard found no readable PDF: the upload is marked failed, no model called |
| `application_rescored` / `rescore_skipped` / `rescore_failed` | The rescore task |
