"""``FakeAIService``: deterministic, offline, and plausible enough for dev and smoke tests."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.modules.ai.fake import FakeAIService, find_skills, hash_embedding
from app.modules.ai.schemas import ExtractionResult, JobRequirements
from app.modules.ai.service import Usage, metered

RESUME = """Jane Doe
jane.doe+cv@example.com | +91 98765 43210
github.com/janedoe | https://www.linkedin.com/in/jane-doe
Senior Backend Engineer at Acme, 6 years of experience
Skills: Python, FastAPI, PostgreSQL, Docker, Kubernetes, Go
B.Tech in Computer Science, IIT Bombay
Project: Resume parser with Python and Redis
AWS Certified Developer
"""


def test_extract_profile_reads_the_obvious_fields() -> None:
    profile = FakeAIService().extract_profile(RESUME)

    assert profile.name == "Jane Doe"
    assert profile.email == "jane.doe+cv@example.com"
    assert profile.phone == "+91 98765 43210"
    assert profile.github_url == "github.com/janedoe"
    assert profile.linkedin_url == "https://www.linkedin.com/in/jane-doe"
    assert profile.skills == [
        "Python",
        "Go",
        "PostgreSQL",
        "Redis",
        "FastAPI",
        "Docker",
        "Kubernetes",
        "AWS",
    ]
    assert profile.years_of_experience == 6.0
    assert [e["degree"] for e in profile.education] == ["B.Tech in Computer Science, IIT Bombay"]
    assert [w["role"] for w in profile.work_experience] == [
        "Senior Backend Engineer at Acme, 6 years of experience",
        "AWS Certified Developer",
    ]
    assert [p["technologies"] for p in profile.projects] == [["Python", "Redis"]]
    assert profile.certifications == ["AWS Certified Developer"]


def test_extract_profile_summarises_only_a_resume_with_a_summary_section() -> None:
    assert FakeAIService().extract_profile(RESUME).summary is None

    resume = RESUME.replace("Skills:", "Summary\nShe has built payment systems.\nSkills:")
    summary = FakeAIService().extract_profile(resume).summary
    # Neutral, as the extraction prompt asks of the model: no name, no gendered pronoun.
    assert summary == (
        "The candidate brings 6 years of experience and skills in Python, Go, PostgreSQL and Redis."
    )
    assert "Jane" not in summary and "Doe" not in summary
    assert not re.search(r"\b(he|she|him|her|his|hers)\b", summary, re.IGNORECASE)


@pytest.mark.parametrize(
    ("resume", "summary"),
    [
        ("PROFILE\nKeen to learn", "The candidate summarises their background in the resume."),
        (
            "About me\n1 year in Rust",
            "The candidate brings 1 year of experience and skills in Rust.",
        ),
        ("Objective:\nWrites Go", "The candidate brings skills in Go."),
    ],
)
def test_the_fake_summary_reads_the_facts_it_found(resume: str, summary: str) -> None:
    assert FakeAIService().extract_profile(resume).summary == summary


def test_extraction_snapshots_from_before_the_summary_still_validate() -> None:
    # resumes.extracted holds ExtractionResult dumps made before E6-02, without "summary".
    snapshot = {
        "name": "Jane Doe",
        "email": "jane@example.com",
        "phone": None,
        "github_url": None,
        "linkedin_url": None,
        "skills": ["Python"],
        "education": [],
        "work_experience": [],
        "certifications": [],
        "projects": [],
        "years_of_experience": 3.0,
    }
    extraction = ExtractionResult.model_validate(snapshot)
    assert extraction.summary is None
    assert extraction.model_dump() == {**snapshot, "summary": None}


def test_extract_profile_is_deterministic() -> None:
    assert FakeAIService().extract_profile(RESUME) == FakeAIService().extract_profile(RESUME)


def test_extract_profile_of_unrelated_text_finds_nothing() -> None:
    profile = FakeAIService().extract_profile("lorem ipsum dolor sit amet")

    assert profile == ExtractionResult(name=None, skills=[], years_of_experience=None)


def test_skill_matching_is_case_insensitive_and_whole_word() -> None:
    assert find_skills("python, GOLANG, google, go, c++ and C#, node.js") == [
        "Python",
        "Go",
        "C++",
        "C#",
        "Node.js",
    ]


def test_score_rewards_matching_skills_experience_projects_and_education() -> None:
    fake = FakeAIService()
    profile = fake.extract_profile(RESUME)
    requirements = JobRequirements(
        role="Backend Engineer", required_skills=["python", "Go", "Rust"]
    )

    result = fake.score(profile, requirements)

    assert result.score_breakdown == {
        "skills_match": 27,  # 2 of 3 required skills
        "experience_match": 30,
        "project_relevance": 5,
        "education_bonus": 7,
        "communication_quality": 3,
    }
    assert result.score == 72.0
    assert result.category == "moderate_match"
    assert result.missing_skills == ["Rust"]
    assert result.strengths == ["Knows python", "Knows Go"]
    assert result.recommendation == "Phone screen first"
    assert "Jane Doe matches 2 of 3 required skills" in result.summary
    assert result == fake.score(profile, requirements)


@pytest.mark.parametrize(
    ("skills", "years", "degree", "category"),
    [
        (["Python"], 10, True, "strong_match"),  # 40 + 30 + 7 + 3 = 80
        (["Python"], 2, False, "moderate_match"),  # 40 + 10 + 3 = 53
        (["Python"], 0, False, "weak_match"),  # 40 + 3 = 43
        ([], 4, False, "rejected"),  # 20 + 3 = 23
    ],
)
def test_score_category_follows_the_score_thresholds(
    skills: list[str], years: float, degree: bool, category: str
) -> None:
    education = [{"degree": "BSc"}] if degree else []
    profile = ExtractionResult(skills=skills, years_of_experience=years, education=education)

    result = FakeAIService().score(profile, JobRequirements(role="Dev", required_skills=["Python"]))

    assert result.category == category


async def test_parse_job_description() -> None:
    jd = "Senior Python Engineer. 5+ years with FastAPI, PostgreSQL and AWS."

    result = await FakeAIService().parse_job_description(jd)

    assert result.model_dump() == {
        "role_title": "Senior Python Engineer",
        "seniority": "senior",
        "skills": ["Python", "PostgreSQL", "FastAPI", "AWS"],
    }


@pytest.mark.parametrize(
    ("jd", "seniority"),
    [
        ("Staff Engineer", "staff"),
        ("Junior developer wanted", "junior"),
        ("Backend developer, 7 years", "senior"),
        ("Backend developer", "mid"),
        ("", "mid"),
    ],
)
async def test_parse_job_description_seniority(jd: str, seniority: str) -> None:
    result = await FakeAIService().parse_job_description(jd)

    assert result.seniority == seniority
    assert result.role_title  # never empty ("Unknown Role" for an empty JD)


def test_transcribe_page_images_is_deterministic_and_long_enough_to_process() -> None:
    fake = FakeAIService()

    text = fake.transcribe_page_images([b"page-1", b"page-2"])

    assert text == fake.transcribe_page_images([b"page-1", b"page-2"])
    assert text != fake.transcribe_page_images([b"other"])
    assert "2 page(s)" in text
    assert len(text) >= 50  # the extract task rejects shorter text


# ── Embeddings: feature hashing (E6-01, spec EPIC-06-08 §11.1) ──


def _cosine(a: list[float], b: list[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b, strict=True))


def test_embeddings_are_unit_vectors_named_after_the_fake_model() -> None:
    [embedding] = FakeAIService().embed_documents(["Python developer"])

    assert embedding.model == FakeAIService().embedding_model == "fake-hash@768"
    assert len(embedding.values) == 768
    assert math.sqrt(math.fsum(v * v for v in embedding.values)) == pytest.approx(1.0)


def test_n_texts_give_n_different_vectors_in_order() -> None:
    texts = ["Python and FastAPI", "Java and Spring", "Go and Kubernetes"]

    embeddings = FakeAIService().embed_documents(texts, ["skills", "experience", None])

    assert len({tuple(e.values) for e in embeddings}) == 3
    assert [e.values for e in embeddings] == [hash_embedding(t, 768) for t in texts]


def test_similarity_tracks_word_overlap() -> None:
    fake = FakeAIService()
    query = fake.embed_query("python fastapi engineer").values
    python_dev, java_dev, chef = (
        e.values
        for e in fake.embed_documents(
            [
                "Backend engineer: Python, FastAPI and PostgreSQL",
                "Backend engineer: Java and Spring",
                "Pastry chef, ten years in hotels",
            ]
        )
    )

    assert _cosine(query, python_dev) > _cosine(query, java_dev) > _cosine(query, chef)


def test_a_query_and_a_document_with_the_same_text_get_the_same_vector() -> None:
    fake = FakeAIService()

    assert fake.embed_query("C++ and C#") == fake.embed_documents(["C++ and C#"], ["skills"])[0]


def test_tokens_keep_cpp_and_csharp_apart_and_ignore_case_and_width() -> None:
    assert hash_embedding("C++", 768) != hash_embedding("C#", 768)
    assert hash_embedding("C++", 768) != hash_embedding("C", 768)
    assert hash_embedding("PYTHON", 768) == hash_embedding("python", 768)
    assert hash_embedding("\uff30ython", 768) == hash_embedding("python", 768)  # fullwidth P


def test_empty_text_still_gets_a_unit_vector() -> None:
    values = hash_embedding("", 768)

    assert math.sqrt(math.fsum(v * v for v in values)) == pytest.approx(1.0)
    assert values == hash_embedding("  ...  ", 768)


def test_embedding_dimensions_follow_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.platform.config import settings

    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 256)

    embedding = FakeAIService().embed_query("python")

    assert (embedding.model, len(embedding.values)) == ("fake-hash@256", 256)


def test_embed_documents_needs_a_title_per_text() -> None:
    with pytest.raises(ValueError, match="1 titles for 2 texts"):
        FakeAIService().embed_documents(["a", "b"], ["x"])


_EMBED_IN_A_NEW_PROCESS = """
import json
from app.modules.ai.fake import FakeAIService
ai = FakeAIService()
print(json.dumps([ai.embed_query("Senior Python engineer, payments").values,
                  ai.embed_documents(["Go, Kubernetes and C++ on AWS"])[0].values]))
"""


def test_embeddings_are_the_same_in_every_process(tmp_path: Path) -> None:
    """BLAKE2b, not Python's hash(), which is salted per process (PYTHONHASHSEED)."""
    backend_dir = Path(__file__).resolve().parents[3]
    outputs = []
    for seed in ("1", "2"):
        env = os.environ | {"PYTHONHASHSEED": seed, "PYTHONPATH": str(backend_dir)}
        env |= {"AI_PROVIDER": "fake"}
        result = subprocess.run(
            [sys.executable, "-c", _EMBED_IN_A_NEW_PROCESS],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        outputs.append(json.loads(result.stdout))

    here = FakeAIService()
    expected = [
        here.embed_query("Senior Python engineer, payments").values,
        here.embed_documents(["Go, Kubernetes and C++ on AWS"])[0].values,
    ]
    assert outputs[0] == outputs[1] == expected


# ── Usage ─────────────────────────────────────────────────────


async def test_every_method_reports_its_usage() -> None:
    fake = FakeAIService()

    with metered() as meter:
        profile = fake.extract_profile(RESUME)
        fake.score(profile, JobRequirements(role="Backend", required_skills=["Python"]))
        await fake.parse_job_description("Senior Python Engineer")
        fake.transcribe_page_images([b"png"])
        fake.embed_documents(["one two", "three"])
        fake.embed_query("four five six")

    assert [u.model for u in meter.records] == ["fake"] * 4 + ["fake-hash"] * 2
    assert meter.records[0].input_tokens == len(RESUME.split())
    assert all(u.output_tokens > 0 for u in meter.records[:4])
    assert meter.by_model()["fake-hash"] == Usage(model="fake-hash", embedding_tokens=6, calls=2)


def test_embeddings_are_reported_per_batch_of_100() -> None:
    with metered() as meter:
        FakeAIService().embed_documents([f"chunk {i}" for i in range(150)])

    assert [u.embedding_tokens for u in meter.records] == [200, 100]
