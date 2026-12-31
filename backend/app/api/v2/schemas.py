"""The ``/api/v2`` resources that combine modules (EPIC-01 spec §4–§6, EPIC-02 §8.1).

Each extends one module's resource with what another module knows: a Person (talent) with their
applications (hiring), a Resume (ingestion) with its campaign (hiring), the workspace counts
(hiring, ingestion) with the number of people (talent), the Home screen aggregate, and (E2-07)
team members and invitations (identity) with their clients' names (hiring).
"""

import uuid
from datetime import date as date_
from datetime import datetime

from pydantic import BaseModel, Field

from app.modules.hiring.schemas_v2 import (
    AssessedApplication,
    Campaign,
    CampaignCount,
    CampaignRef,
    ClientRef,
    OffersWaiting,
    PersonApplication,
    RecentMatch,
    ReviewQueue,
    StuckStage,
    WorkspaceStats,
)
from app.modules.hiring.service import OFFER_WAITING_AFTER, QUIET_AFTER, QUIET_SHOWN, STUCK_AFTER
from app.modules.identity.schemas import InvitationStatus, MemberStatus, Role
from app.modules.identity.schemas_v2 import MemberUser
from app.modules.ingestion.schemas_v2 import Integrity, Resume
from app.modules.talent.schemas_v2 import PersonDetail, PersonSummary
from app.platform.pagination import Page


class ApplicationDetail(AssessedApplication):
    """One application (hiring) with its score's verdicts and its resume's integrity check
    (ingestion, E7-04)."""

    integrity: Integrity | None = Field(
        description="Hidden text and instructions aimed at the AI found in the resume; null for "
        "a resume not checked yet (stored before the check)."
    )


class PersonListItem(PersonSummary):
    application_count: int = Field(description="Applications across all campaigns.")
    last_applied_at: datetime | None = Field(
        description="When the Person's latest resume was uploaded (null: no applications)."
    )


class PersonPage(Page[PersonListItem]):
    pass


class Person(PersonDetail):
    applications: list[PersonApplication] = Field(
        description="Every application across campaigns, newest first."
    )


class Stats(WorkspaceStats):
    people: int = Field(description="People known across all campaigns.")


class ProcessingResume(Resume):
    campaign: CampaignRef | None = Field(description="null only if the campaign was deleted.")


class HomeProcessing(BaseModel):
    total: int = Field(description="Resumes still being processed, across campaigns.")
    items: list[ProcessingResume] = Field(description="The newest of them.")
    last_processed_at: datetime | None = Field(
        description="When the newest processed (done) resume was last updated: the last one "
        "finished then (null: none yet)."
    )


# ── Home v2 (H1, docs/specs/HOME-v2.md §3) ──────────────────
class PoolSuggestions(BaseModel):
    """A talent-pool search (E8) waiting for decisions in one campaign."""

    campaign: CampaignRef
    run_id: uuid.UUID = Field(description="The run awaiting approval.")
    pending: int = Field(description="Its suggestions no one has approved or skipped yet.")


class Attention(BaseModel):
    """What needs a look, in the open campaigns. Each list is empty, and the count 0, when
    nothing does."""

    failed_resumes: list[CampaignCount] = Field(
        description="Open campaigns with resumes that failed or hit the AI quota, most first."
    )
    stuck: list[StuckStage] = Field(
        description=f"Applications in screened, phone_call or technical for "
        f"{STUCK_AFTER.days} days or more, per stage (pipeline order)."
    )
    offers_waiting: OffersWaiting = Field(
        description=f"Applications in offer for {OFFER_WAITING_AFTER.days} days or more."
    )
    quiet_campaigns: list[CampaignRef] = Field(
        description=f"Open campaigns with no change to them, their applications or their "
        f"resumes for {QUIET_AFTER.days} days or more, quietest first (at most "
        f"{QUIET_SHOWN})."
    )
    pool_suggestions: list[PoolSuggestions] = Field(
        description="Open campaigns whose talent-pool search waits for decisions, most pending "
        "first (E8-07). Empty without ``talent:source`` or the agency's ``talent_rediscovery`` "
        "flag.",
    )
    flagged: list[CampaignCount] = Field(
        description="Open campaigns with undecided candidates whose resume has an integrity "
        "flag nobody has dismissed, most first (E7-05)."
    )


class WeekDay(BaseModel):
    date: date_ = Field(description="A UTC day.")
    resumes: int = Field(description="Resumes uploaded that day.")
    strong_matches: int = Field(description="Applications scored a strong match that day.")


class WeekTotals(BaseModel):
    resumes: int
    strong_matches: int


class Week(BaseModel):
    """The last 7 days, in UTC until agencies have a time zone."""

    days: list[WeekDay] = Field(description="7 days, oldest first; the last one is today (UTC).")
    previous: WeekTotals = Field(description="The 7 days before them, in all.")


class Onboarding(BaseModel):
    """The getting-started steps, each true once done (within the clients you can see)."""

    client: bool = Field(description="There is a client.")
    campaign: bool = Field(description="There is a campaign.")
    resume: bool = Field(description="A resume was uploaded.")
    teammate: bool = Field(
        description="The agency has a second active member or a pending invitation."
    )


class Home(BaseModel):
    """Everything the Home screen shows, in one response."""

    active_campaigns: list[Campaign] = Field(
        description="The most recently updated active campaigns, with their counts."
    )
    processing: HomeProcessing
    recent_strong_matches: list[RecentMatch] = Field(
        description="Deprecated (use ready_for_review; removed once the Home screen has moved "
        "to it): the newest strong-match applications across the active campaigns."
    )
    ready_for_review: ReviewQueue = Field(
        description="Applications waiting for a first look: no stage yet, a strong or moderate "
        "match, in an active campaign."
    )
    attention: Attention
    week: Week
    onboarding: Onboarding


# ── Team (E2-07) ──────────────────────────────────────────────
class Member(BaseModel):
    """A member of the agency: their account, role, client access and status."""

    id: uuid.UUID = Field(description="The membership's id (the path of the member endpoints).")
    user: MemberUser
    role: Role
    all_clients: bool = Field(description="Every client of the agency (owners and admins: always).")
    clients: list[ClientRef] = Field(
        description="The clients a recruiter or viewer may see when all_clients is false, by "
        "name; empty otherwise."
    )
    status: MemberStatus
    last_active_at: datetime | None = Field(
        description="Their last sign-in to or request in this agency (null: never)."
    )
    joined_at: datetime
    deactivated_at: datetime | None


class MemberPage(Page[Member]):
    pass


class Invitation(BaseModel):
    """An open invitation: pending, or expired (resend it to renew it)."""

    id: uuid.UUID
    email: str
    role: Role
    all_clients: bool
    clients: list[ClientRef] = Field(
        description="The clients it gives when all_clients is false, by name; empty otherwise."
    )
    invited_by: MemberUser | None = Field(description="Who sent it (null if unknown).")
    status: InvitationStatus
    expires_at: datetime
    created_at: datetime


class InvitationPage(Page[Invitation]):
    pass
