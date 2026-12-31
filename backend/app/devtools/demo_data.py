"""What the demo data contains (sprint 9, R2): a pure, deterministic plan, and each resume's PDF.

Nothing here touches the database or the API; :mod:`app.devtools.seed_demo` carries the plan out
through the API. Everything is fictional: people's names are combinations of first and last
names from short lists, every email is on an ``.example`` domain, phones are in the US
``555-01xx`` range reserved for fiction, and the companies, clients and universities are invented.
Each PDF says so in its footer.

The two agencies are the ones :mod:`app.devtools.seed_users` creates (``default`` and
``northbank``), so the demo signs in with the same accounts. Each gets two named clients (next to
the "General" client it already has), three or four campaigns run for them, and its own
candidates: 24 in the default agency and 16 in Northbank Talent, 40 in all.

Scores (E7-03). The fake AI provider (``AI_PROVIDER=fake``, :mod:`app.modules.ai.fake`) reads a
campaign's brief as its required skills (must-haves) and the years its description asks for, and
judges a must-have met when a passage of the resume names it; the score is computed from those
verdicts (``hiring.scoring``: 70 points for the must-haves, 10 for the years, the nice-to-haves'
20 going to the must-haves when there are none). Each primary application has a *tier*, and
the candidate's resume is written for it: ``strong`` (all five required skills, 5-11 years: a
strong match, which needs every must-have), ``moderate`` (three skills, 3-5 years: about 60),
``weak`` (one or two skills, 1-3 years: about 20 to 45) and ``poor`` (at most one skill, at most
a year: under 25). So every campaign's ranked table has strong, moderate, weak and low matches.
A second application reuses the same resume against another campaign's skills and scores
whatever that gives. With ``AI_PROVIDER=gemini`` the model reads the same resumes and scores
them its own way.

Only the vocabulary skills a candidate *has* may appear in their resume's text (the fake finds a
skill anywhere, "the rest of" would count as REST), and ``N years`` appears once: the tests check
both for every resume.

Special cases (the ticket's): some people apply to two campaigns of their agency (the same
resume to both), and one person sends a near-duplicate: a revised resume, later, to the same
campaign, with the email in other letter case and the phone in another format. The matching
resolves it to the same Person and the same Application (``UNIQUE(campaign, person)``), which
then shows the newer resume.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from app.devtools import demo_pdf
from app.devtools.demo_pdf import ACCENT, GREY, Block, Rule, Text
from app.modules.ai.fake import SKILL_VOCABULARY

SEED: Final = 20261130
Tier = Literal["strong", "moderate", "weak", "poor"]
TIERS: Final[tuple[Tier, ...]] = ("strong", "moderate", "weak", "poor")
Stage = Literal["screened", "phone_call", "technical", "offer", "hired", "rejected_manual"]

# Candidates' email domains; ``seed_demo --reset`` deletes the People known by these.
EMAIL_DOMAINS: Final = ("mailbox.example", "postbox.example", "inbox.example", "letterbox.example")
FOOTER: Final = (
    "Fictional resume generated for the HireFlow AI demo. Any resemblance to real people or "
    "companies is coincidental."
)


# ── The plan's shape ─────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class CampaignSpec:
    key: str
    title: str
    role: str
    client: str
    description: str
    required_skills: tuple[str, ...]
    # Skills that go with the role without being required: they colour the resumes.
    related_skills: tuple[str, ...]
    # Closed once its candidates are staged (the demo shows a finished campaign).
    close: bool = False


@dataclass(frozen=True, slots=True)
class AgencySpec:
    slug: str
    clients: tuple[str, ...]
    campaigns: tuple[CampaignSpec, ...]
    # A recruiter who sees only this client's campaigns, and a pending invitation.
    limited_client: str
    # Candidates whose first application is to each campaign, in campaign order.
    primaries: tuple[int, ...]
    # (from campaign, to campaign, how many): people who also apply to a second campaign.
    second_applications: tuple[tuple[str, str, int], ...]

    @property
    def domain(self) -> str:
        return f"{self.slug}.example"

    @property
    def limited_recruiter_email(self) -> str:
        return f"client.recruiter@{self.domain}"

    @property
    def invitation_email(self) -> str:
        return f"invited.recruiter@{self.domain}"

    def campaign(self, key: str) -> CampaignSpec:
        return next(c for c in self.campaigns if c.key == key)


@dataclass(frozen=True, slots=True)
class Job:
    title: str
    company: str
    period: str
    bullets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    key: str
    agency: str
    first: str
    last: str
    email: str
    phone: str
    city: str
    headline: str
    tier: Tier
    years: int | None
    skills: tuple[str, ...]
    jobs: tuple[Job, ...]
    projects: tuple[str, ...]
    education: str | None
    certification: str | None

    @property
    def name(self) -> str:
        return f"{self.first} {self.last}"


@dataclass(frozen=True, slots=True)
class Upload:
    """One resume upload: ``wave`` 1 first; wave 2 only after wave 1 is processed."""

    candidate: str
    agency: str
    campaign: str
    wave: int
    near_duplicate: bool = False


@dataclass(frozen=True, slots=True)
class DemoPlan:
    agencies: tuple[AgencySpec, ...]
    candidates: tuple[Candidate, ...]
    uploads: tuple[Upload, ...]

    def candidate(self, key: str) -> Candidate:
        return next(c for c in self.candidates if c.key == key)

    def agency(self, slug: str) -> AgencySpec:
        return next(a for a in self.agencies if a.slug == slug)


# ── The agencies, clients and campaigns ──────────────────────
def _jd(company: str, opening: str, duties: Sequence[str], needs: Sequence[str], offer: str) -> str:
    return "\n".join(
        [
            opening,
            "",
            f"About {company}: {offer}",
            "",
            "What you will do:",
            *(f"- {d}" for d in duties),
            "",
            "What we are looking for:",
            *(f"- {n}" for n in needs),
            "",
            f"{company} is a fictional company created for the HireFlow AI demo.",
        ]
    )


DEFAULT_AGENCY: Final = AgencySpec(
    slug="default",
    clients=("Harbourline Logistics", "Quillfield Health"),
    limited_client="Quillfield Health",
    primaries=(7, 6, 6, 5),
    second_applications=(
        ("backend", "devops", 2),
        ("frontend", "backend", 1),
        ("ml", "backend", 1),
    ),
    campaigns=(
        CampaignSpec(
            key="backend",
            title="Senior Backend Engineer",
            role="Senior Backend Engineer",
            client="Harbourline Logistics",
            required_skills=("Python", "FastAPI", "PostgreSQL", "Docker", "AWS"),
            related_skills=("Redis", "Celery", "Kafka", "Linux", "Git", "SQL"),
            description=_jd(
                "Harbourline Logistics",
                "Senior Backend Engineer. 5+ years building production APIs in Python.",
                [
                    "Design and run the FastAPI services behind shipment tracking and routing.",
                    "Own the PostgreSQL schema, its migrations and its performance.",
                    "Ship in Docker containers to AWS, with on-call shared across the team.",
                    "Mentor two mid-level engineers and review their designs.",
                ],
                [
                    "Python and FastAPI (or a similar framework) in production.",
                    "PostgreSQL beyond the basics: indexes, query plans, locking.",
                    "Docker and AWS (ECS or EKS, RDS, S3).",
                    "Clear written communication across time zones.",
                ],
                "a freight-forwarding network moving containers between 40 ports.",
            ),
        ),
        CampaignSpec(
            key="frontend",
            title="Frontend Engineer (React)",
            role="Frontend Engineer",
            client="Harbourline Logistics",
            required_skills=("TypeScript", "React", "Next.js", "GraphQL", "CI/CD"),
            related_skills=("JavaScript", "Node.js", "Git", "REST"),
            description=_jd(
                "Harbourline Logistics",
                "Frontend Engineer (React). 3+ years with TypeScript and React.",
                [
                    "Build the customer portal in Next.js: bookings, live tracking, invoices.",
                    "Work with designers on an accessible component library.",
                    "Consume the GraphQL gateway and keep the client fast on slow networks.",
                    "Keep the CI/CD pipeline green and the bundle small.",
                ],
                [
                    "TypeScript and React, with tests you trust.",
                    "Next.js or another server-rendering framework.",
                    "GraphQL clients and caching.",
                    "Care for accessibility and performance.",
                ],
                "a freight-forwarding network moving containers between 40 ports.",
            ),
        ),
        CampaignSpec(
            key="ml",
            title="Machine Learning Engineer",
            role="Machine Learning Engineer",
            client="Quillfield Health",
            required_skills=("Python", "Machine Learning", "PyTorch", "Pandas", "SQL"),
            related_skills=("TensorFlow", "GCP", "Docker", "Git"),
            description=_jd(
                "Quillfield Health",
                "Machine Learning Engineer. 4+ years taking models to production.",
                [
                    "Train and evaluate triage models on de-identified clinical data.",
                    "Turn notebooks into reliable PyTorch training and batch scoring jobs.",
                    "Build feature pipelines with Pandas and SQL, with data checks.",
                    "Explain model behaviour to clinicians and the compliance team.",
                ],
                [
                    "Python, PyTorch and the classical machine learning toolbox.",
                    "Pandas and SQL for messy, real-world data.",
                    "Experience with model monitoring and drift.",
                    "Interest in healthcare and patient safety.",
                ],
                "a network of community clinics with a remote-first data team.",
            ),
            close=True,
        ),
        CampaignSpec(
            key="devops",
            title="DevOps Engineer",
            role="DevOps Engineer",
            client="Quillfield Health",
            required_skills=("Kubernetes", "Terraform", "Docker", "Linux", "AWS"),
            related_skills=("CI/CD", "Python", "Git", "PostgreSQL"),
            description=_jd(
                "Quillfield Health",
                "DevOps Engineer. 3+ years running Kubernetes in production.",
                [
                    "Run our Kubernetes clusters on AWS, defined in Terraform.",
                    "Harden Linux hosts and container images for healthcare audits.",
                    "Build self-service pipelines so teams deploy many times a day.",
                    "Lead incident reviews and improve our runbooks.",
                ],
                [
                    "Kubernetes, Docker and Terraform in production.",
                    "Linux administration and networking basics.",
                    "AWS (IAM, VPC, EKS) and cost awareness.",
                    "A calm head during incidents.",
                ],
                "a network of community clinics with a remote-first data team.",
            ),
        ),
    ),
)

NORTHBANK_AGENCY: Final = AgencySpec(
    slug="northbank",
    clients=("Corvane Payments", "Tidewell Energy"),
    limited_client="Corvane Payments",
    primaries=(6, 6, 4),
    second_applications=(("platform", "java", 2), ("java", "mobile", 1)),
    campaigns=(
        CampaignSpec(
            key="platform",
            title="Platform Engineer (Go)",
            role="Platform Engineer",
            client="Corvane Payments",
            required_skills=("Go", "Kubernetes", "PostgreSQL", "Redis", "Docker"),
            related_skills=("Kafka", "Terraform", "Linux", "GCP"),
            description=_jd(
                "Corvane Payments",
                "Platform Engineer (Go). 4+ years building backend systems in Go.",
                [
                    "Build the payment-routing services in Go, with strict latency budgets.",
                    "Run them on Kubernetes with PostgreSQL and Redis behind them.",
                    "Own reliability: SLOs, alerting and capacity planning.",
                    "Pair with product teams on new payment methods.",
                ],
                [
                    "Go in production, with a feel for concurrency.",
                    "Kubernetes and Docker.",
                    "PostgreSQL and Redis at scale.",
                    "Experience in payments or another regulated domain is a plus.",
                ],
                "a card-payments processor for independent shops.",
            ),
        ),
        CampaignSpec(
            key="java",
            title="Java Backend Developer",
            role="Java Backend Developer",
            client="Corvane Payments",
            required_skills=("Java", "Spring", "Kafka", "MySQL", "REST"),
            related_skills=("Docker", "Kubernetes", "Git", "Redis"),
            description=_jd(
                "Corvane Payments",
                "Java Backend Developer. 3+ years with Java and Spring.",
                [
                    "Build settlement and reconciliation services in Java and Spring.",
                    "Stream ledger events through Kafka.",
                    "Design REST APIs for merchants and partners.",
                    "Keep MySQL schemas clean as volumes grow.",
                ],
                [
                    "Java and Spring Boot.",
                    "Kafka or another event streaming platform.",
                    "MySQL and transactional thinking.",
                    "Well-designed, documented REST APIs.",
                ],
                "a card-payments processor for independent shops.",
            ),
        ),
        CampaignSpec(
            key="mobile",
            title="Mobile Engineer (Android and iOS)",
            role="Mobile Engineer",
            client="Tidewell Energy",
            required_skills=("Kotlin", "Swift", "REST", "Git", "CI/CD"),
            related_skills=("Java", "GraphQL", "TypeScript"),
            description=_jd(
                "Tidewell Energy",
                "Mobile Engineer (Android and iOS). 3+ years shipping native apps.",
                [
                    "Build the customer app: meter readings, usage charts, outage alerts.",
                    "Write Kotlin on Android and Swift on iOS, sharing designs and APIs.",
                    "Work with the REST API team on offline-friendly endpoints.",
                    "Automate releases with CI/CD to both stores.",
                ],
                [
                    "Kotlin and Swift in published apps.",
                    "REST APIs and offline sync.",
                    "Git workflows and CI/CD for mobile.",
                    "An eye for accessible, simple interfaces.",
                ],
                "a community energy cooperative with 200,000 households.",
            ),
        ),
    ),
)

AGENCIES: Final = (DEFAULT_AGENCY, NORTHBANK_AGENCY)
DEMO_CLIENTS: Final = {a.slug: a.clients for a in AGENCIES}


# ── People and their resumes ─────────────────────────────────
FIRST_NAMES: Final = (
    "Amara", "Bastian", "Chiara", "Dmitri", "Elif", "Farid", "Greta", "Hiroshi", "Ingrid",
    "Jonas", "Kavya", "Leandro", "Maren", "Nikhil", "Odette", "Pavel", "Quentin", "Rosalind",
    "Soren", "Tamsin", "Ulla", "Valentin", "Wren", "Ximena", "Yusuf", "Zofia", "Anouk",
    "Bram", "Celeste", "Darius", "Esme", "Florian", "Gwen", "Hamid", "Isolde", "Joaquin",
    "Katja", "Lorcan", "Mireille", "Noor",
)  # fmt: skip
LAST_NAMES: Final = (
    "Ashdown", "Bellweather", "Carrow", "Delacroix-Finch", "Everly", "Fairbourne", "Gallowan",
    "Holloway", "Ivers", "Jessop", "Kettering", "Lindqvist", "Marchetti", "Northcott",
    "Oyelaran", "Pembury", "Quayle", "Ravensworth", "Saltmarsh", "Thistlewood", "Underhill",
    "Vasquez-Moor", "Whitlock", "Yardley", "Zeller", "Ambrose", "Brightwater", "Coldwell",
    "Dunmore", "Elsworth", "Foxley", "Greystoke", "Hartigan", "Inglewood", "Juniper",
    "Kingswell", "Larkin", "Merriweather", "Nettlefield", "Oakhurst",
)  # fmt: skip
CITIES: Final = (
    "Lisbon", "Rotterdam", "Manchester", "Pune", "Toronto", "Melbourne", "Dublin", "Nairobi",
    "Krakow", "Singapore", "Austin", "Lyon", "Bengaluru", "Cape Town", "Tallinn", "Auckland",
)  # fmt: skip
COMPANIES: Final = (
    "Brightmoor Freight", "Cobaltine Labs", "Fernhollow Digital", "Quarrystone Bank",
    "Velmora Media", "Ostrander Robotics", "Pinewick Software", "Saltglass Studios",
    "Marrowfield Insurance", "Tallowbrook Retail", "Emberline Telecom", "Glenhaven Games",
    "Rookwood Analytics", "Silverfen Travel", "Ironbark Systems", "Wexford Lane Foods",
)  # fmt: skip
UNIVERSITIES: Final = (
    "Westmere Institute of Technology", "University of Calder Bay", "Ashgrove University",
    "Kestrel Polytechnic", "Harrowgate College of Engineering", "University of Lowmarsh",
)  # fmt: skip
DEGREES: Final = (
    "B.Tech in Computer Science", "BSc in Mathematics and Computing", "MSc in Data Science",
    "Bachelor of Engineering in Electronics", "M.Tech in Software Systems",
    "MSc in Distributed Systems",
)  # fmt: skip
NO_DEGREE: Final = (
    "Diploma in Business Administration, Kestrel Polytechnic",
    "Online coursework in programming fundamentals",
    "Foundation course in Graphic Design, University of Lowmarsh",
)

# Sentences about work, with ``{a}`` / ``{b}`` for one or two of the candidate's skills. None of
# them names a vocabulary skill by itself (``tests/devtools/test_demo_data.py`` checks).
BULLETS_TWO: Final = (
    "Built and ran {a} and {b} services handling 40,000 requests a minute.",
    "Moved the team's releases onto {a} and {b}, cutting lead time from days to hours.",
    "Led the migration of a legacy billing system to {a} with {b}.",
    "Designed the data model and the {a} layer; paired with analysts on {b} reporting.",
)
BULLETS_ONE: Final = (
    "Wrote and maintained the {a} parts of the customer dashboard.",
    "Improved test coverage of the {a} code from 40% to 85%.",
    "Introduced code reviews and a style guide for the {a} codebase.",
    "Profiled and fixed slow {a} jobs, halving the nightly batch time.",
)
BULLETS_PLAIN: Final = (
    "Handled customer tickets and wrote internal how-to guides.",
    "Coordinated weekly releases with the support and sales teams.",
    "Kept spreadsheets of stock levels and supplier orders up to date.",
    "Trained new joiners on the internal tools.",
)
PROJECT_IDEAS: Final = (
    "Route planner",
    "Clinic queue tracker",
    "Open-source invoice parser",
    "Energy usage forecaster",
    "Team wiki search",
    "Warehouse slotting simulator",
)
CERTIFICATIONS: Final = (
    "Certified Kubernetes Administrator (fictional exam board)",
    "AWS Certified Solutions Architect - Associate",
    "Professional Scrum Master I",
)
NOTES: Final[dict[str, str]] = {
    "hired": "Accepted the offer; starts next month. Onboarding pack sent to the client.",
    "offer": "Offer drafted at the top of the band; waiting on the client's sign-off.",
    "technical": "Strong design round. Second technical interview booked with the client's lead.",
    "phone_call": "Good first call: clear on notice period and salary. Moving to technical.",
    "screened": "Profile matches the brief; phone screen to schedule this week.",
    "rejected_manual": "Not enough hands-on experience with the core stack for this role.",
}
AGAINST_THE_AI_NOTE: Final = (
    "The client worked with them on an earlier contract and asked to meet them, whatever the "
    "score. Phone call booked."
)
"""A weak match moved on anyway: in each open campaign, the decision log's disagreement (E7-07)
has one decision against the AI to show."""


def tier_slots(n: int) -> list[Tier]:
    """The tiers of a campaign's ``n`` primary applications, best first: about a quarter strong,
    a third moderate, at least one poor, the rest weak."""
    strong = max(1, round(n * 0.25))
    poor = max(1, round(n * 0.15))
    moderate = max(1, round(n * 0.35))
    weak = max(0, n - strong - poor - moderate)
    counts: dict[Tier, int] = {"strong": strong, "moderate": moderate, "weak": weak, "poor": poor}
    return [tier for tier in TIERS for _ in range(counts[tier])]


class _Builder:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        # Every candidate gets a first and a last name of their own, so no two look alike.
        firsts, lasts = list(FIRST_NAMES), list(LAST_NAMES)
        self.rng.shuffle(firsts)
        self.rng.shuffle(lasts)
        self.names = iter(zip(firsts, lasts, strict=True))
        self.ordinal = 0

    def _name(self) -> tuple[str, str]:
        return next(self.names)

    def candidate(self, agency: AgencySpec, campaign: CampaignSpec, tier: Tier) -> Candidate:
        rng = self.rng
        first, last = self._name()
        ordinal = self.ordinal
        self.ordinal += 1
        required = list(campaign.required_skills)
        related = [s for s in campaign.related_skills if s not in required]
        others = [s for s in _ALL_SKILLS if s not in required and s not in related]
        if tier == "strong":
            skills = required + rng.sample(related, 2)
            years: int | None = rng.randint(5, 11)
            n_projects, degree = rng.choice((2, 3)), True
        elif tier == "moderate":
            skills = rng.sample(required, 3) + rng.sample(related, 2)
            years = rng.randint(3, 5)
            n_projects, degree = rng.choice((1, 2)), True
        elif tier == "weak":
            skills = rng.sample(required, rng.choice((1, 2))) + rng.sample(others, 2)
            years = rng.randint(1, 3)
            n_projects, degree = rng.choice((0, 1)), rng.random() < 0.5
        else:
            skills = rng.sample(required, rng.choice((0, 1))) + rng.sample(others, 2)
            years = rng.choice((None, 1))
            n_projects, degree = 0, False
        skills = sorted(set(skills), key=_ALL_SKILLS.index)
        local = f"{first}.{last}".lower().replace("-", "")
        email = f"{local}@{EMAIL_DOMAINS[ordinal % len(EMAIL_DOMAINS)]}"
        phone = f"+1 (202) 555-01{ordinal:02d}"
        level = {"strong": "Senior ", "moderate": "", "weak": "Junior ", "poor": ""}[tier]
        headline = (
            f"{level}{_resume_role(campaign)}" if tier != "poor" else "Operations Coordinator"
        )
        jobs = self._jobs(tier, campaign, skills, years)
        projects = tuple(
            f"Project: {idea} - built with {' and '.join(rng.sample(skills, min(2, len(skills))))}"
            for idea in rng.sample(PROJECT_IDEAS, n_projects)
        )
        education = (
            f"{rng.choice(DEGREES)}, {rng.choice(UNIVERSITIES)}, {rng.randint(2008, 2021)}"
            if degree
            else rng.choice(NO_DEGREE)
        )
        certification = (
            rng.choice(CERTIFICATIONS) if tier == "strong" and rng.random() < 0.4 else None
        )
        if certification and "Kubernetes" in certification and "Kubernetes" not in skills:
            certification = "Professional Scrum Master I"
        if certification and "AWS" in certification and "AWS" not in skills:
            certification = "Professional Scrum Master I"
        return Candidate(
            key=f"{agency.slug}-{ordinal:02d}",
            agency=agency.slug,
            first=first,
            last=last,
            email=email,
            phone=phone,
            city=rng.choice(CITIES),
            headline=headline,
            tier=tier,
            years=years,
            skills=tuple(skills),
            jobs=jobs,
            projects=projects,
            education=education,
            certification=certification,
        )

    def _jobs(
        self, tier: Tier, campaign: CampaignSpec, skills: Sequence[str], years: int | None
    ) -> tuple[Job, ...]:
        rng = self.rng
        companies = rng.sample(COMPANIES, 3)
        span = years or 1
        end = 2026
        jobs: list[Job] = []
        roles = _role_titles(tier, campaign)
        for i, title in enumerate(roles):
            length = max(1, round(span / len(roles)))
            start = end - length
            period = f"{start} - present" if i == 0 else f"{start} - {end}"
            if tier == "poor":
                bullets = tuple(rng.sample(BULLETS_PLAIN, 2))
            elif len(skills) >= 2:
                a, b = rng.sample(list(skills), 2)
                bullets = (
                    rng.choice(BULLETS_TWO).format(a=a, b=b),
                    rng.choice(BULLETS_ONE).format(a=rng.choice(list(skills))),
                )
            else:
                bullets = (rng.choice(BULLETS_ONE).format(a=skills[0]),) if skills else ()
            jobs.append(Job(title, companies[i], period, bullets))
            end = start
        return tuple(jobs)

    def build(self) -> DemoPlan:
        candidates: list[Candidate] = []
        uploads: list[Upload] = []
        for agency in AGENCIES:
            by_campaign: dict[str, list[Candidate]] = {}
            for campaign, n in zip(agency.campaigns, agency.primaries, strict=True):
                tiers = tier_slots(n)
                self.rng.shuffle(tiers)
                people = [self.candidate(agency, campaign, tier) for tier in tiers]
                by_campaign[campaign.key] = people
                candidates += people
                uploads += [Upload(p.key, agency.slug, campaign.key, wave=1) for p in people]
            for source, target, count in agency.second_applications:
                # The best non-strong-yet-qualified candidates try a neighbouring role too.
                pool = [p for p in by_campaign[source] if p.tier in ("strong", "moderate")]
                for person in pool[:count]:
                    uploads.append(Upload(person.key, agency.slug, target, wave=1))
            if agency is AGENCIES[0]:
                # The near-duplicate: a moderate candidate of the first campaign sends a revision.
                first = agency.campaigns[0].key
                person = next(p for p in by_campaign[first] if p.tier == "moderate")
                uploads.append(Upload(person.key, agency.slug, first, wave=2, near_duplicate=True))
        return DemoPlan(AGENCIES, tuple(candidates), tuple(uploads))


def _resume_role(campaign: CampaignSpec) -> str:
    """The role as a candidate's job title: without "Senior" and without a skill's name (a
    title saying "Java" would give the fake provider a skill the candidate may not have)."""
    role = campaign.role.removeprefix("Senior ")
    return {
        "Machine Learning Engineer": "ML Engineer",
        "Java Backend Developer": "Backend Developer",
    }.get(role, role)


def _role_titles(tier: Tier, campaign: CampaignSpec) -> list[str]:
    role = _resume_role(campaign)
    if tier == "strong":
        return [f"Senior {role}", role, f"Junior {role}"]
    if tier == "moderate":
        return [role, f"Junior {role}"]
    if tier == "weak":
        return [f"Junior {role}"]
    return ["Operations Coordinator", "Customer Support Associate"]


_ALL_SKILLS: Final = tuple(SKILL_VOCABULARY)


def build_plan(seed: int = SEED) -> DemoPlan:
    """The whole demo, the same for the same ``seed``."""
    return _Builder(seed).build()


# ── Resume text and PDF ──────────────────────────────────────
def _variant_email(email: str) -> str:
    """The same address in other letter case (``Amara.Ashdown@Mailbox.example``)."""
    local, domain = email.split("@")
    return f"{'.'.join(p.capitalize() for p in local.split('.'))}@{domain.capitalize()}"


def _variant_phone(phone: str) -> str:
    """The same number in another format (``+12025550107``)."""
    return "+" + "".join(ch for ch in phone if ch.isdigit())


def resume_blocks(person: Candidate, *, near_duplicate: bool = False) -> list[Block]:
    """The resume's layout. The near-duplicate (a later revision) writes the email and phone
    differently and adds a line, so it is a different file with the same identity."""
    email = _variant_email(person.email) if near_duplicate else person.email
    phone = _variant_phone(person.phone) if near_duplicate else person.phone
    if person.years:
        experience = f"{person.years} year{'s' if person.years > 1 else ''} of experience"
    else:
        experience = "Early in my career"
    focus = ", ".join(person.skills[:3]) if person.tier != "poor" else "operations and support"
    blocks: list[Block] = [
        Text(person.name, 20, "bold", ACCENT),
        Text(person.headline, 11, color=GREY, space_before=2),
        Text(f"{email}  |  {phone}  |  {person.city}", 9.5, space_before=2),
        Rule(space_before=6),
        Text("SUMMARY", 10.5, "bold", ACCENT, space_before=8),
        Text(f"{experience}, most recently focused on {focus}.", space_before=2),
    ]
    if person.skills:
        blocks += [
            Text("SKILLS", 10.5, "bold", ACCENT, space_before=8),
            Text(", ".join(person.skills), space_before=2),
        ]
    blocks.append(Text("EXPERIENCE", 10.5, "bold", ACCENT, space_before=8))
    for job in person.jobs:
        blocks.append(
            Text(f"{job.title}, {job.company}  ({job.period})", 10, "bold", space_before=4)
        )
        blocks += [Text(f"- {bullet}", indent=8) for bullet in job.bullets]
    if person.projects:
        # Not "PROJECTS": the fake provider counts every line starting with "project".
        blocks.append(Text("SIDE PROJECTS", 10.5, "bold", ACCENT, space_before=8))
        blocks += [Text(project, space_before=2) for project in person.projects]
    blocks.append(Text("EDUCATION", 10.5, "bold", ACCENT, space_before=8))
    blocks.append(Text(person.education or "", space_before=2))
    if person.certification:
        blocks.append(Text("CERTIFICATIONS", 10.5, "bold", ACCENT, space_before=8))
        blocks.append(Text(person.certification, space_before=2))
    if near_duplicate:
        blocks.append(Text("UPDATE", 10.5, "bold", ACCENT, space_before=8))
        blocks.append(Text("Revised resume: available from next month.", space_before=2))
    return blocks


def resume_text(person: Candidate, *, near_duplicate: bool = False) -> str:
    """The resume's text, one line per block (what extraction is expected to return)."""
    lines = [
        b.text for b in resume_blocks(person, near_duplicate=near_duplicate) if isinstance(b, Text)
    ]
    return "\n".join([*lines, FOOTER])


def resume_pdf(person: Candidate, *, near_duplicate: bool = False) -> bytes:
    return demo_pdf.render(
        resume_blocks(person, near_duplicate=near_duplicate),
        title=f"Resume - {person.name}",
        footer=FOOTER,
    )


def resume_filename(person: Candidate, *, near_duplicate: bool = False) -> str:
    suffix = "_revised" if near_duplicate else ""
    return f"{person.first}_{person.last}_Resume{suffix}.pdf"


# ── Stages and notes ─────────────────────────────────────────
def stage_plan(
    categories: Sequence[str | None], *, closed: bool
) -> list[tuple[Stage | None, str | None]]:
    """What a recruiter has done with a campaign's applications, given their categories best
    score first: the strong and moderate ones go to the later stages in rank order (offer, or a
    hire in a closed campaign, then technical, phone call, screened, screened), the low matches
    are rejected, the first weak match of an open campaign gets a phone call anyway (the client
    asked: a decision against the AI, for the decision log), and the rest (weak, or moderate
    beyond those five) are not reviewed yet,
    so Home and Insights show a pipeline rather than a finished table. A second-ranked strong
    match has just arrived and waits for a first look (Home's "Ready for review")."""
    ladder: list[Stage] = [
        "hired" if closed else "offer",
        "technical",
        "phone_call",
        "screened",
        "screened",
    ]
    plan: list[tuple[Stage | None, str | None]] = []
    against_the_ai = not closed
    for rank, category in enumerate(categories):
        stage: Stage | None = None
        note: str | None = None
        if rank == 1 and category == "strong_match":
            stage = None
        elif category in ("strong_match", "moderate_match") and ladder:
            stage = ladder.pop(0)
        elif category == "low_match":
            stage = "rejected_manual"
        elif category == "weak_match" and against_the_ai:
            stage, note, against_the_ai = "phone_call", AGAINST_THE_AI_NOTE, False
        plan.append((stage, note or (NOTES[stage] if stage else None)))
    return plan


def stage_request(stage: Stage, note: str | None) -> dict[str, Any]:
    """The ``PATCH /applications/{id}`` body that moves an application to ``stage`` with
    ``note``: "not a fit" needs a reason (E7-06), the one its note gives."""
    body: dict[str, Any] = {"pipeline_stage": stage, "notes": note}
    if stage == "rejected_manual":
        body["rejection"] = {"reason": "not_enough_experience", "must_haves": []}
    return body
