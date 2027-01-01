"""hiring resources of the ``/api/v2`` API (EPIC-01 spec §6, EPIC-02 §8): clients, campaigns
and applications.

Public, like ``schemas.py``: ``app.api`` and the other modules may import these (import-linter
allows ``app.modules.<name>.schemas_v2``). They are kept apart from the v1 schemas so that the
class names, which are the component names of the v2 OpenAPI document and the type names of the
generated TypeScript client, can be the plain resource names (``Campaign``, ``CampaignCreate``)
without clashing with the frozen v1 ones.

Enums are declared as such, so the OpenAPI document lists their values and the client gets
literal unions.
"""

import enum
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, RootModel, StringConstraints, model_validator

from app.platform.pagination import Page


# ── Vocabularies ──────────────────────────────────────────────
class CampaignStatus(str, enum.Enum):
    active = "active"
    closed = "closed"
    archived = "archived"


class ClientStatus(str, enum.Enum):
    """``archived`` clients are kept (campaigns refer to them) but hidden from pickers."""

    active = "active"
    archived = "archived"


class ApplicationCategory(str, enum.Enum):
    """The AI's category (or the recruiter's override of it). ``low_match``: a score below 25;
    the AI ranks, it never rejects (E7-03, spec EPIC-07 §6.4)."""

    strong_match = "strong_match"
    moderate_match = "moderate_match"
    weak_match = "weak_match"
    low_match = "low_match"


class PipelineStage(str, enum.Enum):
    """Where the recruiter has moved the application (``null``: not reviewed yet). ``sourced``:
    added from the agency's talent pool by an approved agent suggestion, not contacted yet."""

    sourced = "sourced"
    screened = "screened"
    phone_call = "phone_call"
    technical = "technical"
    offer = "offer"
    hired = "hired"
    rejected_manual = "rejected_manual"


class ApplicationSort(str, enum.Enum):
    """List order. ``-`` is descending; scores sort unscored last either way; ties by id."""

    score = "score"
    score_desc = "-score"
    updated_at = "updated_at"
    updated_at_desc = "-updated_at"
    name = "name"


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
ClientName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[str, StringConstraints(max_length=5000)]
Skill = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Skills = Annotated[list[Skill], Field(max_length=50)]
Notes = Annotated[str, StringConstraints(max_length=10_000)]


def omittable() -> Any:
    """The default of a PATCH field that may be left out but not sent as ``null``: the field
    keeps its non-nullable type (so ``null`` is a 422 and the schema says so), and the ``None``
    default only marks it as not sent. It is never validated, and the services read the
    payload with ``exclude_unset=True``."""
    return Field(default=None)


# ── Clients ───────────────────────────────────────────────────
class Client(BaseModel):
    """One of the agency's customers; every campaign is run for one client (EPIC-02 §3.1)."""

    id: uuid.UUID
    name: str = Field(description="Unique in the agency (ignoring case).")
    status: ClientStatus
    created_at: datetime
    updated_at: datetime


class ClientPage(Page[Client]):
    pass


class ClientRef(BaseModel):
    """One of the agency's clients, by name (a campaign's client, a member's clients)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class ClientCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ClientName


class ClientUpdate(BaseModel):
    """Only the fields sent are changed: rename, archive (``status: archived``) or restore
    (``active``). Neither may be ``null``."""

    model_config = ConfigDict(extra="forbid")

    name: ClientName = omittable()
    status: ClientStatus = omittable()


# ── Campaigns ─────────────────────────────────────────────────
class CampaignCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    role: Title
    description: Description | None = None
    required_skills: Skills = []
    status: CampaignStatus = CampaignStatus.active
    blind_review: bool | None = Field(
        default=None,
        description="Show candidates without their identity until a person reveals one (E7-08). "
        "Omitted or null: the agency's default for new campaigns.",
    )
    client_id: uuid.UUID | None = Field(
        default=None,
        description="The client the campaign is run for: an active client you have access to "
        "(422 otherwise). Omitted or null: your default client, the agency's oldest active "
        "client you have access to.",
    )


class CampaignUpdate(BaseModel):
    """Only the fields sent are changed. ``description`` may be ``null`` (cleared); the others
    may be omitted but not ``null``. ``client_id`` moves the campaign to another active client
    you have access to (422 otherwise)."""

    model_config = ConfigDict(extra="forbid")

    title: Title = omittable()
    role: Title = omittable()
    description: Description | None = None
    required_skills: Skills = omittable()
    status: CampaignStatus = omittable()
    client_id: uuid.UUID = omittable()
    blind_review: bool = omittable()


class StageCounts(BaseModel):
    unreviewed: int = Field(default=0, description="Applications with no stage yet.")
    sourced: int = Field(default=0, description="Added from the talent pool by an agent run.")
    screened: int = 0
    phone_call: int = 0
    technical: int = 0
    offer: int = 0
    hired: int = 0
    rejected_manual: int = 0


class CampaignCounts(BaseModel):
    resumes: int = Field(description="Resumes uploaded, in any status.")
    in_progress: int = Field(description="Resumes still being processed.")
    failed: int = Field(description="Resumes that failed or hit the AI quota.")
    new_resumes_24h: int = Field(description="Resumes uploaded in the last 24 hours.")
    applications: int = Field(description="Scored applications.")
    strong_matches: int = Field(description="Applications in the strong_match category.")
    by_stage: StageCounts = Field(description="Applications by pipeline stage (H1).")


class Campaign(BaseModel):
    id: uuid.UUID
    title: str
    role: str
    description: str | None
    required_skills: list[str]
    status: CampaignStatus
    client: ClientRef = Field(description="The client the campaign is run for.")
    blind_review: bool = Field(
        description='Candidates are shown without their identity ("Candidate 4F2A", no '
        "email, phone or links) until a person reveals one, for that person (E7-08)."
    )
    created_at: datetime
    updated_at: datetime
    last_activity_at: datetime = Field(
        description="Latest change to the campaign, one of its applications or its resumes."
    )
    counts: CampaignCounts


class CampaignPage(Page[Campaign]):
    pass


class CampaignRef(BaseModel):
    id: uuid.UUID
    title: str
    status: CampaignStatus


# ── What a campaign's candidates are judged on (E7-02) ────────
class BriefStatus(str, enum.Enum):
    """``none``: never read (a campaign made before E7-02); ``reading``: a version is being
    read; ``ready``; ``failed``: reading failed after its retries (spec EPIC-07 §5.2)."""

    none = "none"
    reading = "reading"
    ready = "ready"
    failed = "failed"


class JudgedRequirement(BaseModel):
    id: str = Field(description="m1… for must-haves, n1… for nice-to-haves.")
    text: str
    kind: Literal["skill", "experience", "domain", "credential"]
    judged: bool = Field(
        description="False for a requirement no resume is judged on (work authorisation): "
        "the recruiter checks it."
    )


class SetAsideRequirement(BaseModel):
    text: str
    attribute: str = Field(description="The protected attribute it selects on, e.g. 'age'.")


class JudgedRequirements(BaseModel):
    """The campaign's brief: what its candidates are judged on (spec EPIC-07 §4.1)."""

    status: BriefStatus
    version: int | None = Field(description="The newest version; null when none was read.")
    updated_at: datetime | None
    current: bool = Field(
        description="Whether the newest version was read from the campaign's current role, "
        "description and required skills."
    )
    fallback: bool = Field(
        description="Built from the required skills because reading the description failed."
    )
    must_haves: list[JudgedRequirement] = []
    nice_to_haves: list[JudgedRequirement] = []
    min_years: int | None = None
    set_aside: list[SetAsideRequirement] = Field(
        default=[], description="Requirements not used: they select on a protected attribute."
    )


# ── Campaign stats (Insights) ─────────────────────────────────
class ResumeCounts(BaseModel):
    total: int = 0
    pending: int = 0
    extracting: int = 0
    processing: int = 0
    done: int = 0
    failed: int = 0
    quota_exceeded: int = 0


class CategoryCounts(BaseModel):
    strong_match: int = 0
    moderate_match: int = 0
    weak_match: int = 0
    low_match: int = 0


class ApplicationCounts(BaseModel):
    total: int = 0
    by_category: CategoryCounts = CategoryCounts()
    by_stage: StageCounts = StageCounts()


class ScoreBucket(BaseModel):
    min: int = Field(description="Lower bound, inclusive.")
    max: int = Field(description="Upper bound, exclusive (inclusive for the last bucket).")
    count: int


class SkillCount(BaseModel):
    skill: str
    count: int = Field(description="Applications whose resume lists the skill.")
    required: bool = Field(description="Whether the campaign requires it (case-insensitive).")


class CampaignStats(BaseModel):
    resumes: ResumeCounts
    applications: ApplicationCounts
    avg_score: float | None = Field(
        description="Mean score of the scored applications, to 2 decimals; null if none."
    )
    score_histogram: list[ScoreBucket] = Field(description="Ten buckets of width 10, 0 to 100.")
    top_skills: list[SkillCount] = Field(description="The 10 most frequent skills.")


class CampaignStatusCounts(BaseModel):
    total: int = 0
    active: int = 0
    closed: int = 0
    archived: int = 0


class WorkspaceStats(BaseModel):
    campaigns: CampaignStatusCounts
    resumes: ResumeCounts
    applications: ApplicationCounts


# ── Job description parsing ───────────────────────────────────
class JobDescription(BaseModel):
    job_description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50_000)
    ]


class ParsedJobDescription(BaseModel):
    role_title: str
    seniority: str = Field(description="junior | mid | senior | staff, as the AI judged it.")
    skills: list[str]


# ── Applications ──────────────────────────────────────────────
class PersonRef(BaseModel):
    """Who applied. ``name`` and ``email`` are those of the resume this application was scored
    on (its current resume), as in the candidate list; the Person's profile may be newer.

    In a blind campaign (E7-08), until the user looking reveals the application: ``name`` is its
    label ("Candidate 4F2A"), ``email`` null and ``identity_hidden`` true."""

    id: uuid.UUID
    name: str | None
    email: str | None
    identity_hidden: bool = Field(
        default=False,
        description="Blind review hides who this is from you: name is a label, email null, and "
        "the resume's PDF and the Person's page are not for this review (E7-08).",
    )
    current_role: str | None = Field(
        description="The first entry of that resume's work experience (resumes list the most "
        'recent first): "role at company", or the role alone when no company is given (H1).'
    )


class Application(BaseModel):
    id: uuid.UUID
    campaign_id: uuid.UUID
    resume_id: uuid.UUID = Field(description="The current resume, the one scored.")
    person: PersonRef
    score: float | None
    score_breakdown: dict[str, Any] | None = Field(
        description="The score's parts. A score from verified verdicts (E7-03): must, nice, "
        "years, each 0-1 or null when it doesn't apply. An older score: skills_match, "
        "experience_match, project_relevance, education_bonus, communication_quality."
    )
    category: ApplicationCategory | None = Field(
        description="What people work with: a person's category where there is one, else "
        "the AI's (spec EPIC-07 §9.2)."
    )
    ai_category: ApplicationCategory | None = Field(description="The AI's category.")
    reviewer_category: ApplicationCategory | None = Field(
        description="A person's category, set over the AI's; null when nobody has."
    )
    summary: str | None
    strengths: list[str]
    weaknesses: list[str]
    missing_skills: list[str]
    recommendation: str | None
    skills: list[str] = Field(description="Skills extracted from the current resume.")
    years_of_experience: float | None
    pipeline_stage: PipelineStage | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ApplicationPage(Page[Application]):
    pass


class AssessedVerdict(str, enum.Enum):
    """A judged requirement's verdict after the quote check. ``unverified``: the model said met
    or partial, but none of its quotes is in the resume, so it counts for nothing."""

    met = "met"
    partial = "partial"
    missing = "missing"
    unverified = "unverified"


class AssessmentEvidence(BaseModel):
    quote: str = Field(description="Cut from the resume's text, word for word.")
    label: str = Field(description='Where it is, e.g. "Experience · Ledgerly, 2020 - 2023".')
    section: str = Field(description="experience, project, education or skills.")


class AssessedRequirement(BaseModel):
    id: str = Field(description="The requirement's id in the brief: m1… or n1….")
    text: str
    kind: str = Field(description="skill, experience, domain, credential, education or other.")
    must_have: bool
    verdict: AssessedVerdict
    evidence: list[AssessmentEvidence] = []


class Assessment(BaseModel):
    """A score computed from verified verdicts (E7-03, spec EPIC-07 §6)."""

    id: uuid.UUID
    score: float
    category: ApplicationCategory
    must_score: float | None = Field(description="0-1; null when the brief has no must-haves.")
    nice_score: float | None = Field(description="0-1; null when it has no nice-to-haves.")
    years_score: float | None = Field(description="0-1; null when it asks for no years.")
    years_of_experience: float | None = Field(description="null: not stated in the resume.")
    min_years: int | None = Field(description="The years the brief asks for.")
    requirements: list[AssessedRequirement] = Field(
        description="Every judged requirement, must-haves first, in the brief's order."
    )
    quotes: int = Field(description="Quotes the model gave.")
    quotes_dropped: int = Field(description="Quotes that failed the check.")
    brief_version: int
    stale: bool = Field(description="Scored against an earlier version of the brief.")
    model: str
    prompt_version: str
    created_at: datetime


class AssessedApplication(Application):
    """An application with its score's verdicts (E7-03). The API's ``ApplicationDetail``
    (``app.api.v2.schemas``) adds the resume's integrity check (ingestion, E7-04)."""

    assessment: Assessment | None = Field(
        description="The score's verdicts and evidence; null for a score made before E7-03 "
        "(see strengths and weaknesses) or none."
    )


class RejectionReason(str, enum.Enum):
    """Why a person marked a candidate not a fit (spec EPIC-07 §4.4). ``other`` needs a note."""

    missing_must_have = "missing_must_have"
    not_enough_experience = "not_enough_experience"
    overqualified = "overqualified"
    location_or_availability = "location_or_availability"
    pay_expectations = "pay_expectations"
    client_declined = "client_declined"
    other = "other"


RejectionNote = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]


class Rejection(BaseModel):
    """The reason for "not a fit" (E7-06, spec EPIC-07 §4.4, §9.3), recorded on the
    ``stage_changed`` event."""

    model_config = ConfigDict(extra="forbid")

    reason: RejectionReason
    must_haves: list[Annotated[str, StringConstraints(max_length=20)]] = Field(
        default=[],
        max_length=20,
        description="For missing_must_have, optionally: which ones, by their id in the "
        "campaign's current brief (m1…).",
    )
    note: RejectionNote | None = Field(default=None, description='Required for "other".')

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.reason is RejectionReason.other and self.note is None:
            raise ValueError('A note is required when the reason is "other".')
        if self.must_haves and self.reason is not RejectionReason.missing_must_have:
            raise ValueError("must_haves only goes with the reason missing_must_have.")
        return self


class ApplicationUpdate(BaseModel):
    """Only the fields sent are changed. ``pipeline_stage`` and ``notes`` may be ``null``
    (cleared). ``category`` is a person's category (``reviewer_category``), kept next to the
    AI's; ``null`` clears it, back to the AI's. A move to ``rejected_manual`` needs a
    ``rejection``; any other request may not send one."""

    model_config = ConfigDict(extra="forbid")

    pipeline_stage: PipelineStage | None = None
    notes: Notes | None = None
    category: ApplicationCategory | None = None
    rejection: Rejection = omittable()

    @model_validator(mode="after")
    def _rejection_with_reject(self) -> Self:
        rejecting = (
            "pipeline_stage" in self.model_fields_set
            and self.pipeline_stage is PipelineStage.rejected_manual
        )
        sent = "rejection" in self.model_fields_set
        if rejecting and not sent:
            raise ValueError("Marking a candidate not a fit needs a rejection with a reason.")
        if sent and not rejecting:
            raise ValueError("A rejection only goes with the stage rejected_manual.")
        return self


BulkIds = Annotated[list[uuid.UUID], Field(min_length=1, max_length=500)]


class BulkStage(BaseModel):
    """Move the applications to ``stage``."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["stage"]
    ids: BulkIds
    stage: PipelineStage


class BulkReject(BaseModel):
    """Move the applications to the ``rejected_manual`` stage, for one reason (E7-06)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["reject"]
    ids: BulkIds
    rejection: Rejection


class BulkDelete(BaseModel):
    """Delete the applications and their resumes."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["delete"]
    ids: BulkIds


BulkAction = BulkStage | BulkReject | BulkDelete


class BulkApplicationAction(RootModel[Annotated[BulkAction, Field(discriminator="action")]]):
    """``{action, ids, stage?}``: ``stage`` is required for (and only allowed with) the
    ``stage`` action. A model of its own so the OpenAPI document names it and keeps the
    discriminator (the client gets a tagged union)."""


class BulkApplicationResult(BaseModel):
    action: Literal["stage", "reject", "delete"]
    affected: list[uuid.UUID] = Field(description="The campaign's applications acted on.")
    not_found: list[uuid.UUID] = Field(
        description="Requested ids that are not applications of this campaign (nothing done)."
    )


class RescoreRequest(BaseModel):
    """Rescore the given applications of the campaign, or, without ``ids``, every one scored
    before E7-03 or against an earlier version of the brief."""

    model_config = ConfigDict(extra="forbid")

    ids: BulkIds | None = None


class RescoreResult(BaseModel):
    count: int = Field(description="Applications queued for a rescore: one model call each.")


class RescorePreview(BaseModel):
    """What a campaign rescore would do, for its confirmation (E7-05)."""

    count: int = Field(description="Applications it would rescore.")
    model_calls: int = Field(
        description="Model calls it would make: one each, two for a resume whose extraction "
        "has to be read again."
    )


class FlagDismissal(BaseModel):
    """Dismiss the resume's integrity flags on this application (E7-05, spec EPIC-07 §7.3)."""

    model_config = ConfigDict(extra="forbid")

    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = Field(
        default=None, description="Why, for the decision log."
    )


class PersonApplication(BaseModel):
    """One of a Person's applications, for their profile."""

    id: uuid.UUID
    campaign: CampaignRef
    resume_id: uuid.UUID
    score: float | None
    category: ApplicationCategory | None
    pipeline_stage: PipelineStage | None
    created_at: datetime
    updated_at: datetime


class RecentMatch(BaseModel):
    """A recent strong match, for the Home screen."""

    id: uuid.UUID = Field(description="The application's id.")
    campaign: CampaignRef
    person: PersonRef
    score: float | None
    category: ApplicationCategory | None
    pipeline_stage: PipelineStage | None
    created_at: datetime


# ── Home (H1, docs/specs/HOME-v2.md §3) ──────────────────────
SUMMARY_MAX = 120


class ReviewItem(RecentMatch):
    """An unreviewed strong or possible match waiting for a first look (Home's queue)."""

    client: ClientRef = Field(description="The client the campaign is run for.")
    summary: str | None = Field(
        max_length=SUMMARY_MAX,
        description=f"Why, in one line of at most {SUMMARY_MAX} characters: the AI's first "
        "strength, else the first sentence of its summary (shortened with an ellipsis if "
        "longer); null when there is neither.",
    )


class ReviewQueue(BaseModel):
    total: int = Field(description="Every application waiting, beyond the items listed.")
    items: list[ReviewItem] = Field(
        description="The first of them: strong matches before possible (moderate) ones, then "
        "by score (highest first), then newest first."
    )


class ApplicationRef(BaseModel):
    """An application in one line: who, for which campaign, and since when in its stage."""

    id: uuid.UUID = Field(description="The application's id.")
    campaign: CampaignRef
    person: PersonRef
    pipeline_stage: PipelineStage | None
    stage_changed_at: datetime | None = Field(
        description="When it entered its current stage (null: no stage)."
    )


class CampaignCount(BaseModel):
    """How many of something one campaign has."""

    campaign: CampaignRef
    count: int


class StuckStage(BaseModel):
    """Applications that have been in one stage for too long, in all and per campaign."""

    stage: PipelineStage
    count: int
    campaigns: list[CampaignCount] = Field(description="Most first, then by title.")


class OffersWaiting(BaseModel):
    count: int = Field(description="Applications in the offer stage for too long.")
    oldest: ApplicationRef | None = Field(
        description="The one waiting longest (null when count is 0)."
    )


# ── The decision log (E7-07, spec EPIC-07 §4.5) ───────────────
class DecisionLogKind(str, enum.Enum):
    """What an entry of the decision log records: a score (the AI's, on an upload or a rescore)
    or a person's action on an application (§9.1)."""

    score = "score"
    stage_changed = "stage_changed"
    category_changed = "category_changed"
    flag_dismissed = "flag_dismissed"
    identity_revealed = "identity_revealed"
    rescore_requested = "rescore_requested"


class LoggedActor(BaseModel):
    id: uuid.UUID
    name: str | None = Field(description="Their display name; null if not a member of the agency.")


class LoggedApplication(BaseModel):
    """The application an entry is about: who applied (from its current resume) and where."""

    id: uuid.UUID
    campaign: CampaignRef
    person: PersonRef


class LoggedMustHave(BaseModel):
    id: str = Field(description="The must-have's id in the brief of that time (m1…).")
    text: str


class LoggedAssessment(Assessment):
    """A score as the log keeps it: its verdicts and evidence, and what it cost."""

    input_tokens: int
    output_tokens: int


class DecisionLogEntry(BaseModel):
    """One score or one person's action (spec EPIC-07 §4.5). Fields that don't apply to the
    entry's ``kind`` are null or empty."""

    id: str = Field(description="Stable across pages: score:<uuid> or event:<number>.")
    kind: DecisionLogKind
    occurred_at: datetime
    application: LoggedApplication
    actor: LoggedActor | None = Field(
        description="Who acted, or who asked for the rescore; null for the score of an upload."
    )
    from_value: str | None = Field(
        description="stage_changed: the stage before (null: none); category_changed: the "
        "person's category before (null: the AI's)."
    )
    to_value: str | None = Field(
        description="stage_changed: the new stage; category_changed: the person's category "
        "(null: back to the AI's)."
    )
    ai_category: ApplicationCategory | None = Field(
        description="The AI's category at the time of a person's action."
    )
    decision: bool = Field(
        description="A stage change that commits to a candidate: not a fit, or forward to "
        "phone_call or later (§9.4)."
    )
    against_ai: bool = Field(
        description="A decision against the AI's category: a weak or low match moved on, or a "
        "strong match marked not a fit."
    )
    reason: RejectionReason | None = Field(description="Why a candidate was marked not a fit.")
    note: str | None = Field(description="The note of a rejection or of dismissed flags.")
    must_haves: list[LoggedMustHave] = Field(
        description="The must-haves named as missing, as the brief said them then."
    )
    brief_version: int | None = Field(
        description="The version of the requirements the must-haves are from."
    )
    flags: list[str] = Field(description="flag_dismissed: the kinds of flags dismissed.")
    agent_run_id: uuid.UUID | None = Field(
        description="stage_changed to sourced: the agent run whose suggestion was approved."
    )
    assessment: LoggedAssessment | None = Field(description="score: the score and its evidence.")


class DisagreementWindow(BaseModel):
    since: datetime
    until: datetime
    decisions: int
    disagreements: int
    share: float | None = Field(description="disagreements / decisions; null with no decision.")


class Disagreement(BaseModel):
    """How often people decided against the AI's ranking (spec EPIC-07 §9.4): the 30 days
    before now and the 30 before those. A share dropping to zero is the warning sign."""

    current: DisagreementWindow
    previous: DisagreementWindow


class DecisionLog(Page[DecisionLogEntry]):
    disagreement: Disagreement = Field(
        description="For the campaign filtered on, else every campaign; the other filters "
        "don't apply to it."
    )
