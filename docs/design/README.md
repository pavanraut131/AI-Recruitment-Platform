# HireFlow AI design guide

How the app looks and talks since the D1 redesign. The approved direction is three mock-up
screens; this guide is the short version of what they decided, and how the app's code
carries it out. When a screen and this guide disagree, fix the screen.

- **Mock-ups:** open `mockups/home.html`, `mockups/candidates.html` and
  `mockups/candidates-dark.html` by double-click (self-contained, Google Fonts only).
  `source/` keeps the original canvas files they were made from (`*.dc.html`: markup with
  `{{holes}}`, `<sc-for>` loops and the sample data in `renderVals()`); they need the
  canvas's `support.js` to render.
- **Tokens:** `frontend/src/styles/tokens.css`. **Components:** `frontend/src/components`,
  the score display in `components/application/score.tsx`.
- **Live gallery:** `/dev/ui` in a development build shows every token, the type scale and
  the score display in light and dark side by side.

## Palette and tokens

Neutral paper and ink greys and **one** accent, a deep forest green. Colour means
something: the accent is for the primary action, links, selection, focus and strong
matches; amber is for possible matches; everything else is grey.

| Role | Token (Tailwind class) | Light | Dark |
|---|---|---|---|
| Page surface (main column) | `--background` (`bg-background`) | `#FFFFFF` | `#17171A` |
| Paper behind it (sidebar, wells) | `--canvas` (`bg-canvas`) | `#F7F7F5` | `#111113` |
| Sunken (hover, chips, tracks) | `--muted`, `--secondary`, `--accent` | `#F1F1EE` | `#1E1E22` / `#26262B` |
| Ink: names, numbers, headings | `--foreground` (`text-foreground`) | `#18181B` | `#EDEDEF` |
| Ink-2: sentences | `--ink-2` (`text-ink-2`) | `#45454B` | `#BDBDC3` |
| Ink-3: meta, captions, dates | `--muted-foreground` | `#66666D` | `#9A9AA2` |
| Hairlines | `--border` (`border`) | `#E6E5E1` | `#2A2A2F` |
| Control outlines | `--input` | `#D9D8D3` | `#36363C` |
| Accent | `--primary`, `--ring` | `#1F5C4A` | `#86C9AE` |
| Accent tint (chips, avatars, bulk bar) | `--primary-soft` | `#E6EFEA` | `#1B2D26` |
| Selected table row | `--row-active` + 2px accent inset | `#EEF3F0` | `#1C2A24` |
| Strong match | `--category-strong` | `#1F5C4A` | `#86C9AE` |
| Possible match | `--category-moderate` | `#94570F` | `#E3A75E` |
| Unlikely / not a match | `--category-weak`, `--category-rejected` | `#7A7A80` (text `#66666D`) | `#9A9AA2` |
| Errors, missing must-haves | `--destructive` | `#A3361F` | `#F0937D` |
| Charts | `--chart-1` accent … `--chart-5` light grey | | |

Rules:

- Components use the classes, never hex. The shadcn names are kept so upstream
  components work unchanged.
- `npm run check:contrast` checks every text and UI pair in both themes (AA: 4.5:1 text,
  3:1 graphics), including text on a selected row and on the paper. Add a pair when you add
  a token.
- Text in a category colour uses `--category-*-foreground`; the unlikely grey for text is
  ink-3, because `#7A7A80` is 4.3:1 on white.

## Type

**Instrument Sans** for everything, loaded through `next/font/google` (downloaded at build
time, served by the app). Figures are tabular everywhere (`font-variant-numeric:
tabular-nums` on `body`), so scores and counts line up in columns and in sentences.

| Use | Size | Class |
|---|---|---|
| Screen title | 26px, semibold | `text-title font-semibold tracking-tight` |
| Review panel name | 20px, semibold | `text-xl font-semibold` |
| Section heading | 15px, semibold | `text-section font-semibold` |
| Summary sentence | 16px, ink-2 | `text-base text-ink-2` |
| Body | 14px | `text-sm` (the default) |
| Meta, tables, block headings | 13px | `text-dense` |
| Table headers | 12px, ink-3 | `text-xs text-muted-foreground` |
| The panel's big score | 36px, semibold | `text-score font-semibold` |

`cn()` (`@/lib/utils`) knows the custom sizes, so `cn("text-dense", "text-muted-foreground")`
keeps both. Import it from there, not from the `cn` package.

## Spacing and layout

- **One focal point per screen.** Home: the review queue. Workspace: the candidates table
  (and the open candidate). Everything else is quieter.
- **No KPI card grids.** Numbers go in a sentence ("94 applicants. 4 strong, 40 possible…")
  or a slim inline meter.
- **Hairlines, not boxes.** Sections and tables sit under a 1px `border-t`; no outer card
  borders. A tinted well (`bg-canvas`, rounded) is for one special area per screen, like
  the job-description extractor or the dropzone.
- **Page frame:** `max-w-[1080px]`, gutters `px-4 sm:px-8 lg:px-14`, `pt-6 pb-14`; 40px
  between blocks on Home, 20–24px inside the workspace. The workspace is wider
  (`max-w-[1440px]`) and the sidebar collapses to an icon rail there.
- **Tables are dense and readable:** 13px, two-line candidate cell (name in ink, email in
  ink-3), 8px row padding, no zebra. The selected row is tinted (`bg-row-active`) with an
  accent inset edge; checked rows are grey.
- **Radii:** 8px controls, 6px small controls, 10–12px wells, full for pills and avatars.
- **Motion:** colour and opacity only, at most 150ms, none with `prefers-reduced-motion`
  (`globals.css`). No bounces, no slide-ins beyond the panel.
- **Focus:** a 2px accent outline, 2px offset, on everything focusable.
- **Phone width:** one column, 16px gutters, wide tables scroll inside their own container,
  never the page.

## The score display

Every score reads the same way: **the number, a 5-segment meter and a plain-word label.**

```
90 ▮▮▮▮▮ Strong match      59 ▮▮▮▯▯ Possible match      28 ▮▯▯▯▯ Unlikely match
```

- One segment per 20 points, rounded (`ScoreSegments`). Segments take the category's
  colour; empty ones are hairline grey. The meter is decorative (`aria-hidden`): the number
  and the label carry the value.
- Labels (the API's values do not change): `strong_match` → **Strong match**,
  `moderate_match` → **Possible match**, `weak_match` → **Unlikely match**,
  `rejected` → **Not a match**. In a sentence: strong, possible, unlikely, not a match.
- Components: `ScoreCell` (number + meter, `withLabel` for the label), `MatchLabel`,
  `ScoreHeadline` (the review panel's big number), `MustHaveChips`, `ScoreBreakdown`
  ("How the score adds up": thin neutral bars, "40 / 40").
- Unscored: a dash, no meter, and a sentence that says why where there is room.

## Voice and microcopy

Plain, specific, recruiter vocabulary. Write what a good recruiter would say to a
colleague.

1. **Sentence case** everywhere: titles, buttons, tabs, headings.
2. **No exclamation marks.** No "AI-powered", "Scored by the AI", "smart", "magic".
3. **Verbs on buttons**, named after what happens: "Move to phone screen", "Upload
   resumes", "Create campaign". Not "Submit", "OK", "Proceed".
4. **Recruiter words:** candidates, applicants, must-haves, phone screen, not a fit,
   brief, shortlist. Not "entities", "records", "rejected_manual".
5. **Numbers in sentences**, with the figure first: "12 candidates are waiting for a first
   look". Real numbers only; never invent one to fill a sentence.
6. **Empty states say what to do next**, in two lines: what is (not) there, then the
   action. "No candidates yet. Upload their resumes…" with an "Upload resumes" button.
7. **Errors say what happened and what to try:** the API's problem title and detail, and
   "Try again".
8. **No ticket numbers, no internals** in the UI ("arrives with E2", "deleted meanwhile?").

| Don't | Do |
|---|---|
| Moderate match | Possible match |
| Unreviewed | New |
| Reject | Not a fit |
| Scored by the AI | (say nothing; the score speaks) |
| Upload resumes and HireFlow AI will extract, score and rank each candidate here. | Upload their resumes. Each one is read, scored against this campaign's must-haves and ranked here. |
| Applications: 94 · Strong matches: 4 · Average score: 48 | 94 applicants. 4 strong, 40 possible, 45 unlikely and 5 not a match. Average score 48. |
| Workspace and account settings arrive with agencies and sign-in (E2). | Agency and account settings arrive with sign-in. Until then, edit a campaign from its Brief tab. |
| Extracting / Analysing | Reading / Scoring |
| Saved automatically as you type | Saves as you type |
| No results found. | Nothing matches. Try a page name, like Campaigns. |

## How the mock-ups map to the app

| Mock-up | App | Where the data differs |
|---|---|---|
| Home (`Main.dc.html`, then `mockups/home-v2.html`) | `/`, `features/home` | Home v2 (H2), as the mock-up draws it, in its three states. The header keeps the title, the small greeting above it and the day's numbers as one quiet row; with a client chosen in the switcher, "Only Finch Pay. Show all clients" sits under the title. **Ready for review** lists `ready_for_review` (strong, then possible under a divider; first 6, "See all N" expands to the 10 Home sends, and the footer says the rest wait in each campaign's Candidates tab); a row has the current role, the one-line reason, campaign, client, score and when scored, and Shortlist (to Screened), Not a fit and Move stage, with a toast and Undo; its actions show on hover with a mouse at desktop width and always otherwise. J / K / S / Enter as in the workspace. New matches from the poll wait behind an "N new" pill (announced politely), a row that was already waiting below the first ten slots in quietly. With the queue empty, the next-best actions take its place, ranked; "N unlikely matches" opens the campaign with the most of them, filtered to unlikely and not a fit. **Pipeline** sums the listed campaigns' `counts.by_stage`; a stage lists its campaigns, each a link to the Candidates tab filtered by stage (New opens the tab unfiltered: the tab has no "no stage yet" filter). Campaign cards draw the stacked bar in `--chart-*` tokens (never amber) with its legend in words, take dropped PDFs (and an Upload button), and the processing line says "last one at 08:12". **This week** has two sparklines. **Getting started** is the focal well for a new agency and a side block later; "hidden" is per user and agency in local storage. Still polling while resumes process (5 s; the event stream is H3). |
| Agency switcher (sidebar top) | `WorkspaceSwitcher` (`components/app-shell`) | As drawn (E2-10): the agency's initial on an ink tile, its name, then the client Home and Campaigns show ("All clients"). Its menu lists the user's agencies with their role (only for someone in more than one), then the clients, with a line on what the choice filters and "Manage clients" for admins. The product's name stays on the sign-in pages. |
| User (sidebar foot: avatar, name, role) | `UserMenu` (`components/app-shell`) | As drawn, under a hairline: initials on the accent tint, the name, then role · agency. Its menu adds the email, Profile and Sign out. |
| Candidates (`Candidates.dc.html`) | `/campaigns/[id]`, `features/campaigns` + `features/applications` | Header: the client above the title in ink-3, where the mock has "Campaigns / Finch Pay" (the top bar's breadcrumbs already lead back); "Created 12 Nov" (no opened-at date), average instead of median score (the stats have no median). Table rows show the email under the name (no current role on an application). "Applied" is "Updated", the column the API sorts by. The panel overlays the table on narrow screens and sits beside it on wide ones; it is non-modal, so J/K keep working. Location is not shown (not extracted). The panel has two tabs (R3): Review, the mock's content, and Resume, the PDF as uploaded with "Open in new tab" and "Download PDF" (links only at phone width, or where the browser shows no PDFs in a page). |
| Candidates, dark (`CandidatesDark.dc.html`) | Same, `.dark` tokens | Follows the system theme, or the sidebar's Theme menu. |

Screens the mock-ups did not draw (campaign list, new campaign, Uploads, Insights, Brief,
Person profile, Talent, `/dev/ui`) follow the same rules: page frame, hairlines, one
primary action, the score display, the voice.

**Settings** (`/settings/*`, E2-10) uses the page frame with the title "Settings", then the
sections as tabs (links, the workspace's line style), each shown only to a role that can use it.
A section is a 15px heading with one ink-2 sentence and, on the right, its one primary action
("Invite a teammate", "New client"), over a hairline table like the campaign list. Dialogs have
a section-size title, a sentence, the form, and a footer with a ghost Cancel and a verb button
("Send invitation", "Save access", "Add client"); a choice with consequences is a radio group
with a line under each option (the roles, all or some clients). What would remove access or
hide something (Deactivate, Archive, Revoke) asks first in an alert dialog that says what
happens and that it can be undone. A row the user can't change says why in a 12px ink-3 line
under its role ("Only owners can change owners and admins.", "You can't change your own role or
access."). One-click changes (a role, Resend, Restore) confirm in a toast, and a refusal shows
the API's sentence as it is ("The agency needs at least one active owner").

**What a role can't do is not there** (EPIC-02 §9.2): no greyed-out Upload or Export for a
viewer, the buttons are simply absent, and where a screen's main content would be the action
(the Uploads tab's dropzone), one sentence says who does it ("Recruiters, admins and owners
upload them."). A page the role can't use at all, opened by its URL, shows the no-access state:
a lock in a muted circle, "You don't have access to this page", the role and agency in a
sentence ("As a viewer in Northbank Talent, you can't create campaigns."), who can, and an
outline button back.

The sign-in pages (`/login`, `/forgot-password`, `/reset-password`, `/accept-invite`,
`/select-agency`; E2-09) have no sidebar: the paper (`bg-canvas`) with the mark and the
product name, then one white panel (400px, 12px radius, a hairline) holding a 20px title,
the form and one full-width primary button. When Google or Microsoft sign-in is configured,
"Continue with Google" / "Continue with Microsoft" come first as full-width outline buttons
with the providers' own marks (the one place colours are not tokens: their branding asks for
it), then a hairline with "or". Messages above or under the form are tinted
blocks (`FormAlert`: an error in the destructive tint, a notice in sunken grey, a success in
the accent tint), never toasts. Wording follows the voice: "Sign in to HireFlow AI", "Email
me a link", "Change password", "Join Northbank Talent"; errors say what happened and what to
try ("Too many attempts. Try again in 14 minutes.").

## Home v2 (approved)

**Status: approved by the owner on 2026-12-11; built in H1 (data) and H2 (frontend).** Mock-up: `mockups/home-v2.html` (open by
double-click; self-contained, the font embedded). A bar at its top switches three states (a busy
agency, the queue empty with work elsewhere, a brand-new agency), light and dark, and simulates
a new strong match and a drag-over. Screenshots of each state, light and dark at 1440px and
390px, and of the interactions, are in `mockups/home-v2/`. Tickets: `../specs/HOME-v2.md`.

The problem (owner review): once "Ready for review" is empty, Home's main column is one sentence.
v2 keeps the queue as the one focal point but makes sure Home is **never blank** and that
**every line leads to an action**. Nothing here adds a KPI card grid: numbers stay in sentences,
slim meters and one quiet row of counts.

| Block | What it is for | Data: existing / **new** |
|---|---|---|
| Header row | The day in one line: waiting for a first look, open campaigns, new resumes today, the date. As today. | `Stats.applications.by_stage.unreviewed`, `Stats.campaigns.active`, `counts.new_resumes_24h` |
| **Ready for review** (focal point) | Every unreviewed strong, then possible, match across open campaigns, best score first; first 6 rows, "See all 12". A row: name, current role, a one-line reason, campaign and client, score, when scored. On hover or focus, and always on touch screens: **Shortlist** (moves to Screened), **Not a fit**, **Move stage ▾**; a toast with Undo. Keys as in the workspace: J / K, S (change stage), Enter (review). Possible matches sit under a small "Possible matches" divider. | **`Home.ready_for_review: {total, items}`**; per item **`person.current_role`** and **`summary`** (the first strength, or the summary's first sentence); stage changes through the existing `updateApplication` (`PATCH /applications/{id}`) |
| Queue empty: next-best actions | The queue's place is taken by the needs-attention items, ranked (an offer waiting, people stuck in a stage, failed uploads, a quiet campaign), then "5 unlikely matches haven't had a first look". Each has one button. So the screen never reads "nothing to do" while there is something to do. | The needs-attention counts below; unlikely = `by_stage.unreviewed` minus the queue's total |
| **Needs attention** (busy days) | Failed uploads, talent-pool suggestions waiting for a decision (one line per campaign, for roles that decide them; E8-07), candidates in one stage for 7+ days, offers waiting 5+ days, campaigns with no activity this week. One line each, one button. Hidden when empty. | Failed: `counts.failed` (exists; "Retry" can call `retryFailedResumes`). **New:** `Home.attention` with `stuck` (per stage), `offers_waiting` and `quiet_campaigns`; stuck and waiting need **`Application.stage_changed_at`** (a column, set when the stage changes) |
| **Pipeline** | New → Screened → Phone screen → Technical → Offer → Hired across open campaigns, each a count with a thin bar; clicking one lists the campaigns with that stage's count, each opening the Candidates tab filtered to it. "26 not a fit" quiet at the end. | `Stats.applications.by_stage` (exists, workspace-wide); per campaign **`Campaign.counts.by_stage`** (the `StageCounts` shape) |
| **Open campaigns** (side) | Title, client, applicants; the D1 stacked bar (new grey, in progress mid-green, offer and hired accent; the track is not-a-fit and unscored); its legend in words. Each card is a **drop target**: drag PDFs from the desktop and every card shows a dashed edge, the one under the pointer says "Drop to upload 3 resumes to …". An Upload button appears on hover (always on touch). Under the list: the processing line, now with **"last one at 08:12"**. | **`counts.by_stage`**, **`HomeProcessing.last_processed_at`**; upload is the existing `uploadResumes` (`POST /campaigns/{id}/uploads`) |
| **This week** (side) | Resumes received and strong matches, each a number, a 7-day sparkline (inline SVG, the number carries the value) and the change on last week. | **`Home.week: {days: [{date, resumes, strong_matches}] × 7, previous: {resumes, strong_matches}}`** |
| **Getting started** | A new agency's focal point (a tinted well, the one well on the screen): add a client, create a campaign, upload resumes, invite a teammate. Each step ticks itself off from real data; the next step is the one primary button (the header's New campaign steps back). Later it shrinks to a side block with what is left, and can be hidden. | **`Home.onboarding: {client, campaign, resume, teammate}`** booleans (exists-queries over clients, campaigns, resumes, members and invitations); "hidden" per user, local storage at first |
| **Live updates** | A new match does not push rows under the pointer: counts update at once, and a "1 new" pill appears beside the queue's heading; clicking it slots the row in, tinted for a few seconds with a "New" tag, and focuses it. Screen readers hear it through a polite live region. | **A workspace event stream** (`GET /api/v2/events`, the same `resume_update` events with `campaign_id`, plus `application_scored` with `category`); until then Home keeps polling while something processes |

Decisions and trade-offs:

- **"Shortlist" = move to Screened.** The product has no shortlist stage; Screened is the first
  step forward. If "Shortlist" reads well, the review panel's "Mark as screened" could adopt it.
  The button is **Not a fit**, never "Reject" (voice).
- **S opens Move stage**, as in the workspace, rather than shortlisting directly; the menu's
  first item is Screened, so S then Enter shortlists.
- **Attention items move up when the queue empties** instead of a second, duplicated list.
  The owner's example "4 possible matches are waiting" cannot occur there, because possible
  matches are in the queue; the equivalent is the unlikely matches nobody has looked at.
- **Amber stays for possible matches.** The D1 mock drew offers in amber; v2 uses the chart
  greens for the stage bar so colour keeps one meaning.
- **Phone width:** one column, the sidebar behind a menu button, queue rows stacked with their
  actions visible (no hover on touch), the pipeline as 3 × 2.
- **Deferred:** an activity feed ("Asha moved to Phone screen by Priya") needs a stage-history
  table (who, from, to, when); `stage_changed_at` is the minimum for "stuck" and "waiting".
  Per-teammate queues, snoozing an attention item and "interviews this week" (no calendar) are
  out of scope.
