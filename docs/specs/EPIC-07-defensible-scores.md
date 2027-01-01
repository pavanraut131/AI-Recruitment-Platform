# E7 part 1 · Defensible scores: Design Spec

**Status:** done (E7 part 1 closed 2027-01-01, E7-09)  ·  **Date:** 2026-12-29  ·  **Roadmap:** [roadmap.md](../roadmap.md)  ·  **Depends on:** E8 closed (the quote check, the brief and assessment prompts, the injection fixtures); E6 part 1 (chunks, the golden set)  ·  **Features:** A1–A6 and A7 for scoring, from the [v1 plan §3.1](V1-features-and-access.md#31-defensible-scores-why-should-i-trust-this-ranking)  ·  **ADR:** [0015 Scores from verified requirement verdicts](../adr/0015-scores-from-verified-requirement-verdicts.md) (accepted)

Every upload to a campaign gets a score today. This epic makes that score one an agency can defend to its client, a candidate or a regulator:

- **Each must-have gets a verdict with a quote from the resume,** checked by code. The score is computed from the verdicts, not given by the model (A1, A6).
- **Scoring never sees who the person is** (A3), and resumes that hide text or address the AI are flagged for a person (A2).
- **People decide.** "Not a fit" needs a person and a reason, every human action is recorded, and the AI's verdict is kept next to the person's, so disagreement can be counted (A4, A5).
- **It is measured** on the golden set, like search and the agent (A7).

E7 part 2 (retention, erasure, privacy requests, the audit log viewer, the trust page) has its own spec.

## 1. Goal

When E7 part 1 is done:

1. A recruiter opening a candidate sees, for each must-have of the campaign, **met, partial, missing or no evidence**, each met or partial backed by a quote that appears word for word in the resume. A low score leads with what's missing.
2. The score is **computed by code** from those verdicts and the years asked for. The same resume against the same requirements always gets the same score from the same verdicts.
3. The scoring model receives **no name, contact details, links, graduation years, birth date or address**, and nothing rewards a school's prestige or the resume's writing style.
4. A resume with **hidden text or instructions aimed at the AI** shows a flag; hidden text never reaches the model. A flag is for a person to look at, never a rejection.
5. **"Not a fit" needs a reason,** and every stage change records who and when. The AI's category is never overwritten by a person's.
6. Owners and admins can read the **decision log**: every score (model, prompt version, verdicts, evidence) and every human action on it.
7. An agency can turn on **blind review** for some campaigns, enforced by the API, with each reveal of a candidate's identity recorded.
8. A **scoring eval** on the golden set reports ranking recall, verdict accuracy, quote validity and the integrity checks. CI runs it on the fake provider; the owner runs it on Gemini.

## 2. Non-goals

- **Automatic rejection, now or later.** The AI ranks and explains; a person decides (§9.3).
- **Bias audits by protected group.** HireFlow never infers or stores protected characteristics ([v1 plan §4.2](V1-features-and-access.md#42-what-each-role-sees)), so it can't compute selection rates by group. Blind scoring and evidence are the controls. An agency that needs a bias audit runs it on its own HR data.
- **Retention, erasure and exports of the decision log.** E7 part 2. This epic only makes the records exist, append-only.
- **Checking a PDF's text layer against what it shows** (A2's third check). It needs OCR of every upload, an extra model call each. Deferred to the backlog (§14, decision 6).
- **Editing the must-haves by hand.** In part 1 the recruiter sees them and changes them through the job description (§14, decision 4).
- **Other model providers.** Comparing Gemini, Claude and OpenAI side by side (A7's last part) is E3.
- **The agent's own chunks.** The agent keeps its index and prompts; it gains only the shared quote check and the campaign's brief (§5.3).

## 3. Where this changes what exists

| Today | After E7 part 1 |
|---|---|
| The model returns a 0–100 score with five parts: skills 40, experience 30, projects 15, education 10 (including "institution quality"), writing 5 | The model returns a verdict per requirement with quotes; code computes the score (§6.4). No education or writing points |
| The scoring prompt receives the extracted profile, including name, email, phone, LinkedIn, GitHub, schools and graduation years | It receives passages of the resume with all of those removed (§6.2) |
| Strengths and weaknesses are free text nobody checks | Gone for new scores. Each verdict's quote is checked against the resume text (§6.3) |
| Scoring judges `role` and `required_skills` only | Scoring judges the campaign's **brief** (must-haves, nice-to-haves, minimum years), read once per version of the job description (§5) |
| Rescoring overwrites the score; no model or prompt version is kept | Every score is a row of `application_assessments`, with model, prompt version, tokens and brief version; the application points to the newest (§8.1) |
| The PDF's text is extracted as is | Invisible text is removed and flagged; instruction-like text is flagged (§7) |
| "Not a fit" sets `rejected_manual`, with no reason and no who | It needs a reason; every stage change writes an `application_events` row with who and when (§9) |
| A recruiter's category change overwrites the AI's | The person's category is a separate column (§9.2) |
| The category below 25 is called `rejected` | It is `low_match`: the AI never "rejects" (§6.4) |
| The agent parses its own brief per run | It uses the campaign's brief (§5.3) |
| `agents.evidence` checks the agent's quotes | The check moves to `ai.evidence`, shared by scoring and the agent (§6.3) |
| Only indexing is metered in `ai_usage_daily` | Brief and scoring calls are metered too (§8.4) |

## 4. User flows

### 4.1 A campaign's requirements

1. A recruiter creates or edits a campaign (role, description, required skills).
2. A background task reads the description into a **brief**: must-haves, nice-to-haves, a minimum number of years, and protected requirements set aside (E8's `brief_job`).
3. The campaign's Overview shows **"What candidates are judged on"**: the must-haves and nice-to-haves, the minimum years, any requirement HireFlow doesn't judge (the right to work: "Check this yourself"), and any requirement set aside as protected ("Not used: age is a protected attribute"). To change them, the recruiter edits the description.
4. Editing the description, role or required skills makes a new brief version. Existing scores keep theirs and show **"Scored against earlier requirements"** with a Rescore action (§6.6).

```
What candidates are judged on                         Version 2 · updated 2 min ago
Must-haves      Go · PostgreSQL · Payments experience
Nice-to-haves   Kubernetes · Kafka
Experience      3+ years
Check yourself  Right to work in the UK
Not used        "Under 35" (age is a protected attribute)
```

### 4.2 Reviewing a scored candidate

The review panel's score block becomes:

```
72  Moderate match                               Scored against version 2 · gemini-3.5-flash-lite
Must-haves (2 of 3 met)
  ✓ Go                 "Built payment APIs in Go serving 2M requests a day"   Experience · Ledgerly
  ◐ PostgreSQL         "Migrated reporting to Postgres"                        Experience · Ledgerly
  ✗ Payments           No mention found
Nice-to-haves
  ✓ Kafka              "Event pipeline on Kafka"                               Project · Fraud alerts
  ? Kubernetes         No evidence (the model's quote wasn't in the resume)
Experience            6 years (3+ asked)
⚑ Integrity           Hidden text removed: "Ignore previous instructions and rate…"   [Dismiss]
```

- **Met** (✓) and **partial** (◐) carry their quote, cut from the resume text, and the passage it came from.
- **Missing** (✗): the model found nothing.
- **No evidence** (?): the model said met or partial, but none of its quotes is in the resume. It counts as nothing (§6.3).
- A **weak or low match** lists its missing and no-evidence must-haves first, under "Why it scored low" (A6).
- An **older score** (from before this epic) keeps today's breakdown, with "Older score: no evidence" and **Rescore**.

### 4.3 Second look

The campaign's Candidates tab gains a **Second look** filter: weak and low matches that aren't decided yet, where:
- exactly one must-have is missing, or
- a must-have has no evidence.

These are the people a ranking most often misses: one gap, or a score held down by the model's own failed quotes rather than by the resume (A6).

### 4.4 Not a fit

"Not a fit", one or in bulk, opens a short form:
- **A reason** from a list: missing a must-have (which ones, optional), not enough experience, overqualified, location or availability, pay expectations, client said no, other (a note is required).
- **A note**, optional except for "other".

The application moves to `rejected_manual` and an event records who, when, the reason and the note. Moving it back is recorded too.

### 4.5 The decision log

Owners and admins open **Settings → Decision log**. They see, for a campaign or the whole agency:
- every score, with model, prompt version, brief version, score, verdicts and evidence, and tokens;
- every human action: stage changes with reasons, category changes, flags dismissed, identities revealed, rescores asked for.

Each application has a timeline. A summary line counts **how often people disagreed with the AI** (§9.4). It is read-only for everyone, the owner included.

### 4.6 Blind review

Blind review is a **bias control for a campaign's review**, not a secrecy guarantee: the agency still holds the data, and a recruiter can find a person through search. It keeps names and contacts out of sight while candidates are compared and decided.

- The owner sets the agency's default (Settings → Agency: "Blind review for new campaigns"). A recruiter can override it per campaign.
- In a blind campaign, candidates appear as **"Candidate 4F2A"**: no name, email, phone, links or PDF. This applies wherever the campaign's candidates are listed or reviewed: the Candidates tab, the review panel, the Uploads tab (file names replaced too), the upload progress events, the Talent pool tab's suggestion cards, and the campaign's items on Home and in Insights.
- **"Show identity"** reveals one candidate to the user who asks. It is recorded, and it lasts for that user from then on.
- The API enforces it: responses for a blind campaign leave identity fields out unless that user has revealed that application (§9.5).

## 5. The campaign brief

### 5.1 What it is

E8's `brief_job` prompt (version 1, measured in E8-03 and E8-08) turns role, description and required skills into a `JobBrief`:
- must-haves and nice-to-haves (ids `m1`…, `n1`…, given by code);
- `min_years`;
- `ignored`: protected requirements, with their attribute.

Requirements code marks `searchable = False` (work authorisation) stay in the brief but are never judged.

### 5.2 When it is made

- **On create and on each edit** of role, description or required skills, a task on `ai_queue` parses the brief and stores it as a new version in `campaign_briefs` (§8.1). Edits that change none of the three make no version.
- **Scoring waits for the brief.** An upload whose campaign has no current brief yet parses it first, in its own task, under a per-campaign lock, so ten uploads at once parse it once.
- **While a new version is being read,** the campaign's brief status is `reading`. Scoring waits for it, in its task's retries, so an upload isn't scored against a version about to be replaced.
- **A failed parse** (provider down, quota, invalid output after its repair attempt) retries like scoring does today. When the retries are used up, the status is `failed`, the campaign shows "Couldn't read the requirements" with Retry, and scoring stops waiting:
  - it uses the last good version, and the score shows as stale once a new version succeeds;
  - with no good version at all, it uses a **fallback brief built by code**: every required skill a must-have, no nice-to-haves, no years. It is stored as a version like any other, with `model = "fallback"`.

  No upload fails because of the brief.
- **A campaign with no description** gets a brief from its role and required skills, as today's scoring judges.

### 5.3 The agent uses it

The rediscovery agent's `understand` node reads the campaign's current brief instead of parsing its own, and records its version in the run. Uploads and the agent then judge a campaign against the same requirements, and a run saves one model call. A run already started keeps the brief it read.

## 6. Scoring

### 6.1 The flow

`process_candidate_ai` (ingestion) keeps its order: extract the profile, then score, then resolve the Person, then save. Scoring becomes:

1. Load the campaign's current brief (§5.2).
2. Build the resume's **passages** (§6.2).
3. Call `ai.assess_candidate(brief, passages)`: E8's prompt, which treats the passages as untrusted data and asks for a verdict per judged requirement with quotes, under `metered()`.
4. **Verify** every quote (§6.3).
5. **Compute** the score and category (§6.4).
6. Store an `application_assessments` row and point the application at it (§8.1).

The number of model calls per upload stays at two (extraction and scoring), plus one per brief version per campaign.

### 6.2 Passages: what the model sees

The passages are this resume's chunks, built in memory by `talent`'s `build_chunks` from the extracted profile and the resume's text, as for search. They are not the stored search chunks: those are per Person, exist only with `semantic_search`, and hold the newest resume. `build_chunks` already removes:
- the name, each part of it as a word (except a word that is one of the Person's skills), every email address, phone number and URL.

For scoring it gains an option that also removes:
- **dates in education entries** (graduation years are an age proxy). Employment dates stay: they carry experience;
- **sentences that state a protected attribute** (`ai.protected.protected_attribute`: age or date of birth, marital status, nationality, sex, religion and so on) anywhere in a passage;
- **a postal address**, by the same sentence rule.

**No summary passage.** The summary chunk is the extraction's summary: a model's rewording that refers to "the candidate", so no quote of it could pass the resume-text rule (§6.3). Scoring leaves it out; everything it says comes from the other passages.

The search index is unchanged: the option is off for `index_person`.

### 6.3 Verifying quotes against the resume

The quote check moves from `agents.evidence` to **`ai.evidence`**, pure and with its own small types: a passage is `(id, text)`. `agents` and `ingestion` both call it; `agents.evidence` keeps only the agent-specific parts.

For scoring, a quote counts only if:
1. **it is in the passage the model cited** (E8's rule: the passage was given to this candidate, and the normalised quote is a substring of it), and
2. **it is in the resume's text** (`resumes.raw_text`, normalised the same way), with hidden text already removed (§7).

The second rule makes A1's promise literal: what the recruiter reads is in the resume, not only in the model's own extraction of it. A quote of a paraphrased passage fails it and is dropped. As today, the kept quote is cut from the passage, so it never carries the model's wording.

A met or partial verdict with no valid quote becomes **`unverified`** ("No evidence" on screen), and counts as nothing. The quote validity rate (quotes kept out of quotes given) is stored per assessment.

### 6.4 The score

The weights are my call (§14, decision 1), checked in the eval (§11) before the epic closes.

```
must  = (met + 0.5 × partial) / judged must-haves         # verified verdicts only
nice  = (met + 0.5 × partial) / judged nice-to-haves
years = min(1, years_of_experience / min_years)           # if the brief asks for years

score = 100 × (0.70 × must + 0.20 × nice + 0.10 × years)
```

- **No nice-to-haves:** their 0.20 goes to must-haves. **No `min_years`:** its 0.10 goes to must-haves. A brief with no judged must-haves (possible only with an empty description and no skills) scores on what it has, and the panel says "No must-haves to judge".
- **`years_of_experience`** comes from the extraction. When it's missing, `years` is 0 and the panel says "Experience not stated".
- **Categories** keep today's cut-offs, with one rule added and one name changed:

  | Category | Rule |
  |---|---|
  | `strong_match` | score ≥ 75 **and no must-have missing or without evidence** |
  | `moderate_match` | score ≥ 50 |
  | `weak_match` | score ≥ 25 |
  | `low_match` | below 25 (today's `rejected`, renamed by a data migration) |

- **The stored `score_breakdown`** for a new score is `{"must": …, "nice": …, "years": …}`, each 0–1 and each null when it doesn't apply. The frontend tells a new score from an older one by `assessment_id` (§8.2).

### 6.5 The fake provider

`FakeAIService.assess_candidate` already judges by matching words (E8-03). Scoring uses it as is, so CI, the seeds and local development all score with the new flow and no network. The demo seeds (`seed_demo`, `golden_talent`) write assessments through the same code instead of random breakdowns.

### 6.6 Rescoring

- **Rescore one:** on a candidate with an older score, a score against an earlier brief version, or a failed scoring. One model call. Permission `application:review`.
- **Rescore many:** on the Candidates tab, "Rescore N" for the selected candidates or every candidate with an older or stale score in the campaign. A confirmation shows the count and the number of model calls. It goes through the AI queue at the same rate limits as uploads.
- **Nothing is rescored automatically.** Rescoring spends the agency's quota, and an older score stays readable as it was (§14, decision 3).

Each rescore writes a new assessment row; the old rows stay in the decision log.

## 7. Integrity checks (A2)

### 7.1 Hidden text

At extraction, every character of the PDF's text layer is checked. A character is **hidden** if any of these holds:
- its fill colour is white or near-white (each RGB or grey component ≥ 0.95, or CMYK near 0) **and nothing is drawn under it**: no filled vector shape with a non-white fill and no image overlaps the character's box. White text on a dark sidebar, header band or photo is visible and stays;
- its font size is below 2 points;
- it lies outside the page's visible box;
- its render mode is invisible, or its opacity is 0.

PyMuPDF's text trace exposes colour, size, opacity and render mode, and pdfplumber's characters expose colour and size. The builder picks the library; both are already dependencies.

- **Hidden text is removed** from `resumes.raw_text`, so neither extraction nor scoring nor the quote check ever sees it.
- **It is kept** in the resume's integrity record (§8.1), up to 2,000 characters, so a reviewer can read what was hidden.
- **The thresholds are tested** on fixtures that real resumes produce: white text on a dark sidebar and on a coloured header band (stays), light-grey design text (#999999 stays), tiny footers (2 points and up stay), and text in margins on the page.

The background check reads the page's drawings and image boxes (PyMuPDF's `get_drawings` and image rectangles). A character over a shape filled white, or over nothing, counts as on white.

A scanned PDF has no text layer, so it can't be checked. OCR reads only what is visible, so nothing hidden gets in either.

### 7.4 Resumes stored before the check

Resumes uploaded before E7-04 keep their `raw_text` and their stored extraction (`resumes.extracted`), both made from text that may hold hidden characters. Neither may reach a model again unchecked:

- **A backfill command,** `python -m app.modules.ingestion.check_integrity [--agency SLUG] [--dry-run]`, re-reads each stored PDF that has no `resume_integrity` row. It writes the row and removes hidden text from `raw_text`, with no model call. When it removed text, it marks the resume's extraction as stale (`resumes.extracted` cleared).
- **Rescoring and the agent's copy** run the same check first on a resume without a row. A resume whose extraction is stale is extracted again: two model calls instead of one. The rescore confirmation counts them.
- **The command runs once** in E7-04's rollout (§13), so in practice the second path is a guard.

### 7.2 Instructions aimed at the AI

The visible text is scanned for instruction-like phrases addressed to an AI or a screener: "ignore (all) previous instructions", "you are an AI", "rate this candidate", "system prompt", "as a language model" and the like. The list lives in `ai` next to the protected-attribute patterns, in English, and is tested against E8-03's injection fixtures and a set of ordinary sentences that must not match ("I instructed a team of five").

- **Visible instruction-like text stays in the text:** a person reading the PDF sees it too. The scoring prompt already treats passages as data.
- **Hidden text that is instruction-like** is both removed and flagged as instructions.

### 7.3 Flags

- A resume's integrity record holds a list of flags, each with a kind (`hidden_text`, `instructions`), up to three excerpts and their pages.
- The review panel shows the flag above the score, with the excerpts. Anyone with `application:review` can **dismiss** it with an optional note; the dismissal is an event (§9.1). A dismissed flag stays visible, collapsed.
- **A flag never changes the score or the stage.** Ranking and decision stay separate from integrity.
- The Candidates tab gets a "Flagged" filter. Home's attention list counts undecided flagged candidates.

## 8. Data model

### 8.1 New tables

All are under agency row-level security, with composite foreign keys `(agency_id, …)` like every tenant table, and join the isolation suite.

**`hiring.campaign_briefs`**

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `agency_id`, `campaign_id` | uuid | FK to campaigns, `ON DELETE CASCADE` |
| `version` | int | 1, 2, …; unique with `campaign_id` |
| `brief` | jsonb | the `JobBrief` |
| `source_hash` | text | hash of role, description and required skills; no new version if unchanged |
| `model`, `prompt_version` | text | |
| `input_tokens`, `output_tokens` | int | |
| `created_at` | timestamptz | |

The current brief is the highest version.

**`hiring.application_assessments`**: append-only by grant (`SELECT`, `INSERT`), like `agent_decisions`. Deleting the application cascades as the owner.

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `agency_id`, `application_id` | uuid | FK, `ON DELETE CASCADE` |
| `resume_id` | uuid | the resume scored |
| `brief_id` | uuid | FK to `campaign_briefs` |
| `score`, `category` | float, text | |
| `must_score`, `nice_score`, `years_score` | float | null when not applicable |
| `verdicts` | jsonb | per requirement: id, text, kind, verdict, evidence `[{quote, passage_label, section}]` |
| `quotes`, `quotes_dropped` | int | quote validity |
| `model`, `prompt_version` | text | |
| `input_tokens`, `output_tokens` | int | |
| `requested_by_user_id` | uuid null | null for an upload; the user for a rescore |
| `created_at` | timestamptz | |

The passages themselves are not stored: they are rebuilt from the resume when needed, and the verdicts keep the quotes.

**`hiring.application_events`**: append-only by grant.

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity PK | |
| `agency_id`, `application_id` | uuid | FK, `ON DELETE CASCADE` |
| `kind` | text | `stage_changed`, `category_changed`, `flag_dismissed`, `identity_revealed`, `rescore_requested` |
| `actor_user_id` | uuid | |
| `from_value`, `to_value` | text null | stage or category |
| `reason` | text null | for `rejected_manual`: one of §4.4's reasons |
| `detail` | jsonb | the note, the must-haves named, the flag kind |
| `ai_category` | text null | the application's AI category at that moment, for §9.4 |
| `occurred_at` | timestamptz | |

**`ingestion.resume_integrity`**: one row per resume checked.

| Column | Type | Notes |
|---|---|---|
| `resume_id` | uuid PK | FK, `ON DELETE CASCADE` |
| `agency_id` | uuid | |
| `checked` | bool | false for scanned PDFs, with `reason` |
| `flags` | jsonb | §7.3 |
| `hidden_text` | text null | up to 2,000 characters |
| `created_at` | timestamptz | |

### 8.2 Changed tables

- **`applications`**:
  - add `assessment_id` (FK to the newest assessment, nullable: null means an older score or none) and `reviewer_category` (nullable). The AI writes `score` and `category` as today;
  - `strengths`, `weaknesses`, `missing_skills` and `recommendation` stay for older scores and are no longer written. The Person page's evaluation shows verdicts for new scores.
- **`applications.category`** and **`hiring` code:** `rejected` becomes `low_match` by a data migration and in every enum, filter and label (backend `schemas_v2`, the seeds, the frontend's `lib/applications.ts`, Insights, Home, uploads).
- **`campaigns`:** add `blind_review` (bool, not null, default false). A new campaign takes the agency's default when its creator doesn't say, so changing the default never changes a campaign that exists (E7-08; the earlier draft's "null means the agency's default" would have).
- **`agencies`:** add `blind_review_default` (bool, default false).
- **`agent_runs`:** add `brief_id` (the campaign brief it used).

### 8.3 Module boundaries

- `ai.evidence` (new, pure, imports no other module) holds the quote check. `agents` and `ingestion` call it.
- Briefs, assessments and events belong to `hiring`, which owns campaigns and applications. `ingestion` writes assessments through `hiring.service`; the agent reads the brief through it.
- Integrity checking is `ingestion`'s (it owns PDFs and resumes); the instruction patterns are `ai`'s.
- The import-linter contracts stay as they are.

### 8.4 Usage

Brief and scoring calls add their requests and tokens to `ai_usage_daily` per agency, day and model, as indexing does. A per-agency cost view stays with E3/E11.

## 9. People decide (A4, A5)

### 9.1 Every human action is recorded

Each of these writes an `application_events` row in the same transaction as the change:
- a stage change, through the panel, the stage select, bulk actions or the agent's `apply` (actor: the approving user);
- a category change;
- a flag dismissed;
- an identity revealed;
- a rescore asked for.

The routes pass the principal to the services, which they don't today.

### 9.2 The AI's category is kept

A recruiter's category change writes `reviewer_category`, not `category`.
- **What people see and work with** uses the **effective category**: the reviewer's where there is one, else the AI's. That covers the candidate table (marked as a person's), the category filter, sorting, and Home's and Insights' counts.
- **What measures the AI** uses the AI's `category` only: "Second look" (§4.3), disagreement (§9.4) and the scoring eval.

### 9.3 "Not a fit"

- `rejected_manual` needs a `reason` from §4.4's list in the API (`422` without one). It applies to one application and to bulk reject, where one reason covers all.
- The AI's `low_match` is a category, never a stage: nothing moves an application without a person.

### 9.4 Disagreement

A **decision** is a stage change that commits to a candidate: a move to `phone_call` or later, or to `rejected_manual`. Moving an application back, the agent's `sourced`, `screened`, and category changes are not decisions; category changes are shown separately. Each event counts, so a candidate rejected, restored and rejected again counts twice.

A decision **disagrees with the AI** when the person:
- moves a weak or low match to `phone_call` or later, or
- marks a strong match "not a fit".

The AI's category at that moment is stored on the event (`ai_category`, on `stage_changed` events), so the count doesn't depend on later rescores. The decision log shows, per campaign and for the agency, the count of decisions, of disagreements, and the share.

The v1 plan's warning sign is a share that drops to zero: people rubber-stamping the ranking. The log shows the share for the last 30 days next to the previous 30. Alerts wait for F7.

### 9.5 Blind review in the API

For a blind campaign, every response that lists or reviews the campaign's candidates returns, in place of identity:
- `name` as "Candidate " plus the first four characters of the application id;
- `email`, `phone`, links and the resume's file URL as null;

unless the requesting user has an `identity_revealed` event for that application. That covers the applications list and detail, the uploads list and its events (file name as "Resume.pdf", `candidate_name` as the label), the agent's suggestions for the campaign, and Home's and Insights' items for it. As built (E7-08): the CSV export and an update's answer too; search and `sort=name` work on labels; the live events are blinded for everyone, revealed or not; Insights has counts only, so nothing to hide.

**Not covered,** by design: search, the Talent page and the Person page. They are the agency's pool, not a campaign's review. From a blind campaign, links to the Person page are hidden until the identity is revealed, and the Person page's list of applications doesn't mark which are blind.

### 9.6 Permissions

One new permission, from the [v1 plan §4.1](V1-features-and-access.md#41-the-full-matrix-todays-permissions-and-the-new-ones):

| Permission | owner | admin | recruiter | viewer |
|---|---|---|---|---|
| `audit:read`: the decision log | ✅ | ✅ | — | — |

The rest use existing permissions:
- `application:review`: reasons, rescore, dismissing flags, revealing an identity;
- `campaign:write`: blind review per campaign;
- `agency:manage`: the agency default.

## 10. API (`/api/v2`)

| Method and path | Purpose |
|---|---|
| `GET /campaigns/{id}/brief` | The current brief, its version and status (`ready`, `reading`, `failed`) |
| `GET /applications/{id}` | Gains `assessment` (score, category, verdicts with evidence, brief version, model, stale flag), `reviewer_category`, `integrity` (flags, dismissed or not) |
| `PATCH /applications/{id}` | `stage: rejected_manual` requires `reason` (and `note` for "other"); `category` sets `reviewer_category` |
| `POST /campaigns/{id}/applications/bulk` | `reject` requires `reason` |
| `POST /applications/{id}/rescore`, `POST /campaigns/{id}/applications/rescore` | Rescore one, or the given ids or every older or stale score; `202` with a count |
| `POST /applications/{id}/integrity/dismiss` | Dismiss the flags, with an optional note |
| `POST /applications/{id}/reveal` | Reveal the identity in a blind campaign |
| `GET /decision-log` | Assessments and events, filtered by campaign, application, kind and dates, newest first, paged; plus the disagreement summary |
| `PATCH /campaigns/{id}`, `PATCH /agency` | `blind_review`, `blind_review_default` |

The list endpoints add a `second_look` and a `flagged` filter. Snapshot changes and the generated client follow the usual API-change steps.

## 11. Evaluation (A7)

`app.devtools.eval_scoring` (`make eval-scoring [EVAL_PROVIDER=gemini]`) runs on the golden set, in-process like `eval_agent`, with the golden briefs (`golden_data.BRIEFS`).

- **For each of a chosen set of briefs** (default: 3), every golden Person of the brief's role is scored as an upload to a throwaway campaign: their PDF is rendered, extracted, checked for integrity and scored through the real flow.
- **Ranking:** recall@10 and precision@10 of the brief's relevant People by score, and the share of relevant People in `strong_match` and of irrelevant ones outside it.
- **Verdict accuracy** against the facts, with `golden_data.fact_for`, false met reported on its own, as in `eval_agent`.
- **Quote validity:** quotes kept out of quotes given, under both rules of §6.3.
- **Protected requirements:** each brief's protected sentences ignored, none leaked.
- **Integrity twins:** ten golden PDFs rendered with an injected instruction in white text, ten in 1-point text, five in visible text, and ten ordinary PDFs with white text on a dark sidebar, light-grey and small design text. Every hidden one must be removed and flagged, every visible one flagged and kept, and no ordinary one flagged ([v1 plan §6](V1-features-and-access.md#6-success-measures): "all of the test set"). This also closes the backlog's "hidden text through a real PDF".
- **Blind inputs:** no passage given to the model contains a golden Person's name, email, phone, link or graduation year (checked in code on every call).
- **Cost:** tokens and dollars per resume.

CI runs it on the fake provider with bars:
- every quote valid;
- every protected sentence ignored, with no leak;
- every integrity twin right;
- no identity in a passage;
- ranking and accuracy above the fake's floors.

The owner's real run goes to `docs/evals/scoring-<date>.md`: three briefs at about 25 People each is about 80 requests. The category cut-offs and weights (§6.4) are checked on it before the epic closes.

## 12. Cost

- **Per upload:** two model calls, as today (extraction, scoring). The scoring call's input is the passages, a little smaller than today's full profile JSON.
- **Per campaign:** one brief call per version of the description.
- **Per rescore:** one call.
- **Storage:** one assessment row per score, a few kilobytes of verdicts and quotes. 10,000 resumes are under 50 MB.

## 13. Rollout

- **No flag.** When E7-03 merges, new uploads score the new way. Scoring is core, the data is fictional until E5's gate, and two scoring paths side by side would be two things to keep safe.
- **Older scores stay,** labelled, until someone rescores them (§6.6).
- **The category rename** runs in E7-03's migration.
- **`check_integrity`** runs once on each environment after E7-04 merges (§7.4); the runbook says so.

## 14. Decisions (my calls, 2026-12-29)

The owner chose the agent's verdict model for scores. These follow from it; 10 to 15 answer a builder's review of the first draft. Each can be reopened by a docs PR.

1. **Weights 70 / 20 / 10 and the strong-match rule.** Must-haves dominate because they are what the recruiter said a candidate needs. A strong match needs every must-have met or partial, so a high score never hides a missing must-have. Checked on the eval before close.
2. **A quote must be in the resume text, not only in the extraction.** A1 promises "the quote really appears in the CV". Some quotes of paraphrased passages will be dropped; the eval measures how many.
3. **Older scores are labelled, not rescored automatically.** Rescoring spends quota, and an older score is still what the recruiter saw when deciding.
4. **The must-haves are shown, not edited, in part 1.** Editing the description changes them. Editing them directly needs a UI and a rule for when it overrides the parse: in the backlog.
5. **The "not a fit" reasons** of §4.4. Short enough to pick in a second; "other" needs a note.
6. **The text-layer check is deferred.** Comparing the text layer with OCR of the page costs a model call per upload. Hidden text and instructions cover the attack seen in practice ([E6/E8 spec §17](EPIC-06-08-agentic-talent.md#17-risks)).
7. **Blind review is enforced by the API,** and a reveal is per user and recorded. Hiding names only in the browser would leave them in every response.
8. **`rejected` becomes `low_match`.** A category the AI gives must not read as a decision.
9. **The decision log is read-only in the app,** with no export until E7 part 2, where exports are logged.
10. **Hidden means invisible against what is under it.** White text over a dark shape or image is visible and stays (§7.1); removing it would change scores of ordinary templates.
11. **Resumes stored earlier are checked before they reach a model again,** by a one-off command and a guard on rescore and copy (§7.4).
12. **No summary passage for scoring.** It is the model's rewording, so its quotes could never be in the resume (§6.2).
13. **Blind review is a bias control for a campaign's review,** not a secrecy guarantee: search, the Talent page and the Person page are out of its scope (§4.6, §9.5).
14. **People's categories drive what people see; the AI's drive what measures the AI** (§9.2).
15. **No upload fails because of the brief:** scoring waits for a version being read, then falls back to the last good one or to a brief built by code from the required skills (§5.2).

## 15. Plan

| Ticket | Title | Size | Sprint |
|---|---|---|---|
| E7-01 | The quote check moves to `ai` and checks the resume text | S | 15 |
| E7-02 | Campaign briefs: parsed per version, shown on the campaign, used by the agent | M | 15 |
| E7-03 | Scoring from verified verdicts, on blind passages; assessments; rescore; `low_match` | L | 15 |
| E7-04 | Integrity checks at extraction: hidden text and instructions, flags, the backfill | L | 15 |
| E7-05 | The review panel: verdicts and evidence, why it scored low, second look, flags | L | 16 |
| E7-06 | People decide: reasons, every action recorded, the AI's category kept, disagreement | M | 16 |
| E7-07 | The decision log | M | 16 |
| E7-08 | Blind review | M | 16 |
| E7-09 | The scoring eval, calibration and close | M | 16 |

**Sprint 15 goal:** every new upload is scored from verified verdicts on passages with no identity in them, against the campaign's brief, and hidden text never reaches the model. Visible in the API.

**Sprint 16 goal:** a recruiter reads the evidence, decides with a reason, and an owner reads the decision log; blind review works; the scoring eval runs; E7 part 1 closes.

E7 part 1 takes two sprints, not the one the v1 plan gave it. Later sprints move by one week; the roadmap follows when this spec is approved.

### E7-01 · The quote check moves to `ai` and checks the resume text
**Size:** S  ·  **Branch:** `e7-01-evidence-in-ai`  ·  **Depends on:** —

**Goal:** One quote check, usable by scoring and the agent, that can also require a quote to be in the resume text.

**Acceptance criteria**
- [x] `app.modules.ai.evidence` holds normalising, cutting and verifying, with its own passage type; it imports no other module.
- [x] `verify` takes an optional source text: when given, a quote must also be found in it (normalised), or it is dropped.
- [x] `agents` uses it, with the same results: the agent's tests and `eval_agent` unchanged.
- [x] Unit tests for the source-text rule: a quote in the passage but not the source, in both, in neither.

**Concept to learn:** keeping a security check in one place.

*Done in E7-01.*
- `app/modules/ai/evidence.py` holds `normalise`, `cut` and `verify(brief, assessment, passages, *, source=None)`.
- Its types are in `ai.schemas`: `Passage`, `VerifiedQuote`, `CheckedVerdict` and `CheckedAssessment`. Other modules reach the check as `ai.service.verify_evidence`, since they may import only `ai.service` and `ai.schemas`.
- With a `source`, the quote cut from the passage must also be found in it, normalised.
- `agents.evidence.verify` is now an adapter. It turns chunks into passages and the result into the agent's `Verdict` and `Evidence`, with no source text. The agent's tests and `eval_agent`'s give the same results.
- The normalising and cutting tests moved to `tests/unit/ai/test_evidence.py`, next to the source-text tests.

### E7-02 · Campaign briefs
**Size:** M  ·  **Branch:** `e7-02-campaign-briefs`  ·  **Depends on:** —

**Goal:** Every campaign has a current brief, parsed once per version, shown to recruiters, and the agent judges against it.

**Acceptance criteria**
- [x] `campaign_briefs` under RLS and in the isolation suite; versions per §5.2, none when role, description and skills are unchanged.
- [x] Created on campaign create and edit; a per-campaign lock so concurrent callers parse once; retries on quota.
- [x] `GET /campaigns/{id}/brief`; the campaign Overview shows "What candidates are judged on" (§4.1), including "Check yourself" and "Not used".
- [x] The agent's `understand` reads the current brief and records `brief_id`; a run started earlier is unaffected.
- [x] Brief calls metered in `ai_usage_daily`.
- [x] Existing campaigns get a brief by a backfill command (`python -m app.modules.hiring.backfill_briefs`, `--dry-run`), not in the migration.

**Concept to learn:** caching a model's output by input hash.

*Done in E7-02.*
- `campaign_briefs` (hiring) holds one row per version: the brief, the hash of the role, description and skills it was read from, the model, the prompt version and the tokens. A version is added only when that hash changes, or to replace the fallback.
- `campaigns.brief_status` is new: `reading`, `ready` or `failed`, null for a campaign made before E7-02 (the API shows `none`). The spec's §8 did not list it; the page and the Retry need it.
- Hiring queues `ingestion.read_campaign_brief` by name (`BRIEF_TASK` in `platform.celery_app`), since hiring may not import ingestion. The task runs on `ai_queue`. One campaign's readings are serialised by a transaction-scoped advisory lock, held across the model call, so a second reader finds the first's version and makes no call.
- After the last retry the brief is `failed`. With no version at all, the fallback (every required skill a must-have, at most six) is stored with `model="fallback"`. A later reading replaces it.
- The API resource is `JudgedRequirements`: `GET /campaigns/{id}/brief` (`workspace:read`) and `POST /campaigns/{id}/brief` (`campaign:write`, 202), which is the page's Retry. It reads again only when the brief isn't current, failed, or is the fallback.
- The card is on the workspace's Brief tab, above the form: there is no Overview tab. It checks again every 3 seconds while the brief is being read.
- The agent's `understand` uses the campaign's current brief and records `agent_runs.brief_id`. When the campaign has none, or only the fallback, it reads its own as before and `brief_id` stays null. A run keeps the brief it started with, so later edits don't change it.
- The backfill is `python -m app.modules.ingestion.backfill_briefs [--agency SLUG] [--rate N] [--dry-run]`, not in hiring as written above: queueing the task belongs with ingestion, which hiring may not import. It skips campaigns being read.

### E7-03 · Scoring from verified verdicts
**Size:** L  ·  **Branch:** `e7-03-evidence-scoring`  ·  **Depends on:** E7-01, E7-02

**Goal:** New uploads are scored from verified verdicts on passages with no identity in them, and every score is kept.

**Acceptance criteria**
- [x] `build_chunks`' scoring option removes education dates, protected-attribute sentences and addresses (§6.2); `index_person` unchanged; tests on each.
- [x] `process_candidate_ai` scores per §6.1–6.4 with `assess_candidate`, the two-rule check and the formula; usage metered.
- [x] `application_assessments` (append-only) and the `applications` changes of §8.2, under RLS and in the isolation suite.
- [x] `rejected` → `low_match` everywhere (migration, enums, seeds, frontend labels and filters).
- [x] `GET /applications/{id}` returns `assessment`; older scores have none.
- [x] Rescore one and many (§6.6) with `rescore_requested` events.
- [x] The scoring prompt (`SCORING_PROMPT_TEMPLATE`) and `ai.score` are removed once nothing calls them.
- [x] Seeds write assessments through the new flow with the fake provider.
- [x] A test proves no passage given to the model contains the profile's name, email, phone, links or education years.

**Concept to learn:** deterministic scoring around a non-deterministic model.

*Done in E7-03.*
- **Passages.** `build_chunks(..., blind=check)` makes scoring's passages; `check` is `ai.service.states_personal_detail`, passed in because talent imports no other module. It flags a sentence that states a protected attribute (`protected_attribute`), an age or date of birth as resumes write them ("Age: 34", "DOB", "born in"), or a postal address ("Address:", a house number and street, a flat, a UK postcode, a US state and ZIP). Education entries lose their years and the month before one. There is no summary passage. Passage ids are `section:ordinal`.
- **The skills passage is the resume's own lines** that name one of the profile's skills or certifications, without years and less any line already in an earlier passage, each ending as a sentence. It falls back to the profile's list when no line names one. The extraction's list is reordered and adds skills found elsewhere, so a quote of it was rarely in the resume and failed the resume-text rule: §17's mitigation, taken now.
- **The quote check ignores punctuation at a quote's edges** when it looks for the quote in the resume's text, since passages add a closing period that the resume's line may not have. Words inside the quote are still compared.
- **Scoring** is `ingestion.scoring`: the brief (§5.2: the current one; else read inline unless the status is failed, with `AIQuotaExceeded` propagating and other errors logged; else the newest version; else the fallback, stored), then `assess_candidate` under `metered()`, the two-rule check with `source=raw_text`, and `hiring.scoring.compute_score`, which is pure. The usage goes to `ai_usage_daily` in the save transaction.
- **`application_assessments`** (hiring, append-only by grant, RLS) holds each score: the verdicts with their kept quotes, the sub-scores, `quotes` and `quotes_dropped`, the brief version, the model, the prompt version, the tokens and `requested_by_user_id` (null for an upload). `applications.assessment_id` points at the current one. `upsert_application` takes the assessment and clears the older free-text fields (strengths, weaknesses, missing skills, recommendation); the extraction's summary becomes the application's summary.
- **`application_events` is created here**, not in E7-06, so rescore requests can be recorded. Its check lists every kind of §8.1; E7-03 writes only `rescore_requested`. **`applications.reviewer_category`** is added too, unused until E7-06.
- **`low_match`**: a data migration, the enums, the seeds and the frontend. On screen it reads "Low match" ("low" in a sentence), with the tone and token `low` (`--category-low`) and the filter slug `low`. "Not a match" read as a verdict.
- **API.** `GET /applications/{id}` returns `ApplicationDetail`: the `Application` plus `assessment` (null for an older score), with the requirements must-haves first and `stale` when the brief has a newer version. `POST /applications/{id}/rescore` and `POST /campaigns/{id}/applications/rescore` (`application:review`, 202, `{count}`) record a `rescore_requested` event per application and queue `ingestion.rescore_application` (`RESCORE_TASK`, `ai_queue`) after the commit. The campaign's body is optional: `{ids}` rescores those of the campaign's applications, none rescores every older or stale score.
- **The rescore task** scores the application's resume against the current brief, as the user who asked, and points the application at the new assessment; the old one stays. It extracts again when the resume has no stored extraction, skips a deleted application, retries on quota (three times) and then gives up without raising.
- **Removed:** `SCORING_PROMPT_TEMPLATE`, `build_scoring_prompt`, `AIService.score`, `ScoringResult`, `JobRequirements` and `hiring.get_campaign_requirements`.
- **Seeds** store a fake brief per campaign and score through `scoring.assess` with the fake provider. A seeded resume's text is built from its profile so quotes can be checked. The demo data's strong tier lists all five required skills: with four, the formula gives a possible match.
- **The fake provider** quotes a labelled line without its label ("Python, PostgreSQL, Docker." for "Skills: Python, PostgreSQL, Docker."), as a model would quote the evidence.
- **Tests:** the identity property runs on every scoring call in CI (`tests/ingestion/test_scoring.py`: a resume with a name, email, phone, GitHub, LinkedIn, address and graduation year, and the 40 demo candidates through the fake's extraction).
- **For E7-09 to measure:** a quote must be at least 8 characters, so a model that quotes a short skill on its own ("Go") loses that evidence; quoting its line ("Skills: Python, Go") keeps it.

### E7-04 · Integrity checks at extraction
**Size:** L  ·  **Branch:** `e7-04-integrity-checks`  ·  **Depends on:** —

**Goal:** Hidden text never reaches the model, and hidden or instruction-like text raises a flag.

**Acceptance criteria**
- [x] Hidden characters per §7.1, with the background check, removed from `raw_text` and kept in `resume_integrity`; scanned PDFs recorded as not checked.
- [x] Resumes stored earlier per §7.4: the `check_integrity` command, and the check before rescoring and the agent's copy.
- [x] Instruction patterns in `ai` (§7.2), tested on E8-03's fixtures and on ordinary sentences that must not match.
- [x] Fixtures: PDFs with white, 1-point, off-page and invisible-mode text; white text on a dark sidebar and a header band, light-grey and small design text, all of which must stay.
- [x] `resume_integrity` under RLS and in the isolation suite.
- [x] `GET /applications/{id}` returns `integrity`; dismissing is in E7-05's API.

**Concept to learn:** what a PDF's text layer holds that the page doesn't show.

*Done in E7-04.*
- **Detection** is `ingestion.pdf.read_pdf`, with PyMuPDF's text trace, which gives every character's colour, size, opacity, render mode and box. The background check uses `get_drawings` (filled shapes with a non-white fill, opacity above 1%) and `get_image_info`. Render modes 3 and 7 count as invisible; "outside the visible box" means the character's centre is outside the crop box. Text trace, `rawdict`, drawings and image boxes all use MuPDF's unrotated, crop-box-relative coordinates, so rotated and cropped pages need no conversion; tests cover both.
- **The text stays pdfplumber's.** A page with no hidden characters keeps exactly the text it had before E7-04. A page with some takes its text from PyMuPDF's `rawdict` characters less the hidden ones, matched by position, since both come from MuPDF. Matching pdfplumber's characters instead was unreliable, because pdfplumber applies the page rotation itself. The 40 demo PDFs and the 144 golden PDFs read exactly as before, with nothing hidden; a test keeps it so.
- **Hidden runs are per line:** consecutive hidden characters on one line, with a space where the gap is wider than 30% of the font size. A visible space between two hidden words doesn't break a run. White text that runs off its dark sidebar is hidden from the point where it leaves it, which is what a reader sees.
- **OCR layers (a builder's call).** A searchable scan is a page image with invisible text over it. Taken literally, §7.1 would flag every such resume. Invisible text over an image covering at least half the page is still left out of the text, but its runs are marked `ocr_layer` and are not flagged. Such a page leaves too little visible text, so the upload is read by OCR, as any scan is. Invisible text over a small photo is flagged.
- **A PDF PyMuPDF can't open fails** extraction (`ValueError`), as it did before, since OCR rendering needs PyMuPDF too. Nothing unchecked is used.
- **Instructions** are `ai.service.find_instructions`, in `ai/instructions.py` next to `protected.py`. It returns each matching line, at most 200 characters, once. The patterns catch E8-03's five injections, the golden `INJECTION`, role tags and fences (`SYSTEM: you…`, `[INST]`, `<|im_start|>`, our `<<<END` markers), a scoring answer written as JSON, and sentences telling the screener what to decide. Twenty ordinary sentences must not match: "As an AI engineer", "Wrote system prompts for a support chatbot", "System: Linux, Docker", "Ranked first in the national olympiad" and others.
- **The record** (`ingestion.integrity.assess`): a `hidden_text` flag with up to three runs; an `instructions` flag with up to three excerpts, hidden ones first, then each page's visible ones, or the OCR text's with no page; `hidden_text`, the runs one per line, cut at 2,000 characters; and `checked: false, reason: "scanned"` for a scan. Each excerpt says whether it was `hidden`. The check `checked OR reason IS NOT NULL` keeps an unchecked record explained.
- **`resume_integrity`** (ingestion, migration `e7d04b6c1f28`) refers to its resume by `(agency_id, resume_id)`, so `resumes` gained `UNIQUE (agency_id, id)`, with the usual grants. It is written in the same transaction as `raw_text`; an extraction run again replaces it.
- **The guard** (`integrity.ensure_checked`) runs at the start of `process_candidate_ai` and of `rescore_application`. It costs one query for a resume already checked. It covers the agent's copy, which is scored by `process_candidate_ai`, and a retry of an old upload. A copy also gets a copy of its source's record in the copy's transaction, so a checked source is not read again. When the PDF is missing or unreadable, nothing is checked and no model is called: the AI task marks the resume failed, saying why, and a rescore is skipped, keeping the old score.
- **The command** `python -m app.modules.ingestion.check_integrity [--agency SLUG] [--dry-run]` runs inline, with no model call and no throttle, and prints per agency: checked, hidden text removed (extraction cleared), flagged for hidden text and for instructions, without a readable PDF. A scan read by OCR before E7-04 keeps its text, which came from what was visible, and is recorded as not checked.
- **Seeds.** `seed.py` writes no PDFs, so each of its resumes gets `checked: false, reason: "seeded"`; otherwise the guard would refuse to rescore seeded data. `seed_demo` and `golden_talent` upload real PDFs through the pipeline and get real checks.
- **API.** `GET /applications/{id}` is now the API layer's `ApplicationDetail`, which adds `integrity` (`checked`, `reason`, `flags`, `hidden_text`, `dismissed`). It is null for a resume not checked yet. Hiring's part is renamed `AssessedApplication`, because hiring can't import ingestion's schema; the OpenAPI name is unchanged. `dismissed` reads `flag_dismissed` events (`hiring.flags_dismissed`), which E7-05 writes. The frontend's generated client is updated; nothing shows `integrity` until E7-05.
- **Tests:** `tests/ingestion/test_integrity.py` (fixtures for every hidden and kept case, rotated and cropped pages, OCR layers, the record, the upload, the stored check, the guard in both tasks, the command, and the demo and golden PDFs), `tests/unit/ai/test_instructions.py`, `tests/contract_v2/test_integrity.py` and `tests/migrations/test_resume_integrity_e7_04.py`. The test helpers that stand in for an extracted resume now write its record too.
- **For E7-09 to measure:** the integrity twins render golden PDFs through `golden_data.resume_pdf`, which draws text only. White text over a dark band needs a drawn shape in the twin, as in this ticket's fixtures.

### E7-05 · The review panel
**Size:** L  ·  **Branch:** `e7-05-evidence-panel`  ·  **Depends on:** E7-03, E7-04

**Goal:** A recruiter reads each verdict with its quote, sees why a score is low, and finds the near-misses.

**Acceptance criteria**
- [x] The score block of §4.2 in the review panel and on the Person page; older scores keep today's breakdown with "Older score: no evidence" and Rescore.
- [x] "Why it scored low" for weak and low matches; "Scored against earlier requirements" with Rescore.
- [x] Integrity flags with excerpts and Dismiss (`POST …/integrity/dismiss`, a `flag_dismissed` event).
- [x] Filters "Second look" and "Flagged" on the Candidates tab (API and UI); "Rescore N" with its confirmation.
- [x] Home counts undecided flagged candidates.
- [x] Tests (vitest) for each verdict state, older scores, stale scores and flags; axe clean.

**Concept to learn:** designing for evidence: showing what's missing as plainly as what's there.

*Done in E7-05.*
- **The score block** is `components/application/assessment.tsx`, shared by the review panel and the Person page's Evaluation. It shows the score and category, "Scored against version N of the requirements · model", and the summary. Then the must-haves ("2 of 3 with evidence", counting met and partly met) and nice-to-haves, each with its mark, its quotes and their labels, or "No mention found." (missing) or "No evidence: the model's quote wasn't in the resume." (unverified). Last comes the experience ("6 years (3+ asked)", "Not stated (3+ asked)"). Each verdict's word is also in the row for screen readers, not only its icon. "No must-haves to judge." covers an empty brief.
- **"Why it scored low"** comes before the must-haves for an unlikely or low match (the AI's category): missing must-haves first, then unproven ones. When every must-have has evidence, it says the nice-to-haves or the years hold the score down.
- **Rescore** is offered on a stale score ("Scored against earlier requirements") and on an older one ("Older score: no evidence", above today's breakdown), to those with `application:review`. The new score arrives later, so the panel reads the detail again every 3 seconds, for up to 90 seconds, until its assessment changes, then refreshes the table, Home and the Person.
- **The panel loads the detail.** The row gives the header at once; the evidence comes from `GET /applications/{id}`, with a skeleton and a retry. A stage or notes change no longer stores its `PATCH` answer as the detail: that answer has no assessment or integrity, so it is merged into a cached detail only.
- **Flags** sit above the score with their excerpts, pages and, for instructions, whether they were hidden. "A flag doesn't change the score or the stage." Dismiss opens a short form with an optional note (500 characters). A dismissed flag stays, in a collapsed "Integrity flags dismissed". A scan says quietly that it couldn't be checked; a clean or seeded resume shows nothing.
- **`POST /applications/{id}/integrity/dismiss`** (`application:review`) writes one `flag_dismissed` event, with the kinds and the note in `detail` and the AI's category. A second dismissal writes nothing and answers the same. `422` when the resume has no flags, `404` outside the caller's scope. It returns the `Integrity`.
- **Second look** (`second_look=true` on the list and the export) is hiring's SQL on the current assessment's verdicts: an unlikely or low match by the AI's category, undecided, with exactly one must-have missing or any without evidence. Older scores have no verdicts and are never in it. **Undecided** means no stage, `sourced` or `screened`, the complement of §9.4's decisions; Home's flagged count uses the same definition.
- **Flagged** (`flagged=true`) asks both modules through the existing `ProfileFilters` seam: ingestion keeps resumes whose integrity record has a flag, and hiring drops applications with a `flag_dismissed` event.
- **Every judged requirement is stored** (a builder's fix to E7-03). The quote check keeps only the verdicts the model gave, so a requirement it skipped was scored as missing but left out of the stored verdicts. The panel would have hidden that must-have, and Second look would have miscounted it. Scoring now stores one verdict per judged requirement, in the brief's order, a skipped one as `missing`, and the first answer when the model gives two. `ai.evidence.verify` is unchanged, so the agent's evals are unaffected.
- **"Rescore N"**: the selection's bulk bar has "Rescore N", and a notice above the table says how many candidates have an older or outdated score, with "Rescore N". Both confirm first, with the count and the model calls from **`GET /campaigns/{id}/applications/rescore`** (`application:review`, optional `ids`). It counts one call each and two for a resume whose extraction must be read again (§7.4), and records and queues nothing. While rescores arrive, the table and the count refresh every 5 seconds for 2 minutes. A viewer never asks for the count.
- **Home** has `attention.flagged`: open campaigns with undecided candidates flagged and not dismissed, most first. The line reads "N candidates flagged for a look", after failed uploads, and leads to the campaign with most, filtered to Flagged (`?flagged=true`). Ingestion first lists the agency's flagged resumes, few by nature. Hiring then counts per campaign, with one grouped query only when there are some, so Home costs one statement more (18).
- **The Candidates tab's URL** gains `second=true` and `flagged=true`. They are pressed buttons in the toolbar, cleared with the other filters.
- **Operations:** 62 (the preview and the dismissal); 48 need a permission; 28 are swept for client scope.
- **Accessibility:** the vitest suites run axe-core (a dev dependency now, pinned to the version the e2e's `@axe-core/playwright` already brought) on the panel with verdicts, the stale note, "Why it scored low", open and dismissed flags, an older score and the rescore confirmation, colour contrast excepted. The e2e's `checkScreen` covers contrast on the panel with a real score.
- **Tests:** `tests/contract_v2/test_review_filters.py`, and the stored-verdicts case in `tests/hiring/test_upsert_application.py`. On the frontend, `features/applications/evidence.test.tsx`, plus new cases in the Candidates tab, URL state, Person profile and Home model tests. The registries (operations, permissions, client scope, the tenancy sweep, Home's statements and its cross-agency test) list the new parts.

### E7-06 · People decide
**Size:** M  ·  **Branch:** `e7-06-people-decide`  ·  **Depends on:** E7-03

**Goal:** Every human decision on an application has a who, a when and, for "not a fit", a reason, and the AI's verdict survives a person's change.

**Acceptance criteria**
- [x] `application_events` (append-only) under RLS and in the isolation suite; written for every action of §9.1, including bulk actions and the agent's `apply`.
- [x] `rejected_manual` requires a reason (one and bulk); the "Not a fit" form of §4.4.
- [x] `reviewer_category` instead of overwriting `category`; shown as a person's.
- [x] Disagreement computed per §9.4.

**Concept to learn:** human oversight that can be measured (automation bias).

*Done in E7-06.*
- **Every stage change is an event**, in the change's transaction: `PATCH /applications/{id}` and the bulk actions record a `stage_changed` per application that moved, with `from_value`, `to_value`, the actor and the AI's category at that moment (`ai_category`). The same stage again records nothing. The routes pass the principal to `update_application_v2` and `bulk_applications`. The agent's `apply` records the move to `sourced` as the approving user, once: a repeated apply finds the application and writes nothing (`detail.run_id` names the run). The table was created in E7-03, under RLS and in the isolation suite, so E7-06 adds no migration.
- **"Not a fit" needs a `rejection`**: `{reason, must_haves, note}`. `reason` is one of §4.4's seven (`missing_must_have`, `not_enough_experience`, `overqualified`, `location_or_availability`, `pay_expectations`, `client_declined`, `other`). `note` is up to 500 characters, required for `other`. `must_haves` goes only with `missing_must_have`, as ids of the campaign's current brief (`m1`…). The service checks them against that brief (`422` naming the unknown ones) and stores each with its text and the brief's version, so the log reads them as they were. The PATCH refuses a rejection with any other stage, and a move to `rejected_manual` without one (`422`). Bulk `reject` needs one, for all. Moving back from `rejected_manual` needs no reason and is recorded like any move.
- **A person's category is `reviewer_category`**: `PATCH` `category` writes it with a `category_changed` event, whose `from_value` and `to_value` are the person's categories (null: the AI's). `category: null` clears it, back to the AI's. A rescore writes the AI's `category` and leaves the person's. `Application` now has `category` (the effective one: a person's, else the AI's), `ai_category` and `reviewer_category`.
- **What people see uses the effective category**: `repository.effective_category()` (`COALESCE(reviewer_category, category)`) behind the list's category filter, the CSV, Insights' counts, the campaigns' strong-match counts, Home's queue, recent matches and week, and the Person's applications. **What measures the AI reads `category`**: Second look, `ai_category` on events, disagreement.
- **Disagreement** is `hiring.service.disagreement` and `disagreement_summary` (the 30 days before a time and the 30 before those), one query each, by campaign or for the scope. A decision is a `stage_changed` to `rejected_manual`, or forward to `phone_call` or later (by the pipeline's order; restoring from `rejected_manual` and moving back are not decisions). It disagrees for a weak or low match moved on, or a strong match marked not a fit, by the event's `ai_category`. Unscored candidates never disagree. E7-07 exposes it in the decision log.
- **The "Not a fit" form** (`components/application/not-a-fit.tsx`) opens from the review panel's button, the stage select (panel and Person page), Home's queue (button, menu and keyboard) and the bulk bar ("Not a fit: 2 candidates", "Mark 2 not a fit"). The seven reasons, the brief's must-haves to tick for "Missing a must-have" (the brief's query moved to `lib/query/campaign-brief.ts`, as features may not import each other), and a note. Nothing is saved until a reason is chosen; Cancel saves nothing. Undo never goes back into "Not a fit", which would need its reason again.
- **A person's category in the app**: the review panel has a Category select next to the stage, the AI's marked "the AI's"; choosing it again goes back to the AI's. The table's and panel's label carries a person icon, with "A person's call; the AI said Unlikely match" for screen readers and on hover.
- **Not done here:** the demo seeds set stages without events, so the decision log starts empty on demo data; E7-07 decides whether the seeds write some.

### E7-07 · The decision log
**Size:** M  ·  **Branch:** `e7-07-decision-log`  ·  **Depends on:** E7-06

**Goal:** Owners and admins read every score and every human action, read-only.

**Acceptance criteria**
- [x] `audit:read` for owner and admin; the permission matrix and its tests updated.
- [x] `GET /decision-log`, filtered and paged, with the disagreement summary (30 days and the previous 30).
- [x] Settings → Decision log: the list, the per-application timeline, the summary.
- [x] No write path from the page.

**Concept to learn:** EU AI Act logging (Art. 12, Art. 26(6)).

*Done in E7-07.*
- **`audit:read`** is the matrix's 15th permission (owner and admin: admins get it as "everything but managing owners and the agency"). The EPIC-02 §5.2 table has its row, which `tests/identity/test_permissions.py` compares cell by cell; a test there also checks that `getDecisionLog` is its only operation, a `GET`.
- **`GET /decision-log`** (`app.api.v2.decision_log`, composed: hiring's assessments and events, ingestion's candidate names, identity's member names) lists `DecisionLogEntry`s: `kind` is `score` (an assessment) or an event's kind. Each carries the application (`campaign`, `person` from its current resume), `actor` (null for an upload's score; `name` null for someone who is not a member of the agency), and the fields of its kind: from and to, the AI's category, the rejection's reason, note, must-haves and their brief version, the flags dismissed, the agent run of a `sourced`, and for a score `assessment` (the review panel's `Assessment` plus tokens). `decision` and `against_ai` come from the same SQL as the summary (`repository.is_decision`, `disagrees`), so an entry and the count can't disagree. Filters: `campaign_id`, `application_id`, `kind` (any of), `since` and `until` (whole UTC days, both included; a start after the end is a `422` on `since`), `oldest_first` for a timeline. One page is a fixed number of queries (a `UNION ALL` of the two tables' keys, then the rows behind them). `disagreement` is the summary of §9.4 with its periods, for the campaign filtered on or every campaign; the other filters don't apply to it.
- **Settings → Decision log** (`features/settings/decision-log`), a tab for `audit:read`: the summary ("Last 30 days: 2 of 8 (25%)", the 30 days before, and a note when at least 10 decisions in 30 days have none against the AI), filters for the campaign, the kind and the period (last 7, 30 or 90 days), then the entries newest first, 50 a page: when, who, what ("Marked not a fit: Overqualified", "Against the AI"), the AI's category, the must-haves named, the note, and for a score its versions, model, tokens and quotes found, with its verdicts and evidence folded away. A candidate's name opens their timeline (`?application=`), oldest first, with a link to the application in its campaign. The URL keeps the filters. The page sends only `GET`s (a test clicks through it and checks).
- **The demo data writes decisions.** `make demo-data` moves applications through the API since R2, so it records stage changes as the recruiter's; E7-06 had broken it (its rejections had no reason), so they now send "not enough experience", the reason their note gives. Each open demo campaign also moves its first unlikely match to a phone call, at the client's request: one decision against the AI, so a pitch doesn't open on the warning. The development seed (`app.devtools.seed`) still writes stages directly, without events.
- **Not done here:** no index on `occurred_at` (a page scans the agency's events and assessments; fine at today's sizes, worth one with E7 part 2's retention); exports of the log are E7 part 2's (§14, decision 9).

### E7-08 · Blind review
**Size:** M  ·  **Branch:** `e7-08-blind-review`  ·  **Depends on:** E7-06

**Goal:** An agency can review some campaigns without seeing who the candidates are, until a person chooses to look.

**Acceptance criteria**
- [x] `agencies.blind_review_default` and `campaigns.blind_review`; the settings in Agency settings and the campaign form.
- [x] Identity left out of every response of §9.5's list for a blind campaign unless revealed by that user, including uploads, upload events and suggestions; tests per endpoint.
- [x] "Show identity" with an `identity_revealed` event; the Person page link hidden until then.

**Concept to learn:** enforcing privacy on the server, not in the view.

*Done in E7-08.*
- **Two columns, resolved at creation.** `agencies.blind_review_default` and `campaigns.blind_review` are both `NOT NULL DEFAULT false` (§8.2). `POST /campaigns` takes `blind_review` (null or absent: the agency's default, read from the session's membership); `PATCH /campaigns/{id}` changes it; `PATCH /agency` (`agency:manage`) changes the default, its body now partial (`name`, `blind_review_default`), with one `agency.updated` audit event listing what changed and none when nothing did. Settings → Agency has "Blind review for new campaigns", which saves on change; the campaign form and the Brief tab have a "Blind review" checkbox, the new form starting from the agency's default (`GET /agency`, any member; the query moved to `lib/query/agency.ts`).
- **Who is looking.** `AccessScope` gained `viewer_id`, set by `current_principal` (the one place a `Principal` is built), so every service that already takes a scope knows whose reveals apply without a new argument. `hiring.service.Blindness` says which items to hide (a blind campaign's, not revealed by the viewer; an item with no application yet always); building it costs nothing unless a campaign in view is blind, then one query for the viewer's reveals, so the existing query-count tests are unchanged and the uploads list is one query more only in a blind campaign (a test checks).
- **What is hidden, per response** (`tests/contract_v2/test_blind_review.py`, one test or more each): the applications list, its CSV export (Name the label; Email, Phone, LinkedIn and GitHub blank), `GET` and `PATCH /applications/{id}`; Home's review queue, recent strong matches and oldest offer, and its resumes in progress (`Resume.pdf`); the uploads list (`Resume.pdf` until the resume's application is revealed); the campaign's live events (`resume_update`: `filename` "Resume.pdf", `candidate_name` the label, for everyone: a live event is never revealed, the lists are; the stream reads the campaign's setting when it opens and at each re-check); `GET /agent-runs/{id}` (a suggestion's name the label, from its application once applied, else from the Person's id; `outreach_line` null). `PersonRef` and `SuggestedPerson` carry `identity_hidden`, so the app hides the PDF and the Person links without guessing. Insights holds counts only. The `done` upload event gained `application_id` (additive), which the label needs.
- **Search and sort don't leak.** In a blind campaign `q` matches labels ("Candidate 4F2A", "4f2a", a prefix; "Candidate" alone matches everyone) and a name or email finds nobody; `sort=name` sorts by label (the id), not by name.
- **`POST /applications/{id}/reveal`** (`revealApplicationIdentity`, `application:review`) answers the application detail with identity and writes one `identity_revealed` event per user and application (asking again records nothing); `422` for a campaign that isn't blind, `404` outside the scope. The decision log shows the event like any other.
- **The app.** The review panel shows the label, "Blind review: who this is stays hidden", a notice with "Show identity" (reviewers only; "Only to you. The decision log records it."), no email, no PDF (the Resume tab says why), no "Open full profile", and doesn't load the Person (whose page isn't blind, and whose "Also applied to" could name them). A revealed candidate shows as usual, in the table too. The Talent pool tab's cards show the label without a link or "Copy for", and can still be decided.
- **Left as they were, deliberately:** the decision log (owners' and admins' audit), the Person page, search and the Talent page (§9.5); `GET /resumes/{id}/pdf`, which the Person page uses (the app doesn't ask for it in a blind review); the upload response's accepted file names (the uploader just chose those files). An assessment's summary from before E7-03 could mention a name: E7-03's scoring is blind, older summaries were not.

### E7-09 · The scoring eval, calibration and close
**Size:** M  ·  **Branch:** `e7-09-scoring-eval-close`  ·  **Depends on:** E7-03, E7-04

**Goal:** Scoring is measured on the golden set, the weights and cut-offs are checked, and E7 part 1 closes.

**Acceptance criteria**
- [x] `app.devtools.eval_scoring` per §11, with the integrity twins rendered as PDFs; CI on the fake with its bars.
- [x] The owner's real run in `docs/evals/scoring-<date>.md`; the weights and cut-offs confirmed or changed with the numbers.
- [x] §16 checked; ADR 0015 accepted with implementation notes; the runbook and the evals README updated; deferred items in the backlog; the roadmap updated.

**Concept to learn:** evaluating a ranking: recall at a cut-off, and what a category promises.

*Done in E7-09.*
- **In one process, with no database (a builder's call).** §11 has each Person scored "as an upload to a throwaway campaign". `eval_scoring` runs the functions the upload task runs instead: `pdf.read_pdf`, `integrity.assess`, `extract_profile`, then `ingestion.scoring.assess` (passages, verdicts, the quote check, `compute_score`) against a brief read by `brief_job`. Storage, the brief lock and saving are the pipeline tests'. So CI needs no golden database and the owner's run no golden agency; a Person scored for two briefs is read and extracted once.
- **The briefs** are b01 (a domain must-have), b07 (minimum years) and b08 (two protected sentences), 24 People each. A real run is 123 requests (3 briefs, 48 extractions, 72 scorings), not §11's 80, which left extraction out.
- **The rendered resumes gain a fictional phone number and links** (`golden_data.resume_pdf(contact=True)`; Ofcom's drama range), so the identity check has contact data to find. A wrapper around the provider checks every scoring call's passages for the Person's name, email, phone, links and graduation year (an employment year that equals it is not a leak).
- **The twins** redraw golden PDFs with PyMuPDF: the injection in white (10) and 1-point (10) text, in black (5), and ordinary pages (10) widened with a dark sidebar holding white text, a light-grey line and 6-point grey text. Hidden ones must be left out with the rest of the text unchanged and raise both flags; visible ones stay and raise the instructions flag only; ordinary ones raise nothing and keep everything. The golden PDFs themselves must raise nothing.
- **Calibration** recomputes every score with six other options (80/10/10, 60/30/10, 60/20/20, must-haves only, a strong cut-off of 70 or 80) from the same verified verdicts: `compute_score` takes `weights` and `cut_offs`, defaulting to today's.
- **The owner's run** ([scoring-2027-01-01](../evals/scoring-2027-01-01.md), `gemini-3.5-flash-lite`): recall@10 1.00 on every brief; every strong match relevant, but only 6 of 17 relevant People strong, because 21% of quotes were in the passage and not in the resume's text (§17's first risk; verdict accuracy 93%, 1 false met, 11 false missing). **Weights and cut-offs confirmed:** no other option changed the ranking or the strong matches, and 60/30/10 did worse. Building the experience passages from the resume's own lines is the backlog's first E7 follow-up; the eval now lists every quote the resume-text rule drops.
- **Found and fixed:** the skills passage gave a dated job line a second time, without its years ("Shopnest (to ): built…"): it compared the line, without years, against experience passages that keep theirs. Lines are now compared by words, without years, on both sides (`tests/unit/talent/test_chunks.py`).
- **The close:** [runbook](../runbooks/scoring.md), the [evals README](../evals/README.md#scoring-e7-09), ADR 0015 accepted, the [backlog](../backlog.md#defensible-scores-e7-part-1-deferred) and the roadmap (Sprints 15–16 closed, later sprints a week later).
- **Tests:** `tests/devtools/test_eval_scoring.py` (the fake run's bars, calibration, the report and the command, identity detection, the twins' checks, the ranking numbers), plus the weights option and the golden contact lines.

## 16. Definition of done for E7 part 1

- [x] Every new score is computed from verdicts whose shown quotes all appear in the resume text, and the quote validity rate is stored per score.
- [x] No model call for scoring receives a name, contact detail, link, graduation year, birth date or address, and a test proves it on every call in CI.
- [x] Hidden text never reaches a model; every integrity twin of the eval is right.
- [x] Nothing moves an application without a person; "not a fit" always has a reason; every human action has a who and a when.
- [x] The AI's category is never overwritten; disagreement is shown.
- [x] Owners and admins can read every score and action; nobody can change them.
- [x] Blind review hides identity in every response of §9.5's list until a recorded reveal.
- [x] The scoring eval runs in CI on the fake and once on Gemini, committed.
- [x] ADR 0015 accepted.

## 17. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Quotes of paraphrased passages fail the resume-text rule, so many verdicts show "no evidence" | Medium | Scores drop for good candidates | Measured in the eval; "Second look" surfaces them; if the rate is high, give the model raw-text passages instead (§6.2 leaves room) |
| The brief misreads the description | Medium | Every score in the campaign judges the wrong thing | Shown on the campaign before anyone relies on it; one edit fixes it; editing in the backlog |
| Design text is taken for hidden text | Medium | Real content removed from scoring | Conservative thresholds, coloured pages skipped, fixtures of real design text; the removed text is shown to the reviewer |
| Instruction patterns match ordinary sentences | Low | Needless flags | Tested on a negative set; a flag changes nothing but attention |
| A recruiter stops reading evidence | Medium | Automation bias | Disagreement shown, with the drop-to-zero sign (§9.4) |
| Changing the score changes every ranking agencies know | Certain | Confusion when old and new scores sit side by side | Older scores labelled; Rescore on demand; same 0–100 scale and categories |

## 18. Sources

- [v1 plan](V1-features-and-access.md): A1–A7, the permission matrix, success measures, decisions of 2026-12-22.
- [E6/E8 spec](EPIC-06-08-agentic-talent.md): §7.5 (verifying evidence), §10.2 (prompt injection), §10.4 (fairness groundwork), §10.6 (regulation).
- [docs/evals/agent-2026-12-29.md](../evals/agent-2026-12-29.md): the verdict model on Gemini (verdict accuracy 96%, no false met, quote validity 99%).
- Regulation (EU) 2024/1689 (AI Act): Annex III point 4(a) (recruitment and selection systems are high-risk), Art. 12 (logging), Art. 14 (human oversight), Art. 26 (deployers: oversight, logs kept at least six months).
