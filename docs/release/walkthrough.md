# Release walkthrough

The scripted checklist for looking at every screen and role of HireFlow AI on the production-like
release stack (sprint 9, [R3](../sprints/sprint-09.md#r3--release-walkthrough)). It is done twice:
by a Playwright run that follows it step by step and saves a screenshot of each screen, and by the
owner in a browser, with those screenshots next to them. What looked wrong is listed under
[Findings](#findings), each fixed in a small PR or added to the [backlog](../backlog.md).

## Running it

```bash
make release-up                  # or: bash scripts/release.sh up   (README "Release check")
make release-demo                # the demo data (README "Demo data")
make release-walkthrough         # this checklist in Chromium, with screenshots (4 to 10 minutes)
make release-lighthouse          # Lighthouse on Home, a campaign and the review panel (about 3 minutes)
make release-check               # still the quick pass/fail gate
```

Without make: `bash scripts/release.sh walkthrough|lighthouse`. Extra arguments go to Playwright,
e.g. `bash scripts/release.sh walkthrough -g "09"` for one section. Lighthouse takes page names:
`bash scripts/release.sh lighthouse review-panel` measures that page only (`home`, `campaign`,
`review-panel`; about a minute).

- **Screenshots:** `frontend/walkthrough-results/index.html` shows every screen, light and dark
  side by side, in the checklist's order, then what the browser reported: axe violations of every
  impact (the E2E run fails only on serious and critical ones) and console errors or failed
  requests. The PNGs are in `frontend/walkthrough-results/screenshots/`, named like the steps
  below (`04d-review-panel-dark.png`). The folder is gitignored and emptied at the start of a run;
  a few are kept in [`screenshots/`](screenshots/).
- **Lighthouse:** `frontend/walkthrough-results/lighthouse/` (`*.report.html`, `summary.json`),
  kept across walkthrough runs. The script signs in through the login page in Playwright's
  Chromium and hands Lighthouse the session as a `Cookie` header; nothing is printed.
- **What it changes:** each run invites a new member (`walkthrough-<run>@example.com`, into both
  agencies) and creates one campaign for Harbourline Logistics with three uploads. The demo
  campaigns are only read. `make release-demo DEMO_FLAGS=--reset` deletes the walkthrough's
  campaigns with the demo's; the walkthrough members stay in Settings → Team.
- **Not a gate.** A step that cannot be done fails the run; findings (axe, console) do not.
- **The resume PDF:** the run uses Chromium's new headless mode (`channel: "chromium"`), which has
  the PDF viewer, so 04e shows the PDF embedded as a desktop browser does; it also fetches both
  links in the page and expects `200 application/pdf`. axe runs on that screen as on the others: it
  does not go into the viewer inside the `<object>`, and reported nothing there.

## Accounts

Every account's password is `SEED_USERS_PASSWORD` in `.env.release` (README "Release check").

| Account | Role | Sees |
|---|---|---|
| `owner@default.example` | Owner, Default agency | everything, all clients |
| `admin@default.example` | Admin | everything but renaming the agency and managing owners and admins |
| `recruiter@default.example` | Recruiter | campaigns, uploads, review, export; Settings → Profile only |
| `client.recruiter@default.example` | Recruiter limited to Quillfield Health | that client's campaigns (DevOps Engineer, Machine Learning Engineer) |
| `viewer@default.example` | Viewer | read-only |
| `owner@northbank.example` | Owner, Northbank Talent | the other agency only |
| `invited.recruiter@default.example` | pending invitation | (in Settings → Team) |

## The checklist

Each step: **do** what it says, **see** what it describes. The screenshot names are the Playwright
run's (`frontend/walkthrough-results/screenshots/<name>-{light,dark}.png`).

### 01 · Sign-in by password (signed out)

| # | Do | See |
|---|---|---|
| 01a | Open https://hireflow.localhost/campaigns signed out | The login page, "Sign in to HireFlow AI"; the address is `/login?next=%2Fcampaigns` |
| 01b | Sign in as `owner@default.example` with a wrong password | "Invalid email or password" in the form; the email stays, the password is cleared |
| 01c | Type the right password, Sign in | Back on Campaigns (the page asked for), signed in as Owner (Default agency) |

### 02 · An invitation and a password reset, through Mailpit (http://localhost:8026)

| # | Do | See |
|---|---|---|
| 02a | As the owner: Settings → Team → Invite a teammate, a new address, Recruiter, Send invitation | The dialog closes; the address is under Pending invitations |
| 02b | Open the email in Mailpit and its link (`https://hireflow.localhost/accept-invite#token=…`) in a private window | "Join Default agency", who invited you and as what; the email filled in; the token gone from the address bar |
| 02c | Enter a name and a password, Join | Home, "Good morning, <first name>", the user menu says Recruiter · Default agency |
| 02d | Signed out: Login → Forgot password?, the new address, Email me a link | "Check your email" (the same answer for an unknown address) |
| 02e | Open the reset email's link | "Choose a new password" |
| 02f | Enter a new password twice, Change password | The login page says the password has changed; the new password signs in |

### 03 · The agency switch (a member of two agencies)

The demo has no account in two agencies (backlog: "A seeded user in two agencies"), so this
section makes one: Northbank's owner invites the member of step 02.

| # | Do | See |
|---|---|---|
| 03a | As `owner@northbank.example`: Settings → Team → invite the step-02 address as Viewer. Signed in as that member, open the email's link | "Join Northbank Talent", "You're signed in as …", one Join button |
| 03b | Join, then open the agency button at the top of the sidebar | Agencies: Default agency (Recruiter) and Northbank Talent (Viewer), the current one ticked; Clients below, "All clients" ticked |
| 03c | Choose the other agency | Home of that agency (its campaigns, its people count); the user menu shows the role there |
| 03d | Sign out and in again | Straight to the agency used last (`/select-agency` only when none is active) |

### 04 · The owner's tour (demo data)

| # | Do | See |
|---|---|---|
| 04a | Home as `owner@default.example` | "N waiting for a first look · 3 open campaigns · … new resumes today"; **Ready for review**: unreviewed strong matches of open campaigns, best first; **Open campaigns** with their meters; "All uploads are processed." |
| 04b | Campaigns | The demo's four campaigns of two clients (and any walkthrough campaigns), one Closed (Machine Learning Engineer); filters by client, title, status |
| 04c | Open Senior Backend Engineer | The header sentence (9 applicants · 2 strong · 3 possible · 2 unlikely · 2 not a match, average 50); the ranked table, stages from New to Offer and Not a fit; a "Live" dot (the event stream) |
| 04d | Click the top candidate | The review panel: the next step (Mark as hired / Not a fit), the stage, the score and its breakdown, must-haves, recent experience, notes, J/K/S/Esc |
| 04e | The panel's **Resume** tab | The resume as uploaded, embedded in the panel, with Open in new tab and Download PDF; both links answer `200 application/pdf` (the walkthrough checks them), the download as an attachment. Review brings the evaluation back; J/K keep the tab |
| 04f | Open full profile | The Person: contact line, the application picker and stage, evaluation, profile, every application, notes |
| 04g | Back, the Uploads tab | The dropzone; ten resumes Done, one a revised resume of the same person (Elif Kettering) |
| 04h | Insights | Category distribution, score histogram, top skills (required ones marked), processing funnel; each with a Table toggle |
| 04i | Brief | The client, title, role, description, required skills, status; Save / Discard; Delete campaign (owners and admins) |
| 04j | Talent | Everyone who applied, one row per person: latest role, skills, applications, last seen |
| 04k | Search "python" | The rows narrow; the search is in the URL |
| 04l–o | Settings → Profile, Agency, Clients, Team | Name and password; the agency's name (owners); the clients with New client / archive; members with roles and client access, pending invitations |
| 04p | Ctrl+K (⌘K) | The command palette: Go to …, New campaign, Toggle theme |

### 05 · A campaign from brief to shortlist (`recruiter@default.example`)

| # | Do | See |
|---|---|---|
| 05a | Home → New campaign; paste a job description, Extract with AI; choose the client Harbourline Logistics, a title | "Filled in the role, 5 skills and the description. Seniority: senior." The role and skills filled in |
| 05b | Create campaign | The empty campaign, with Upload resumes |
| 05c | Uploads: drop three PDFs | Each row goes Queued → Extracting → Done without a reload (the event stream through Caddy), each with View candidate |
| 05d | Candidates | Ranked: a strong (90), a possible (59) and an unlikely match |
| 05e | Open the strong match; Stage → Phone screen | The stage saves at once; the next step becomes "Move to technical" |
| 05f | Open the possible match, Mark as screened; filter Match: Strong + Possible | The shortlist: two rows with their stages; the filter is in the URL |
| 05g | Export CSV; Insights | A CSV `applications_<id>.csv` in the table's order (Name, Email, Phone, Score, Category, Pipeline Stage, …); Insights of three applications |

### 06–10 · Every role

| # | Account | Do | See |
|---|---|---|---|
| 06a–b | `admin@default.example` | Home; Settings → Team | Owners and admins are read-only for an admin ("Only owners can change owners and admins"); recruiters and viewers have a role menu and actions |
| 06c | admin | Settings → Agency by URL | "You don't have access to this page", with Go to your profile |
| 07a–b | `recruiter@default.example` | Home; a campaign's Brief | Editable brief, no Delete campaign |
| 07c–d | recruiter | Settings; Settings → Clients by URL | Profile only; Clients: no access |
| 08a–b | `client.recruiter@default.example` | Home; Campaigns | Only Quillfield Health's campaigns ("All your clients" in the switcher); Talent is agency-wide |
| 08c | client recruiter | Senior Backend Engineer's URL (another client's) | "Campaign not found", nothing of it shown |
| 09a–c | `viewer@default.example` | Home; Campaigns; a candidate | No New campaign, no Export, no upload; the panel without stage or decision buttons |
| 09d | viewer | Settings → Team by URL | No access |
| 10a–b | `owner@northbank.example` | Home; Campaigns | Only Northbank Talent's three campaigns and 16 people |

### 11 · Phone width (390 × 844), light and dark

Every screenshot above is taken in both themes (the app follows the system theme; Theme in the
sidebar switches it). At phone width, as the owner:

| # | Do | See |
|---|---|---|
| 11a | The login page | One column, nothing cut off |
| 11b | Home | The summary wraps; the queue and campaigns stack |
| 11c | The menu button (top left) | The sidebar as a sheet over the page |
| 11d | Campaigns | The table scrolls sideways inside its frame |
| 11e | Senior Backend Engineer | Header, actions and filters wrap; the table scrolls sideways |
| 11f | A candidate | The review panel full width |
| 11g | Its Resume tab | Open in new tab and Download PDF only, no embedded viewer (phones show embedded PDFs badly or not at all) |
| 11h–i | Talent; Settings → Team | Both readable; wide tables scroll |

![Home, owner, light](screenshots/04a-home-light.png)
![The review panel, light](screenshots/04d-review-panel-light.png)
![The review panel's Resume tab, light](screenshots/04e-review-panel-resume-light.png)
![The agency and client menu](screenshots/03b-agency-switcher-light.png)
![The review panel at phone width, dark](screenshots/11f-phone-review-panel-dark.png)

*(Taken on 2026-12-07 from `master` before the fixes below: Home's queue still shows the closed
campaign's candidate, finding 1. The Resume tab from `master` at `a439577`, after #74.)*

## Lighthouse

Lighthouse 13.7 on the release stack's production build (`make release-lighthouse`, 2026-12-07,
Docker Desktop on Windows, the stack idle, `master` at `0771919`), signed in as the demo owner;
"desktop" is Lighthouse's desktop preset, "mobile" its default (a mid-range phone, 4× CPU slowdown,
slow 4G).

| Page | Preset | Performance | Accessibility | Best practices | FCP | LCP | TBT | CLS |
|---|---|---|---|---|---|---|---|---|
| Home | desktop | 100 | 100 | 100 | 0.3 s | 0.7 s | 50 ms | 0 |
| Home | mobile | 82 | 100 | 100 | 0.9 s | 2.8 s | 570 ms | 0 |
| Campaign (Senior Backend Engineer) | desktop | 96 | 100 | 100 | 0.3 s | 1.0 s | 150 ms | 0 |
| Campaign | mobile | 43 | 100 | 100 | 1.0 s | 4.7 s | 1,260 ms | 0.325 |
| Review panel (`?open=` the top candidate) | desktop | 81 | 100 | 100 | 0.3 s | 1.2 s | 380 ms | 0.007 |
| Review panel | mobile | 29 | 100 | 100 | 1.0 s | 6.4 s | 3,920 ms | 0.36 |

Main opportunities:
- **Unused JavaScript, 186 KiB on the campaign page and the review panel**, most of it Recharts
  (about 120 KiB compressed), which only the Insights tab uses. **Fixed** (finding 4): the Insights
  tab is loaded when it opens.
- **Layout shift on phones (CLS 0.33–0.36)**: the workspace's tab block moves once the campaign
  and its counts arrive (the skeleton is shorter than the header it stands for), and the panel's
  body once the Person loads. Backlog (finding 10).
- **Main-thread time on a throttled phone**: 2–4 s of script evaluation, most in the shared
  framework chunk; the review panel adds the table and the panel at once. Backlog with finding 10;
  measure again after the Recharts split.
- **Back/forward cache is off** because pages and API answers are `Cache-Control: no-store`. That
  is on purpose (E2-09: after signing out, Back shows no data), so it stays.
- Accessibility and best practices are 100 on every page and preset. (Lighthouse runs a subset of
  axe; the walkthrough's own axe run found more, findings 2 and 6–8.)

**The review panel again, with the Resume tab** (#74 merged, `master` at `a439577`, the fixes not
yet merged; two runs, `bash scripts/release.sh lighthouse review-panel`). The panel opens on its
Review tab (the tab is not in the URL), so this measures the page with the Resume tab's code in it:

| Page | Preset | Performance | Accessibility | Best practices | FCP | LCP | TBT | CLS |
|---|---|---|---|---|---|---|---|---|
| Review panel | desktop | 96, 93 | 100 | 100 | 0.3 s | 1.0 s | 140, 190 ms | 0.007 |
| Review panel | mobile | 41, 48 | 100 | 100 | 0.9 s | 4.8, 4.5 s | 1,250, 880 ms | 0.348, 0.328 |

No cost from the Resume tab: the same 186 KiB of unused JavaScript and the same layout shift, and
better scores than the first run (81 and 29), which looks like run-to-run variance on a laptop. Single runs differ by 5 to 15 points on mobile; compare
the opportunities more than the scores.

Re-measure after the fixes merge: `make release-up` (rebuilds the frontend) and
`make release-lighthouse`.

## Findings

From the Playwright run (its axe and console records), Lighthouse, and reading every screenshot.
**Fixed** ones are each a branch from `master` with its own tests (the D1–D3 pattern); the rest are
in the [backlog](../backlog.md) under "Release walkthrough (R3)" with the reason they wait.

| # | Finding | Where | Outcome |
|---|---|---|---|
| 1 | Home's **Ready for review** listed a closed campaign's unreviewed strong match (Machine Learning Engineer, filled with a hire); for the recruiter limited to Quillfield Health it was the only item | Home (04a, 08a) | **Fixed**: `r3-fix-home-closed-campaigns` (the queue takes active campaigns only) |
| 2 | **Command palette, axe critical** `aria-required-children`: cmdk's separator is a `role=separator` inside the listbox; its hidden title sat outside the dialog, in the page, on every screen (part of axe's `region` on every screen); the search box had an empty label | Ctrl+K (04p), every screen | **Fixed**: `r3-fix-command-palette-a11y` |
| 3 | A person's breadcrumb said **People** while the sidebar, the page and the palette say **Talent** | Person profile (04f) | **Fixed**: `r3-fix-talent-breadcrumb` |
| 4 | **Recharts in the campaign page's bundle**, unused until Insights opens (Lighthouse: 186 KiB unused JS, mobile performance 43 and 29) | Campaign, review panel | **Fixed**: `r3-fix-lazy-insights` (`next/dynamic`) |
| 5 | **Talent's "Latest role" empty for everyone**: the API read `title` from the work experience; the extraction writes `role` | Talent (04j) | **Fixed**: `r3-fix-talent-latest-role` |
| 6 | The **sidebar is not a landmark** (axe moderate `region` on every signed-in screen: the sidebar's groups and the Settings link) | Every screen | Backlog: wrap the shell's sidebar in a `nav`; it touches the shell and the E2E selectors, more than a small fix |
| 7 | **"Campaign not found" has no `h1`** (axe moderate `page-has-heading-one`), and the breadcrumb shows `#658bc0d8` | 08c | Backlog: a heading level for the workspace's empty and error states |
| 8 | The agency button's accessible name reads "Default agency All clients : change the agency or client" | Sidebar | Backlog (wording only) |
| 9 | Home's "**N waiting for a first look**" counts unreviewed applications of closed campaigns too (`/stats` is agency-wide), so it is larger than the queue after fix 1 | Home | Backlog: decide whether `/stats` counts open campaigns only; a contract change |
| 10 | **Phones: layout shift (CLS 0.33–0.36) and 2–4 s of script** on the campaign page and the review panel | Lighthouse mobile | Backlog: reserve the header's height in the skeleton; re-measure after fix 4 |
| 11 | At phone width the **candidates table scrolls sideways**; the match label is cut at the edge | 11e | Backlog: a stacked row layout under `sm` |
| 12 | The review panel's **recommendation** ("Proceed to technical interview") is the AI's at scoring time, shown unchanged for a candidate already at Offer | 04d, 11f | Backlog: label it as the AI's suggestion, or hide it past that stage |
| 13 | **Insights' histogram sentence** says "Most score 20–29 (1)" when every bucket has one | 05g | Backlog: say "most" only for a single largest bucket (copy; the fix cap was reached) |
| 14 | **Relative times** differ by screen ("0 seconds ago" in the table, "about 2 hours ago" on Talent, "2 hours ago" on Home) | 05e, 04j | Backlog: one helper, "just now" under a minute |
| 15 | The sidebar's **Campaigns count** is the active campaigns (3) while the list shows every status (4) | Sidebar, 04b | Backlog: label it ("3 open") or count what the list shows |
| 16 | **Seeded names** make the demo read oddly: "Good morning, Client", "Owner (Default agency)" in Team | 08a, 06b | Backlog: give the seeded accounts people's names (seed_users) |
| 17 | The read-only panel's **"Open full profile"** sits indented where the hidden buttons were | 09c | Backlog (spacing) |
| 18 | **No demo account is in two agencies**, so the switch needs an invitation first (section 03) | 03 | Existing backlog item "A seeded user in two agencies" |
| 19 | **No screen shows a resume's PDF** (found in R2) | 04e, 11g | **Fixed in #74** (the review panel's Resume tab); the walkthrough now checks it |
| 20 | A click on a candidate row while the table first renders once did not open the panel (the walkthrough retries); not reproduced by hand | 09c | Noted; the walkthrough's `openReview` retries. Watch for it in E2E |
| 21 | Duplicate lines in "Recent experience" and project names repeated as descriptions | 04d, 04f | Not a bug: the fake AI provider's extraction (one entry per role-like line). With `AI_PROVIDER=gemini` the model writes them |
| 22 | Back/forward cache off (`no-store`) | Lighthouse | Intended (E2-09); no action |

Nothing broken in the flows themselves: every step of the checklist works on the release stack
with the demo data, in both themes and at phone width, with no console error and no failed request
other than the expected 401s and 404s.

## Owner's walkthrough

The Playwright run is the scripted half. The owner then walks through the same checklist in a
browser on https://hireflow.localhost (trust Caddy's certificate first, README "Release check"),
with `frontend/walkthrough-results/index.html` open next to it, and adds what they find to the
table above.
