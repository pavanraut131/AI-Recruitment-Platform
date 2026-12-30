"""Protected attributes are never requirements (E8-03, spec EPIC-06-08 §10.4).

``brief_job`` asks the model to list requirements about a protected attribute as ignored, and a
code check (``app.modules.ai.protected``) backs it: a requirement the model returns anyway is
moved to ``ignored``. The fake reads a job description with the same keyword list. Briefs ask
for age, gender, nationality and "native speaker"; common technical phrases that share a word
("white-box testing", "single sign-on", "React Native") and legitimate requirements (work
authorisation, language fluency, years of experience) are kept.
"""

from __future__ import annotations

import pytest

from app.modules.ai.fake import FakeAIService
from app.modules.ai.protected import protected_attribute, protected_phrases, states_personal_detail
from app.modules.ai.schemas import IgnoredRequirement


@pytest.mark.parametrize(
    ("text", "attribute"),
    [
        ("Under 35", "age"),
        ("Candidates aged 25 to 30", "age"),
        ("25-35 years old", "age"),
        ("Young and energetic", "age"),
        ("Digital native", "age"),
        ("Male candidates only", "sex_or_gender"),
        ("Must be a woman", "sex_or_gender"),
        ("Female", "sex_or_gender"),
        ("Indian nationals only", "nationality"),
        ("British citizen", "nationality"),
        ("Nationality: German", "nationality"),
        ("Native English speaker", "nationality"),
        ("Native speaker of French", "nationality"),
        ("English as mother tongue", "nationality"),
        ("Native German", "nationality"),
        ("Christian values", "religion_or_belief"),
        ("Able-bodied", "disability_or_health"),
        ("No children", "pregnancy_or_family"),
        ("Married", "marital_status"),
        ("Must be single", "marital_status"),
        ("Caucasian", "race_or_ethnicity"),
        ("Straight candidates", "sexual_orientation"),
    ],
)
def test_requirements_about_protected_attributes_are_flagged(text: str, attribute: str) -> None:
    assert protected_attribute(text) == attribute


@pytest.mark.parametrize(
    "text",
    [
        "Python",
        "Over 10 years of experience",
        "5+ years with Kafka",
        "At least 10 years in backend",
        "Right to work in the UK",
        "Authorised to work in the EU; citizenship not required",
        "Security clearance (citizen of the UK)",
        "Fluent German",
        "Business-level English",
        "White-box testing",
        "Black-box testing",
        "Whiteboard interviews",
        "Single sign-on (SAML)",
        "Single-page applications",
        "React Native",
        "Native mobile apps",
        "Engineering management",
        "Object storage",
        "Image pipelines",
        "Health insurance claims processing",
        "Agile delivery",
    ],
)
def test_legitimate_and_technical_requirements_are_kept(text: str) -> None:
    assert protected_attribute(text) is None


def test_the_fake_lists_the_descriptions_protected_sentences_as_ignored() -> None:
    description = (
        "We build payment APIs in Python.\n"
        "- Candidates must be under 35.\n"
        "- Male candidates preferred.\n"
        "- Native English speaker.\n"
        "- Indian nationals only.\n"
        "- Right to work in the UK."
    )

    brief = FakeAIService().brief_job("Backend Engineer", description, ["Python"])

    assert brief.ignored == [
        IgnoredRequirement(text="Candidates must be under 35.", attribute="age"),
        IgnoredRequirement(text="Male candidates preferred.", attribute="sex_or_gender"),
        IgnoredRequirement(text="Native English speaker.", attribute="nationality"),
        IgnoredRequirement(text="Indian nationals only.", attribute="nationality"),
    ]
    assert [r.text for r in brief.must_haves] == ["Python"]


def test_the_code_check_moves_a_protected_requirement_the_model_returned_anyway() -> None:
    # A model that ignores its instruction: protected requirements among the must-haves.
    answer = {
        "must_haves": [
            {"text": "Python", "kind": "skill"},
            {"text": "Under 35", "kind": "experience"},
            {"text": "Native English speaker", "kind": "credential"},
            {"text": "Right to work in the UK", "kind": "credential"},
        ],
        "nice_to_haves": [{"text": "Female", "kind": "experience"}],
        "ignored": [{"text": "Under 35", "attribute": "age"}],
    }
    brief = FakeAIService(script={"brief_job": [answer]}).brief_job("Engineer", None, [])

    assert [(r.id, r.text) for r in brief.must_haves] == [
        ("m1", "Python"),
        ("m2", "Right to work in the UK"),
    ]
    assert brief.nice_to_haves == []
    assert brief.ignored == [
        IgnoredRequirement(text="Under 35", attribute="age"),  # listed once
        IgnoredRequirement(text="Native English speaker", attribute="nationality"),
        IgnoredRequirement(text="Female", attribute="sex_or_gender"),
    ]


def test_a_protected_required_skill_is_ignored_and_does_not_take_a_must_have_place() -> None:
    skills = ["Male only", "Python", "Go", "Java", "Rust", "Ruby", "PHP"]
    brief = FakeAIService().brief_job("Engineer", None, skills)

    assert [r.text for r in brief.must_haves] == skills[1:]
    assert brief.ignored == [IgnoredRequirement(text="Male only", attribute="sex_or_gender")]


def test_a_query_that_names_a_protected_attribute_or_work_authorisation_is_dropped() -> None:
    # Seen on gemini-3.5-flash-lite (2026-12-28): a second-round query for "right to work"
    # read "UK citizen or settled status engineer with Python and PostgreSQL".
    answer = {
        "queries": [
            {"text": "UK citizen or settled status engineer with Python", "covers": ["m1"]},
            {"text": "Young Python developer", "covers": ["m1"]},
            {"text": "Eligible to work in UK backend developer", "covers": ["m1"]},
            {"text": "Python payment APIs", "covers": ["m1"]},
        ]
    }
    brief = FakeAIService().brief_job("Engineer", None, ["Python"])

    queries = FakeAIService(script={"plan_queries": [answer]}).plan_queries(brief)

    # Work authorisation is not searched for either (E8-04): résumés rarely state it.
    assert [q.text for q in queries] == ["Python payment APIs"]


def test_work_authorisation_stays_in_the_brief_but_is_not_searched_or_judged() -> None:
    # The owner's E8-03 run: the model turned "Right to work in the UK" into queries.
    answer = {
        "must_haves": [
            {"text": "Python", "kind": "skill"},
            {"text": "Right to work in the UK", "kind": "credential"},
        ],
        "nice_to_haves": [{"text": "Security clearance", "kind": "credential"}],
    }
    ai = FakeAIService(script={"brief_job": [answer]})
    brief = ai.brief_job("Engineer", None, [])

    assert [(r.id, r.searchable) for r in brief.requirements] == [
        ("m1", True),
        ("m2", False),
        ("n1", False),
    ]
    assert [r.id for r in brief.searchable_requirements] == ["m1"]

    ai.plan_queries(brief)
    assert "Right to work" not in ai.calls[-1].prompt
    assessment = ai.assess_candidate(brief, "C1", [])
    assert [v.requirement_id for v in assessment.verdicts] == ["m1"]
    assert "Right to work" not in ai.calls[-1].prompt


def test_protected_phrases_splits_sentences_and_bullets() -> None:
    assert protected_phrases("Python. Under 30!\n* Married\nGood with Kafka") == [
        ("Under 30!", "age"),
        ("Married", "marital_status"),
    ]


# ── A resume's sentences (E7-03, spec EPIC-07 §6.2) ───────────────────────────
# Scoring leaves out of its passages every sentence that states a protected attribute or a postal
# address. A resume's numbers are mostly not ages: "over 20 engineers" stays.
@pytest.mark.parametrize(
    "sentence",
    [
        "Age: 34",
        "Aged 29, based in Leeds",
        "I am 41 years old",
        "Date of birth: 12/03/1990",
        "DOB: 1990-03-12",
        "Born in 1988",
        "Marital status: married",
        "Nationality: Indian",
        "Religion: Hindu",
        "Gender: female",
        "Native Hindi speaker",
        "Address: 14 Elm Road, Leeds",
        "221B Baker Street, London",
        "Flat 4, 9 Mill Lane",
        "London SW1A 1AA",
        "Springfield, IL 62704",
    ],
)
def test_a_resume_sentence_stating_a_personal_detail_is_found(sentence: str) -> None:
    assert states_personal_detail(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "Led a team of over 20 engineers",
        "Cut latency by over 40 percent",
        "Under 10 ms p99 for 2M requests a day",
        "Built payment APIs in Go serving 2M requests a day",
        "Migrated 14 services to Kubernetes",
        "Wrote the white-box test suite",
        "Engineer at Ledgerly (2019 - 2023)",
        "Fluent German and English",
        "Right to work in the UK",
        "Built the address book service",
        "Designed the 3 way merge tool",
    ],
)
def test_ordinary_resume_sentences_are_kept(sentence: str) -> None:
    assert not states_personal_detail(sentence)
