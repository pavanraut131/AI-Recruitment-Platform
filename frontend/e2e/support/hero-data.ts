import { textPdf } from "./resume-pdf"

/**
 * The hero flow's data. Scores are fixed in advance (EPIC-07 §6.4,
 * backend/app/modules/hiring/scoring.py): the fake AI reads the job
 * description's five skills as must-haves and its "5+ years" as the minimum,
 * and finds a must-have met when the resume names it. With no nice-to-haves,
 * score = 100 × (0.9 × share of must-haves met + 0.1 × min(1, years / 5));
 * strong ≥ 75 (with no must-have missing), moderate ≥ 50, weak ≥ 25, below
 * that low. Projects, education and writing no longer count.
 *
 * Every run gets a fresh id, used in the campaign title and the e-mails, so a
 * run never depends on (or collides with) data from an earlier one.
 *
 * A run that refreshes the README's screenshots (E2E_SCREENSHOT_DIR set) uses
 * friendly demo names instead: no run id in the title, e-mails or file names.
 * It relies on a fresh stack (the default of `make e2e`), where nothing else
 * has those names; `searchTerm` then finds the three people by their domain.
 */
export const PITCH = !!process.env.E2E_SCREENSHOT_DIR

export function newRunId(): string {
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`
}

/** The campaign's title. */
export function campaignTitle(runId: string): string {
  return PITCH ? "Senior Python Engineer, platform team" : `E2E ${runId} Python platform`
}

/** What Talent is searched for to find this run's three people (and no one else). */
export function searchTerm(runId: string): string {
  return PITCH ? "@northbank.example" : runId
}

/** The fake reads the first sentence as the role and these five vocabulary skills. */
export const JOB_DESCRIPTION =
  "Senior Python Engineer. 5+ years building APIs with Python, FastAPI, PostgreSQL, Docker and AWS. " +
  "You will own the data platform behind our hiring products and mentor two engineers."
export const EXTRACTED_ROLE = "Senior Python Engineer"
export const EXTRACTED_SKILLS = ["Python", "PostgreSQL", "FastAPI", "Docker", "AWS"]

export type Candidate = {
  name: string
  email: string
  filename: string
  /** The match label the UI shows for the category (strong, moderate, weak). */
  category: "Strong match" | "Possible match" | "Unlikely match"
  score: number
  pdf: Buffer
}

export function heroCandidates(runId: string): Candidate[] {
  const email = (local: string) => (PITCH ? `${local}@northbank.example` : `${local}.${runId}@example.com`)
  const file = (slug: string) => (PITCH ? `${slug}-cv.pdf` : `${slug}-${runId}.pdf`)
  return [
    {
      // 5/5 skills, 8 of 5 years: 100 × (0.9 × 1 + 0.1 × 1) = 100
      name: "Asha Verma",
      email: email("asha.verma"),
      filename: file("asha-verma"),
      category: "Strong match",
      score: 100,
      pdf: textPdf([
        "Asha Verma",
        email("asha.verma"),
        "Senior Software Engineer",
        "8 years of experience building APIs with Python, FastAPI, PostgreSQL, Docker and AWS.",
        "B.Tech in Computer Science",
        "Project: Hiring analytics platform on AWS with Python and PostgreSQL",
        "Project: Event pipeline with FastAPI and Docker",
      ]),
    },
    {
      // 3/5 skills, 4 of 5 years: 100 × (0.9 × 0.6 + 0.1 × 0.8) = 62
      name: "Rahul Iyer",
      email: email("rahul.iyer"),
      filename: file("rahul-iyer"),
      category: "Possible match",
      score: 62,
      pdf: textPdf([
        "Rahul Iyer",
        email("rahul.iyer"),
        "Backend Developer",
        "4 years of experience with Python, FastAPI and Docker.",
        "B.Sc in Computer Science",
        "Project: Internal tools in Python for the finance team",
      ]),
    },
    {
      // 2/5 skills, 2 of 5 years: 100 × (0.9 × 0.4 + 0.1 × 0.4) = 40
      name: "Meera Nair",
      email: email("meera.nair"),
      filename: file("meera-nair"),
      category: "Unlikely match",
      score: 40,
      pdf: textPdf([
        "Meera Nair",
        email("meera.nair"),
        "Junior Data Analyst",
        "2 years of experience with Python, PostgreSQL and spreadsheet reporting.",
        "Bachelor of Commerce",
      ]),
    },
  ]
}
