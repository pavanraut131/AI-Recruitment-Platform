"""R2: the demo data's plan and resumes (``app.devtools.demo_data``, ``app.devtools.demo_pdf``).

Pure: no database or API. The resumes are checked the way the upload pipeline reads them: the
PDF's text through ``ingestion.pdf.extract_text_from_pdf``, then the fake AI provider's profile,
the campaign's brief and the score from verified verdicts (``ingestion.scoring``, E7-03;
``AI_PROVIDER=fake``, the default of the demo).
"""

from __future__ import annotations

import collections
import functools
import hashlib
import re
import uuid
from datetime import UTC, datetime

import pytest

from app.devtools import demo_data, demo_pdf
from app.devtools.demo_data import Upload
from app.modules.ai.fake import FakeAIService, find_skills
from app.modules.hiring.service import StoredBrief
from app.modules.ingestion import scoring
from app.modules.ingestion.pdf import extract_text_from_pdf, is_valid_pdf
from app.modules.ingestion.tasks import person_profile
from app.modules.talent.identity import normalize_email, normalize_phone

PLAN = demo_data.build_plan()
FAKE = FakeAIService()
NOW = datetime(2026, 12, 30, tzinfo=UTC)


def _resume(upload: Upload) -> bytes:
    return demo_data.resume_pdf(
        PLAN.candidate(upload.candidate), near_duplicate=upload.near_duplicate
    )


@functools.cache
def _brief(agency: str, key: str) -> StoredBrief:
    campaign = PLAN.agency(agency).campaign(key)
    brief = FAKE.brief_job(campaign.role, campaign.description, list(campaign.required_skills))
    return StoredBrief(
        id=uuid.uuid4(), version=1, brief=brief, source_hash="", model="fake", created_at=NOW
    )


def _score(upload: Upload, text: str) -> tuple[float, str]:
    profile = FAKE.extract_profile(text)
    scored = scoring.assess(
        _brief(upload.agency, upload.campaign),
        person_profile(profile),
        profile.years_of_experience,
        text,
        resume_id=uuid.uuid4(),
        ai=FAKE,
    )
    assert scored.assessment.checked.dropped == 0  # every quote is in the resume's text
    return scored.assessment.computed.score, scored.assessment.computed.category


# ── The plan ─────────────────────────────────────────────────
def test_the_plan_is_deterministic() -> None:
    again = demo_data.build_plan()
    assert again == PLAN
    assert [_resume(u) for u in again.uploads] == [_resume(u) for u in PLAN.uploads]


def test_two_agencies_with_clients_campaigns_and_about_40_candidates() -> None:
    assert [a.slug for a in PLAN.agencies] == ["default", "northbank"]
    for agency in PLAN.agencies:
        assert 2 <= len(agency.clients) <= 3
        assert 3 <= len(agency.campaigns) <= 4
        assert {c.client for c in agency.campaigns} <= set(agency.clients)
        assert agency.limited_client in agency.clients
        for campaign in agency.campaigns:
            assert len(campaign.description) <= 5000
            assert set(campaign.required_skills) <= set(find_skills(campaign.description))
    assert len(PLAN.candidates) == 40
    by_agency = collections.Counter(c.agency for c in PLAN.candidates)
    assert by_agency == {"default": 24, "northbank": 16}


def test_some_people_apply_twice_and_one_sends_a_near_duplicate() -> None:
    campaigns_of: dict[str, set[str]] = collections.defaultdict(set)
    for upload in PLAN.uploads:
        if not upload.near_duplicate:
            campaigns_of[upload.candidate].add(upload.campaign)
    twice = [key for key, campaigns in campaigns_of.items() if len(campaigns) == 2]
    assert len(twice) >= 4
    assert all(len(campaigns) <= 2 for campaigns in campaigns_of.values())

    [dup] = [u for u in PLAN.uploads if u.near_duplicate]
    assert dup.wave == 2 and all(u.wave == 1 for u in PLAN.uploads if u is not dup)
    original = next(
        u
        for u in PLAN.uploads
        if u.candidate == dup.candidate and u.campaign == dup.campaign and u is not dup
    )
    first, second = (
        FAKE.extract_profile(extract_text_from_pdf(_resume(u)) or "") for u in (original, dup)
    )
    # Written differently, a different file, the same identity once normalised.
    assert (first.email, first.phone) != (second.email, second.phone)
    assert hashlib.sha256(_resume(original)).digest() != hashlib.sha256(_resume(dup)).digest()
    assert normalize_email(first.email) == normalize_email(second.email)
    assert normalize_phone(first.phone, "IN") == normalize_phone(second.phone, "IN") is not None


def test_people_are_fictional_and_distinct() -> None:
    names = [c.name for c in PLAN.candidates]
    assert len(set(names)) == len(names)
    assert len({c.first for c in PLAN.candidates}) == len(names)
    assert len({c.last for c in PLAN.candidates}) == len(names)
    emails = [c.email for c in PLAN.candidates]
    assert len(set(emails)) == len(emails)
    assert all(e.rsplit("@", 1)[1] in demo_data.EMAIL_DOMAINS for e in emails)
    assert all(d.endswith(".example") for d in demo_data.EMAIL_DOMAINS)
    # US numbers reserved for fiction: 555-0100 to 555-0199.
    assert all(re.fullmatch(r"\+1 \(202\) 555-01\d\d", c.phone) for c in PLAN.candidates)
    phones = [normalize_phone(c.phone, "IN") for c in PLAN.candidates]
    assert None not in phones and len(set(phones)) == len(phones)


# ── The resumes ──────────────────────────────────────────────
@pytest.mark.parametrize("upload", PLAN.uploads, ids=lambda u: f"{u.campaign}-{u.candidate}")
def test_each_resume_is_a_pdf_whose_text_gives_the_planned_profile(upload: Upload) -> None:
    person = PLAN.candidate(upload.candidate)
    pdf = _resume(upload)
    assert is_valid_pdf(pdf)
    text = extract_text_from_pdf(pdf)
    assert text is not None
    expected = demo_data.resume_text(person, near_duplicate=upload.near_duplicate)
    assert text.split() == expected.split()
    assert "Fictional resume" in text

    profile = FAKE.extract_profile(text)
    assert profile.name == person.name
    assert normalize_email(profile.email) == person.email
    assert normalize_phone(profile.phone, "IN") == normalize_phone(person.phone, "IN")
    # Only the skills the person has are named anywhere (a stray "rest of" would be REST).
    assert profile.skills == list(person.skills)
    assert profile.years_of_experience == (float(person.years) if person.years else None)
    assert len(re.findall(r"\d+\s*years?\b", text)) == (1 if person.years else 0)


def test_the_fake_scores_spread_over_every_category_in_every_campaign() -> None:
    categories: dict[str, set[str]] = collections.defaultdict(set)
    scores: list[float] = []
    for upload in PLAN.uploads:
        score, category = _score(upload, extract_text_from_pdf(_resume(upload)) or "")
        scores.append(score)
        if not upload.near_duplicate:
            categories[upload.campaign].add(category)
        person = PLAN.candidate(upload.candidate)
        primary = next(u for u in PLAN.uploads if u.candidate == person.key)
        if upload is primary:
            expected = {
                "strong": "strong_match",
                "moderate": "moderate_match",
                "poor": "low_match",
            }.get(person.tier)
            if expected:
                assert category == expected, (person.name, score)
    for campaign, seen in categories.items():
        assert "strong_match" in seen and "low_match" in seen, campaign
        assert len(seen) >= 3, campaign
    assert len(set(scores)) >= 12


def test_stage_plan_follows_the_ranking_and_the_categories() -> None:
    ranked = ["strong_match", "strong_match", "moderate_match", "moderate_match", "moderate_match",
              "moderate_match", "weak_match", "weak_match", "low_match", "low_match"]  # fmt: skip
    stages = [stage for stage, _ in demo_data.stage_plan(ranked, closed=False)]
    # The second strong match waits for a first look; the ladder goes on with the next one.
    # The first weak match gets a call anyway (the client asked): a decision against the AI.
    assert stages == ["offer", None, "technical", "phone_call", "screened", "screened",
                      "phone_call", None, "rejected_manual", "rejected_manual"]  # fmt: skip
    assert demo_data.stage_plan(ranked, closed=False)[6][1] == demo_data.AGAINST_THE_AI_NOTE
    # A closed campaign has no such call.
    closed = demo_data.stage_plan(["strong_match", "weak_match", "low_match"], closed=True)
    assert closed == [
        ("hired", demo_data.NOTES["hired"]),
        (None, None),
        ("rejected_manual", demo_data.NOTES["rejected_manual"]),
    ]


def test_every_campaign_under_the_fake_has_a_pipeline() -> None:
    """With the fake's scores, each campaign has an offer (or a hire), a rejection and someone
    not reviewed yet."""
    by_campaign: dict[str, list[tuple[float, str]]] = collections.defaultdict(list)
    for upload in PLAN.uploads:
        if not upload.near_duplicate:
            by_campaign[upload.campaign].append(
                _score(upload, extract_text_from_pdf(_resume(upload)) or "")
            )
    for agency in PLAN.agencies:
        for campaign in agency.campaigns:
            ranked = [category for _, category in sorted(by_campaign[campaign.key], reverse=True)]
            stages = [stage for stage, _ in demo_data.stage_plan(ranked, closed=campaign.close)]
            assert ("hired" if campaign.close else "offer") in stages, campaign.key
            assert "rejected_manual" in stages and None in stages, campaign.key


def test_pdf_writer_wraps_long_lines_and_adds_pages() -> None:
    blocks: list[demo_pdf.Block] = [demo_pdf.Text("word " * 400)]
    blocks += [demo_pdf.Text(f"Line {i} (with parentheses) and a back\\slash") for i in range(80)]
    pdf = demo_pdf.render(blocks, title="Test (1)", footer="Footer")
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    assert b"/Count 3" in pdf
    text = extract_text_from_pdf(pdf) or ""
    assert "Line 79 (with parentheses) and a back\\slash" in text
    assert text.count("Footer") == 3


def test_every_planned_stage_change_is_a_valid_request() -> None:
    """``make demo-data`` moves applications through ``PATCH /applications/{id}``: every body it
    sends must pass the API's own schema, "not a fit" with its reason (E7-06)."""
    from app.modules.hiring.schemas_v2 import ApplicationUpdate

    ranked = ["strong_match", "strong_match", "moderate_match", "weak_match", "low_match"]
    planned = [
        *demo_data.stage_plan(ranked, closed=False),
        *demo_data.stage_plan(ranked, closed=True),
    ]
    bodies = [demo_data.stage_request(stage, note) for stage, note in planned if stage]
    assert {b["pipeline_stage"] for b in bodies} >= {"rejected_manual", "phone_call", "hired"}
    for body in bodies:
        update = ApplicationUpdate.model_validate(body)
        assert (update.rejection is not None) == (body["pipeline_stage"] == "rejected_manual")
