# HireFlow v1.0 · New features and who can use them

**Status:** decided (2026-12-22, §8) · **Builds on:**
the owner's two market reports, "Agency hiring pains and buyer needs" (November 2026) and
"Market problems and the full SaaS plan" (December 2026), kept outside the repository;
[E2 spec §5](EPIC-02-identity-tenancy.md#5-authorization) (roles today),
[E6/E8 spec](EPIC-06-08-agentic-talent.md) (search and the agent)

This document lists what HireFlow adds to reach v1.0, who uses each feature, and what each role
may see and do. When a feature gets its own epic spec, that spec takes over the details; this
document keeps the overview and the access rules.

---

## 1. The finish line

**v1.0 is a demo on a prospect's own data**, under a signed data processing agreement. It shows:

1. one of their live jobs, with a ranked shortlist **from their own pool**, every score quoting the CV;
2. how many good candidates they already had in their database;
3. the duplicates and integrity flags found;
4. the shortlist their client would receive;
5. a one-page compliance summary.

After v1.0, new features come from design partners, not from this list.

---

## 2. Who uses HireFlow

### 2.1 Today: agency staff (E2)

| Role | Who it is | Clients |
|---|---|---|
| `owner` | The agency's principal | Always all |
| `admin` | Runs the workspace: team, clients, all campaigns | Always all |
| `recruiter` | Day-to-day screening: campaigns, uploads, review | All, or limited to some |
| `viewer` | Read-only: account managers, juniors shadowing | All, or limited to some |

The permission matrix lives in code in
[permissions.py](../../backend/app/modules/identity/permissions.py), and the tests check it against
the E2 spec, so the two can't drift.

### 2.2 New: people and systems outside the agency team

v1.0 adds **no new agency role**. Four roles are easy to explain to a buyer. New abilities become
new **permissions** given to the existing roles (§4). What's new are actors who are not agency
members:

| Actor | Who it is | How they get in | What they can reach |
|---|---|---|---|
| **Client reviewer** | The hiring manager at the agency's client | A signed link to one shortlist, sent by a recruiter; no account | That shortlist only: the candidates on it, their evidence, and a feedback form. Contact details only if the agency chooses to show them |
| **Candidate** | A person in the talent pool | A signed link in an email from the agency; no account | Their own data: consent to stay in the pool, a copy of their data, a request for erasure |
| **AI agent** | The rediscovery agent (E8), later a screening agent | Started by a user | Acts **as the user who started it**: never more than that user's role and clients. It suggests; it never decides |
| **MCP client** | Claude, ChatGPT or another AI tool connected by a user | OAuth 2.1, approved by the user, with scopes | The user's own permissions narrowed by the scopes they granted, minus anything destructive (§5) |
| **HireFlow support** | You, as the operator | Time-limited access that the agency's owner grants | Only what the owner allowed, for a set time; every read logged (§5) |

---

## 3. New features

Grouped by the problem they solve. **Phase** follows §7. "Skills" is what the feature
demonstrates.

### 3.1 Defensible scores: "why should I trust this ranking?"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| A1 | **Quoted evidence** | Each score component and must-have quotes the CV. Code checks that each quote really appears in the resume text; a component with no verified quote says "no evidence" and counts for less. Reuses E8's quote check ([E6/E8 spec §7.5](EPIC-06-08-agentic-talent.md)) and E6's chunks | Recruiter, viewer, client reviewer | 4 | LLM grounding, structured outputs |
| A2 | **Integrity checks** | Detects hidden text (white, tiny or off-page), instruction-like text aimed at the AI, and a PDF whose text layer doesn't match what's shown. Raises a flag for a person to review; never a rejection on its own | Recruiter | 4 | AI security, PDF internals |
| A3 | **Blind scoring and blind review** | **Blind scoring, always on:** the scoring prompt never receives the name, contact details, photo, birth or graduation years or address; this is not a setting. The education component stops rewarding "institution quality", a prestige proxy. **Blind review, opt-in:** hides the same details from reviewers, as an agency default with an override per campaign | Owner sets the review default; recruiter per campaign | 4 | PII redaction |
| A4 | **People decide** | "Not a fit" needs a person and a reason from a short list. HireFlow tracks how often people disagree with the AI | Recruiter | 4 | Human-in-the-loop design |
| A5 | **Decision log** | Records every AI output (model, prompt version, score, evidence) and every human action on it. Kept for the retention period; read-only, even for the owner | Owner, admin (viewer page) | 4 | Audit, EU AI Act logging |
| A6 | **Why it scored low** | The missing must-haves and gaps behind a low score, and a "second look" list of near-misses, because missing good people is the top complaint about AI screening | Recruiter | 4 | Explainability |
| A7 | **Golden set and evals** | Labelled CVs and roles; recall and precision of the scoring in CI; models compared side by side (Gemini, Claude, OpenAI) | Internal (you) | 2 onward | Evals, several LLMs |

### 3.2 Rediscover: "the right person is already in our database"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| B1 | **Talent search** | Search the pool by meaning and keywords together (hybrid search) on the Talent page | Everyone in the agency (within their clients) | 2 | pgvector, full-text search, RRF |
| B2 | **Bulk import** | A zip of CVs or a CSV export from an ATS; deduplicated against the pool; progress and cost shown before it starts | Owner, admin | 6 | ETL, queues, cost control |
| B3 | **Duplicate review** | People who are probably the same human (same CV, different contacts) listed side by side; a person merges or keeps them apart. Also a fraud signal | Owner, admin | 6 | Embeddings, identity resolution |
| B4 | **Rediscovery agent** | For a campaign, the agent searches the pool, checks each candidate against the must-haves with quoted evidence, and suggests a list. A recruiter approves each one, never all at once; approved people land in **Sourced** | Recruiter | 3 | LangGraph, Postgres checkpointer, RAG |

### 3.3 Deliver to the client: "send a shortlist the client trusts and answers"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| C1 | **Client shortlist link** | A branded page with the chosen candidates, their evidence and the recruiter's note; anonymised by default; expires; can be revoked; every view logged. A link that shows contact details or the CV also asks for a one-time code sent to the client's email | Recruiter creates; client reviewer opens | 7 | Next.js, signed links |
| C2 | **Client feedback** | "Interview", "No", or a question per candidate, in one click; reminders when the client hasn't answered; answers appear on the campaign | Client reviewer; recruiter sees them | 7 | Product design, email |
| C3 | **Already-submitted warning** | Before a candidate goes on a shortlist, warns if a colleague already sent them to the same client, which prevents fee disputes | Recruiter | 7 | Identity graph |
| C4 | **Agency branding** | Logo and colour on shortlist pages and emails | Owner | 7 | — |

### 3.4 Candidate loop: "nobody gets ghosted, and the pool stays legal"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| D1 | **Outcome emails** | Respectful outcome messages to many candidates at once, from templates, with a preview | Recruiter | 7 | Email, background jobs |
| D2 | **Stay in the pool** | Asks candidates for consent to keep their data for future roles, and renews it before it expires; without consent, their data expires on schedule | Owner sets the policy; the candidate answers | 7 | Privacy engineering |
| D3 | **Privacy requests** | A candidate can ask for a copy of their data or its erasure; the agency sees and handles each request | Candidate asks; owner or admin handles | 5 | Data subject rights |

### 3.5 Connect: "it fits the tools we already use"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| E1 | **MCP server** | Tools such as `search_talent`, `get_campaign`, `get_shortlist`, `add_note`, with OAuth 2.1 and per-tool scopes. "Ask about this candidate" happens here, in Claude or ChatGPT, with citations (this replaces a separate chat screen) | Any agency member, within their role | 8 | MCP, OAuth 2.1, RAG |
| E2 | **API keys and webhooks** | Keys for scripts and integrations, scoped and revocable; webhooks for "candidate scored", "stage changed", "client feedback" | Owner, admin | 9 | API design, webhooks |
| E3 | **One ATS connection** | Chosen by the design partners' ATS: CSV mapping first, then that ATS's API or MCP server, writing scores and shortlists back | Owner, admin | 9 | Integrations |

### 3.6 The SaaS platform: "strangers can sign up, pay and trust it"

| # | Feature | What it does | Used by | Phase | Skills |
|---|---|---|---|---|---|
| F1 | **Self-serve sign-up** | Create an agency, a 14-day trial, sample data, first campaign in minutes | New owner | 9 | Product, onboarding |
| F2 | **Billing** | Price per seat, no credits; trials and invoices; INR pricing for India | Owner | 9 | Stripe, webhooks |
| F3 | **Usage and AI cost** | Resumes processed, AI tokens and cost per month for the agency, with soft limits (internal metering, not credits) | Owner, admin | 9 | Metering |
| F4 | **Retention and erasure** | Retention periods for the agency (people, resumes, logs); erasing a person removes rows, PDFs and embeddings, and backups age out; export of one person's data. Erasure needs the person's name typed to confirm, can be undone for 7 days, then is purged; the owner gets an email each time | Owner sets the periods; owner or admin erases and exports | 5 | Privacy engineering |
| F5 | **Audit log viewer** | Security events (sign-ins, invitations, role changes), exports, shares and erasures, searchable | Owner, admin | 5 | Audit |
| F6 | **Support access** | The owner grants HireFlow support time-limited, read-only access; it ends by itself; every read is logged and visible to the owner | Owner grants; support uses | 9 | Security design |
| F7 | **Notifications** | Daily digest and in-app alerts: new strong matches, client feedback, agent suggestions waiting | Everyone (their own settings) | 8 | Background jobs |
| F8 | **Results dashboard** | Time to shortlist, placements from the agency's own pool, duplicates caught, how often the AI was overruled: the numbers that become case studies | Owner, admin; recruiters see their own clients | 8 | Analytics |
| F9 | **Trust page** | Privacy policy, DPA, sub-processors, security overview, AI fact sheet, status page | Public | 5 | Compliance documentation |

---

## 4. Permissions

### 4.1 The full matrix: today's permissions and the new ones

✅ yes · **S** yes, limited to the member's clients when they are limited · — no

| Permission | Allows | owner | admin | recruiter | viewer |
|---|---|---|---|---|---|
| `workspace:read` | See campaigns, candidates, people, insights, talent search (B1) | ✅ | ✅ | S | S |
| `campaign:write` | Create and edit campaigns; blind mode per campaign (A3) | ✅ | ✅ | S | — |
| `campaign:delete` | Delete campaigns | ✅ | ✅ | — | — |
| `resume:upload` | Upload resumes to a campaign | ✅ | ✅ | S | — |
| `application:review` | Stages, notes, "not a fit" with a reason (A4), dismiss integrity flags (A2) | ✅ | ✅ | S | — |
| `application:delete` | Delete applications | ✅ | ✅ | S | — |
| `application:export` | CSV export | ✅ | ✅ | S | — |
| `client:read` | See clients | ✅ | ✅ | S | S |
| `client:manage` | Add, rename, archive clients | ✅ | ✅ | — | — |
| `team:read` | See the team | ✅ | ✅ | — | — |
| `team:manage` | Manage recruiters and viewers | ✅ | ✅ | — | — |
| `team:manage_privileged` | Manage owners and admins | ✅ | — | — | — |
| `agency:manage` | Agency settings: blind-mode default, branding (C4), retention periods (F4) | ✅ | — | — | — |
| 🆕 `agent:run` | Start, stop and decide on rediscovery runs (B4) | ✅ | ✅ | S | — |
| 🆕 `shortlist:share` | Create and revoke client shortlist links (C1) | ✅ | ✅ | S | — |
| 🆕 `candidate:message` | Send outcome and consent emails (D1, D2) | ✅ | ✅ | S | — |
| 🆕 `talent:import` | Bulk import into the pool (B2) | ✅ | ✅ | — | — |
| 🆕 `person:merge` | Merge or separate duplicate people (B3) | ✅ | ✅ | — | — |
| 🆕 `privacy:manage` | Handle data requests, erase a person, export their data (D3, F4) | ✅ | ✅ | — | — |
| 🆕 `audit:read` | The decision log and the audit log (A5, F5) | ✅ | ✅ | — | — |
| 🆕 `usage:read` | Usage, AI cost and the results dashboard for the whole agency (F3, F8) | ✅ | ✅ | — | — |
| 🆕 `integration:manage` | API keys, webhooks, the ATS connection (E2, E3) | ✅ | ✅ | — | — |
| 🆕 `billing:manage` | Plan, seats, invoices (F2); grant support access (F6) | ✅ | — | — | — |

Why the new ones fall where they do:

- **Import, merge and erasure are owner and admin only.** They cross clients, touch the whole
  pool and are hard to undo.
- **Sharing and messaging are recruiter work, limited to their clients.** They are how
  recruiters deliver a shortlist. Viewers never send anything out of the agency, just as they
  can't export today.
- **Billing and support access are owner only,** like `agency:manage`.
- **Recruiters see results for their own clients** through `workspace:read`; the agency-wide
  numbers need `usage:read`.

### 4.2 What each role sees

| Data | owner | admin | recruiter | viewer | client reviewer | candidate |
|---|---|---|---|---|---|---|
| Candidate name and contact details | ✅ | ✅ | S (hidden in blind mode) | S (hidden in blind mode) | Only if the agency shows them | Their own |
| CV PDF | ✅ | ✅ | S | S | Only if the agency attaches it | Their own (in the export) |
| Score, evidence, recommendation | ✅ | ✅ | S | S | For the shortlisted candidates | In their data export |
| Recruiter notes | ✅ | ✅ | S | S | Only the note written for the client | — |
| Integrity flags | ✅ | ✅ | S | S | — | — |
| Decision log and audit log | ✅ | ✅ | — | — | — | — |
| Usage, cost, billing | ✅ (billing: owner) | ✅ (no billing) | — | — | — | — |
| Protected characteristics (gender, age, ethnicity and so on) | **Never inferred or stored.** The scoring prompt forbids guessing them, and blind mode masks the proxies (photo, birth and graduation years, address) | | | | | |

---

## 5. Access rules for the new actors

1. **An agent acts as its user.** A run carries the `user_id` and the client limits of whoever
   started it, and is checked against them on every step. If that member loses access or is
   deactivated, the run stops. An agent never approves its own suggestions.
2. **MCP gets less than the user, never more.** Effective permissions are the user's role,
   narrowed to their clients, narrowed again to the scopes granted. Delete, share, message,
   merge, import and erase are **not exposed over MCP** at all; they happen in the app, where a
   person confirms them. A user can see and revoke each connected client.
3. **Client reviewers see one shortlist.** The link is signed, specific to one shortlist and one
   client, expires (default 30 days), can be revoked, is rate-limited and logged. It gives no
   access to the pool, other campaigns or other clients.
4. **Candidates see only themselves.** Each email link is single-purpose and short-lived; erasure
   needs a second confirmation by email.
5. **HireFlow support has no standing access.** Database row-level security still applies; access
   is a grant from the owner with an end time; the owner sees each read in the audit log.
6. **Everything that leaves the agency is logged:** exports, shares, emails, MCP reads, support
   reads.

---

## 6. Success measures

| Area | Measure | Target for v1.0 |
|---|---|---|
| Scoring | Recall of good candidates on the golden set | Published, with the baseline |
| Scoring | Evidence quotes that are found word for word in the CV | 100% of shown quotes (unverified ones are labelled) |
| Integrity | Injection and hidden-text test files caught | All of the test set |
| Rediscovery | Good candidates found in the pool for a new campaign | Shown per demo; tracked per design partner |
| Client | Time from campaign start to the shortlist being sent | Measured before and after for each design partner |
| Trust | How often recruiters disagree with the AI | Tracked; a sudden drop to zero is a warning sign (rubber-stamping) |
| Cost | AI cost per resume | Published; within the price per seat |

---

## 7. Phases

Phases follow the order decided in §8 (1). Sprints are a week long, as now; the dates are targets.

| Phase | Epic | Sprint | Features | Ends with |
|---|---|---|---|---|
| 1 · Reachable | E5 | 10–11 | Public URL, real sign-in, monitoring, backups | A design partner can sign in from their own browser |
| 2 · Search | E6 (part 1, under way) | 12 | B1, A7's first golden set (E6-05) | The pool searchable by meaning, measured |
| 3 · Rediscover | E8 | 13–14 | B4 | Approved suggestions land in Sourced; the quote check (E6/E8 spec §7.5) exists |
| 4 · Defensible scores | E7 part 1 | 15 | A1–A6, A7 for screening | Every score shows its evidence; every rejection has a named person |
| 5 · Privacy | E7 part 2 | 16 | D3, F4, F5, F9 | Retention, erasure, the audit log viewer and the trust page: the real-data gate's product items |
| 6 · Import | E6 part 2 | 17 | B2, B3 | A prospect's database loaded and deduplicated, 10,000 resumes measured |
| 7 · Deliver | E12 | 18 | C1–C4, D1–D2 | A shortlist the client opens and answers |
| 8 · Connect | E10 | 19 | E1, F7, F8 | **The v1.0 demo** (§1) |
| 9 · Sell | E11, E3 | after v1.0, with design partners | E2–E3, F1–F3, F6 | Design partners on founding prices |

---

## 8. Decisions (2026-12-22)

The owner asked for these to be decided on the project's merits. Each can be reopened by a docs PR.

1. **Order: finish E6, then E8, then E7. Not "defensible scores first".** The draft of this
   document put E7 first. Two facts changed that: E6 is half built (E6-01, -02, -03 and -07 are
   merged), and E8 already specifies the code that checks quotes (§7.5) and the prompt-injection
   test files (E8-03). Doing E7 first would interrupt E6 and build the quote check twice. E7 comes
   right after E8 and reuses both. The parts of E7 that the real-data gate needs (phase 5) still
   come before any real candidate data.
2. **Epics.**
   - **E7** keeps defensible scores and privacy (parts 1 and 2 above).
   - **E6 part 2** takes bulk import and duplicate review. The duplicate-person review queue was
     deferred from E6 to the backlog; it returns here because the v1.0 demo runs on a
     prospect's own database.
   - **New E12, "Deliver"**, takes the client shortlist and the candidate loop. E11 mixed
     product with billing; the shortlist is core to v1.0, and billing comes after it.
   - **E11** narrows to commercial: sign-up, billing, metering, support access, API keys and
     webhooks, the ATS connection.
3. **E9 merges into E10.** No separate chat screen. "Ask about this candidate or this campaign"
   is an MCP tool with citations, used from Claude or ChatGPT. Recruiters need search (E6) more
   than chat, and a chat screen would be a second interface to keep safe and evaluate.
4. **Blind scoring always; blind review opt-in.** The model never needs a name, contact details,
   photo, age signals or address to judge skills, so the scoring input loses them for everyone,
   with no setting to turn it off. The scoring prompt today receives the whole profile,
   including name and email, and rewards "institution quality"; E7 part 1 fixes both. Hiding
   names from **reviewers** gets in the way of daily work (recruiters phone candidates), so it is
   opt-in, while client shortlists are anonymised by default (C1).
5. **Client reviewers use links, no accounts, in v1.0.** Hiring managers won't create an account
   for one shortlist; links fit the 1–4 week buying cycle of small agencies. Risk scales with
   what's shown: an anonymised link opens directly; a link showing contact details or the CV
   also needs a one-time code sent to the client's email. Accounts wait until a design partner
   asks for them.
6. **Admins may erase a person,** because data requests have a deadline (one month under GDPR)
   and owners aren't always available. Safeguards: the person's name typed to confirm, 7 days
   to undo before the purge, an email to the owner each time, and an audit entry.
