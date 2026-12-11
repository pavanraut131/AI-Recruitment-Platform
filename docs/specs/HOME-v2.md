# H · Home v2: Design Spec

**Status:** approved by the owner (2026-12-11), H1 next  ·  **Date:** 2026-12-11  ·  **Mock-up:** [`docs/design/mockups/home-v2.html`](../design/mockups/home-v2.html), screenshots in [`mockups/home-v2/`](../design/mockups/home-v2/)  ·  **Design note:** [design README, "Home v2 (approved)"](../design/README.md#home-v2-approved)  ·  **Depends on:** E2 closed (agencies, clients, members)

## 1. Goal

Home should never look empty, and everything on it should lead to an action. The review queue
stays the one focal point. Around it: what to do when the queue is empty, what needs attention,
the pipeline across open campaigns, campaign cards you can drop resumes on, the week in two
sparklines, a getting-started checklist for a new agency, and live updates that do not move rows
under the pointer.

It closes five backlog items: *Campaign stage counts and client (D1)*, *Current role and a
one-line reason per candidate (D1)*, *A review queue across campaigns (D1)*, *When the last
upload finished (D1)*, and, with H3, *No event stream across campaigns (E1-08)*.

## 2. Non-goals

- **An activity feed** ("Priya moved Asha to Phone screen"). It needs a stage-history table
  (who, from, to, when); H1 adds only `stage_changed_at`. A later ticket.
- Per-teammate queues or assignment, snoozing attention items, interview scheduling.
- KPI cards or charts beyond the two sparklines (design README: no KPI card grids).
- Changing the workspace (Candidates tab) beyond accepting Home's filter links.

## 3. API changes (`/api/v2`)

All additive; existing fields keep their meaning. Everything is scoped to the agency and to the
clients the user can see, and honours `client_id` as `GET /home` does today.

| Where | Field | Shape and rule |
|---|---|---|
| `Home` | `ready_for_review` | `{total, items: ReviewItem[]}`: unreviewed (`pipeline_stage` null) applications in open campaigns with category `strong_match` or `moderate_match`; strong first, then score descending, then newest; first 10 items. Replaces `recent_strong_matches` (kept, deprecated, until the frontend moves). |
| `ReviewItem` | | `RecentMatch` plus `person.current_role` and `summary` |
| `PersonRef` | `current_role` | `str \| null`: the first work entry, as `PersonListItem.latest_role` already computes ("Backend lead at Finch Pay") |
| `ReviewItem` | `summary` | `str \| null`: one line, at most 120 characters: the first strength, else the summary's first sentence |
| `Campaign.counts` | `by_stage` | `StageCounts` (the shape `Stats` already uses) |
| `HomeProcessing` | `last_processed_at` | `datetime \| null`: the newest `done` resume's update time |
| `Home` | `attention` | `{failed_resumes: [{campaign, count}], stuck: [{stage, count, campaigns: [{campaign, count}]}], offers_waiting: {count, oldest: ApplicationRef \| null}, quiet_campaigns: CampaignRef[]}`. Stuck: in screened, phone_call or technical for 7+ days. Waiting: in offer for 5+ days. Quiet: open, no activity for 7+ days. Thresholds are constants for now. |
| `Home` | `week` | `{days: [{date, resumes, strong_matches}] × 7, previous: {resumes, strong_matches}}`, the last 7 days in the agency's time zone (UTC until agencies have one) |
| `Home` | `onboarding` | `{client, campaign, resume, teammate}`: booleans; teammate is true with a second active member or a pending invitation |
| `Application` (table) | `stage_changed_at` | `timestamptz null`, set whenever `pipeline_stage` changes (single and bulk); backfilled from `updated_at` for staged rows |

**Performance:** `GET /home` stays one request and one round of grouped queries (no N+1);
budget p95 under 150 ms on the demo data. Index `(campaign_id, pipeline_stage, stage_changed_at)`
if the plan needs it.

## 4. Frontend

`features/home` only, plus the shared pieces it needs. Follows the mock-up and the design README.
Tokens only; the stacked stage bar uses `--chart-*`, never amber (amber means possible match).
Drag and drop reuses the Uploads tab's upload mutation and its file checks. Keyboard: J / K move
the active row, S opens Move stage, Enter opens the review panel; the active row has the
workspace's selected-row style. Phone width: one column, actions visible on every queue row,
pipeline as 3 × 2, no horizontal scroll.

## 5. Tickets

| ID | Ticket | Size |
|---|---|---|
| H1 | Backend: Home v2 data | M |
| H2 | Frontend: Home v2 | L |
| H3 | Workspace event stream (optional) | M |

**Order:** H1 → H2; H3 any time after H1, and H2 works without it (polling as today).

### H1 · Backend: Home v2 data

- [x] The fields in §3 are in the v2 document and the generated client; contract snapshots
      updated and each change explained in the PR.
- [x] `ready_for_review` order and filter tested: strong before possible, score descending,
      reviewed, unlikely and closed-campaign applications excluded; `total` counts beyond 10.
- [x] `stage_changed_at` set by single and bulk stage changes; migration with backfill and
      downgrade; stuck and offers-waiting counts tested at the threshold edges.
- [x] Tenancy: every new field respects the agency, the user's client access and `client_id`
      (tests with a limited recruiter, as E2's do).
- [x] `week` buckets tested around midnight; `onboarding` tested for an empty agency and after
      each step.
- [x] `GET /home` stays within the query budget (a test counts statements).

### H2 · Frontend: Home v2

- [x] Ready for review lists `ready_for_review` with role, reason, campaign, client, score and
      when; Shortlist, Not a fit and Move stage work from the row, with a toast and Undo, and the
      counts update without a reload.
- [x] J / K / S / Enter as in the workspace; actions reachable by Tab; the menu works with
      arrow keys and Escape.
- [x] Empty queue shows the ranked next-best actions; a new agency sees Getting started as the
      focal point; Home is never a single sentence while any action exists.
- [x] Needs attention, Pipeline (with per-campaign breakdown links into the Candidates tab,
      filtered by stage), campaign cards with the stacked bar, This week with sparklines.
- [x] Dropping PDFs on a campaign card uploads them to that campaign; the drag-over state as in
      the mock-up; the processing line shows "last one at …".
- [x] New matches arrive behind a "N new" pill, announced politely; revealing slots them in with
      a short highlight.
- [x] Unit tests for ordering, the next-best ranking and the summaries; Playwright E2E for the
      three states with axe (no serious or critical violations) in light and dark, and at 390px
      with no horizontal scroll.
- [x] Design README's mapping table updated (Home row) once built; backlog items closed.

### H3 · Workspace event stream (optional)

- [ ] `GET /api/v2/events` (SSE): `connected`, then `resume_update` (with `campaign_id`) and
      `application_scored` (`id`, `campaign_id`, `category`, `score`) for every campaign the user
      can see; the session is re-checked as the campaign stream does (E5).
- [ ] Home subscribes once, invalidates `home` and `stats` on events, and stops the 5-second
      polling; reconnects with backoff.
- [ ] Tested: tenancy (no other agency's or hidden client's events), reconnect, and that a
      limited recruiter gets only their clients' events.

## 6. Risks

- **The queue can get long** for busy agencies (hundreds of possible matches). The first 10 plus
  "See all" keeps Home light; "See all" needs a cross-campaign list (the Talent page's table, or
  a new view). Decided in H2: neither yet. "See all N" expands the list in place to the 10 that
  Home sends, and the footer says the rest wait in each campaign's Candidates tab; a
  cross-campaign review list is in the backlog.
- **"Shortlist" naming:** settled (owner, 2026-12-11): Shortlist moves to Screened, and the button is "Not a fit". The review panel's "Mark as screened" keeps its label for now.
- **Thresholds** (7 days stuck, 5 days waiting, 7 days quiet) are guesses; make them constants
  that one place owns, and revisit after a pilot.
