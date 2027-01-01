"""``talent.build_chunks`` (spec EPIC-06-08 §6.1, E6-02): sections, labels, the 1,500-character
split, ``verbatim``, ``content_hash``, and no name or contact details in any chunk.

The privacy property runs over the demo data (``app.devtools.demo_data``: 40 fictional
candidates), through the fake provider's extraction of each resume's text and through a profile
built from the candidate's own fields, with the name, email, phone and links also planted in
the descriptions and the summary.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from app.devtools.demo_data import Candidate, build_plan, resume_text
from app.modules.ai.fake import FakeAIService
from app.modules.talent.chunks import MAX_CHUNK_CHARS
from app.modules.talent.schemas import Chunk, PersonProfile, chunk_content_hash
from app.modules.talent.service import build_chunks

PROFILE = PersonProfile(
    full_name="Tamsin Okonkwo",
    github_url="https://github.com/tokonkwo",
    linkedin_url="https://www.linkedin.com/in/tamsin-okonkwo",
    skills=["Python", "C++", "Go", "Node.js", "Python"],
    work_experience=[
        {
            "role": "Backend Engineer",
            "company": "Finch Pay",
            "duration": "2019 - 2023",
            "description": "Built card-payment services in Go and C++. Ran the CI/CD pipeline.",
        },
        {"role": "Intern", "company": "Quarrystone Bank", "duration": "2018"},
    ],
    projects=[
        {
            "name": "Ledger",
            "description": "A double-entry ledger for small shops.",
            "technologies": ["Node.js", "PostgreSQL"],
        }
    ],
    education=[{"degree": "BSc Computing", "institution": "Ashgrove University", "year": "2018"}],
    certifications=["AWS Certified Developer"],
)
RAW_TEXT = """Tamsin Okonkwo
tamsin@mailbox.example | +44 20 7946 0958 | https://github.com/tokonkwo
Backend Engineer, Finch Pay, 2019 - 2023
Built card-payment services in Go and C++.
Ran the   CI/CD pipeline.
Intern, Quarrystone Bank, 2018
Ledger: a double-entry ledger for small shops (Node.js, PostgreSQL)
BSc Computing, Ashgrove University, 2018
Skills: Python, C++, Go, Node.js
AWS Certified Developer
"""


def _by_section(chunks: list[Chunk]) -> dict[str, list[Chunk]]:
    out: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        out.setdefault(chunk.section, []).append(chunk)
    return out


# ── Sections, text and labels ───────────────────────────────
def test_one_chunk_per_entry_in_section_order_with_the_specs_texts() -> None:
    chunks = build_chunks(PROFILE, RAW_TEXT, summary="The candidate builds payment systems.")
    assert [(c.section, c.ordinal) for c in chunks] == [
        ("summary", 0),
        ("experience", 0),
        ("experience", 1),
        ("project", 0),
        ("education", 0),
        ("skills", 0),
    ]
    assert [(c.label, c.text) for c in chunks] == [
        ("Summary", "The candidate builds payment systems."),
        (
            "Experience · Finch Pay, 2019 - 2023",
            "Backend Engineer, Finch Pay (2019 - 2023). Built card-payment services in Go and "
            "C++. Ran the CI/CD pipeline.",
        ),
        ("Experience · Quarrystone Bank, 2018", "Intern, Quarrystone Bank (2018)."),
        (
            "Project · Ledger",
            "Ledger. A double-entry ledger for small shops. Technologies: Node.js, PostgreSQL.",
        ),
        ("Education · Ashgrove University, 2018", "BSc Computing, Ashgrove University (2018)."),
        ("Skills", "Skills: Python, C++, Go, Node.js. Certifications: AWS Certified Developer."),
    ]


def test_no_summary_no_summary_chunk_and_an_empty_profile_no_chunks() -> None:
    assert [c.section for c in build_chunks(PROFILE, RAW_TEXT)][0] == "experience"
    assert build_chunks(PROFILE, RAW_TEXT, summary="   ")[0].section == "experience"
    assert build_chunks(PersonProfile(full_name="Nobody"), "Nobody") == []


def test_search_text_and_terms_are_normalised() -> None:
    sections = _by_section(build_chunks(PROFILE, RAW_TEXT))
    experience = sections["experience"][0]
    # Prose: terms normalised, "Go" left alone (in prose it may be the verb).
    assert experience.search_text == (
        "Backend Engineer, Finch Pay (2019 - 2023). Built card-payment services in Go and "
        "cplusplus. Ran the cicd pipeline."
    )
    # The profile's skills the chunk mentions, as single lowercase terms ("Go" by its case).
    assert experience.terms == "cplusplus golang"
    project = sections["project"][0]
    assert project.terms == "nodejs postgresql"
    skills = sections["skills"][0]
    assert skills.terms == "python cplusplus golang nodejs"
    assert skills.search_text == (
        "Skills: Python, cplusplus, golang, nodejs. Certifications: AWS Certified Developer."
    )
    assert sections["education"][0].terms == ""


def test_go_in_prose_is_not_the_skill() -> None:
    profile = PROFILE.model_copy(
        update={"work_experience": [{"role": "Lead", "description": "Helped the team go live."}]}
    )
    [experience] = _by_section(build_chunks(profile, ""))["experience"]
    assert experience.terms == ""


def test_other_key_names_and_plain_strings_are_read() -> None:
    # model_construct: a stored profile (JSONB) may hold a plain string, which the schema's
    # dict entries would refuse.
    profile = PersonProfile.model_construct(
        work_experience=[
            {
                "title": "SRE",
                "employer": "Velmora Media",
                "start_date": "2020",
                "end_date": "2022",
                "responsibilities": ["Ran Kubernetes", "On call"],
            },
            "Freelance consulting for small shops",
        ],
        projects=[{"title": "Wiki search", "technologies": "Python, Redis"}],
        education=[{"qualification": "MSc", "school": "University of Lowmarsh", "dates": 2016}],
    )
    texts = [c.text for c in build_chunks(profile, "")]
    assert texts == [
        "SRE, Velmora Media (2020 - 2022). Ran Kubernetes. On call.",
        "Freelance consulting for small shops",
        "Wiki search. Technologies: Python, Redis.",
        "MSc, University of Lowmarsh (2016).",
    ]


# ── Size ────────────────────────────────────────────────────
def _sentences(n: int) -> str:
    return " ".join(f"Sentence {i:03d} says something about the work done there." for i in range(n))


def test_a_long_entry_is_cut_on_sentence_boundaries_with_its_heading() -> None:
    description = _sentences(70)  # 3,849 characters: pieces of 26, 26 and 18 sentences
    profile = PersonProfile(
        work_experience=[
            {
                "role": "Engineer",
                "company": "Finch Pay",
                "duration": "2019",
                "description": description,
            },
            {"role": "Intern", "company": "Brightmoor Freight"},
        ]
    )
    experience = _by_section(build_chunks(profile, description))["experience"]
    assert len(experience) == 4  # three pieces, then the next entry
    assert [c.ordinal for c in experience] == [0, 1, 2, 3]
    pieces = experience[:3]
    for chunk in pieces:
        assert len(chunk.text) <= MAX_CHUNK_CHARS
        assert chunk.text.startswith("Engineer, Finch Pay (2019). Sentence ")
        assert chunk.text.endswith("there.")
        assert chunk.label == "Experience · Finch Pay, 2019"
        assert chunk.verbatim
    # Nothing lost, nothing repeated.
    bodies = [c.text.removeprefix("Engineer, Finch Pay (2019). ") for c in pieces]
    assert " ".join(bodies) == description
    assert experience[3].text == "Intern, Brightmoor Freight."


def test_an_overlong_sentence_or_word_is_still_cut_to_size() -> None:
    word = "x" * 4000
    long_sentence = " ".join(["word"] * 900)  # one sentence of 4,499 characters
    profile = PersonProfile(
        projects=[{"name": "P", "description": f"{long_sentence} {word}", "technologies": ["Go"]}],
        skills=[f"Skill{i:04d}" for i in range(400)],
    )
    chunks = build_chunks(profile, "")
    assert all(1 <= len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    projects = _by_section(chunks)["project"]
    assert all(c.text.startswith("P. ") and c.text.endswith("Technologies: Go.") for c in projects)
    assert "".join(c.text for c in projects).count("x") == 4000
    skills = _by_section(chunks)["skills"]
    assert len(skills) > 1
    assert all(c.text.startswith("Skills: Skill") for c in skills)
    assert sum(c.text.count("Skill") - 1 for c in skills) == 400


# ── verbatim ────────────────────────────────────────────────
def test_verbatim_means_the_descriptive_text_is_in_the_raw_text() -> None:
    sections = _by_section(build_chunks(PROFILE, RAW_TEXT, summary="Builds payment systems."))
    # Whitespace and case don't matter; the split sentences are each in the text.
    assert sections["experience"][0].verbatim
    # No description: the title and the company are the descriptive text.
    assert sections["experience"][1].verbatim
    # "A double-entry ledger" (the profile's capital A) is in the text after case-folding.
    assert sections["project"][0].verbatim
    assert sections["education"][0].verbatim
    assert sections["skills"][0].verbatim
    # The model's summary is not in the resume.
    assert not sections["summary"][0].verbatim


def test_paraphrase_or_no_raw_text_is_not_verbatim() -> None:
    paraphrased = PROFILE.model_copy(
        update={"work_experience": [{"role": "Engineer", "description": "Wrote payment code."}]}
    )
    assert not _by_section(build_chunks(paraphrased, RAW_TEXT))["experience"][0].verbatim
    assert not any(c.verbatim for c in build_chunks(PROFILE, ""))
    assert not any(c.verbatim for c in build_chunks(PROFILE, None))


def test_a_skill_must_appear_as_a_word() -> None:
    profile = PersonProfile(skills=["Go"])
    assert not build_chunks(profile, "Worked at Google")[0].verbatim
    assert build_chunks(profile, "Skills: Go, SQL")[0].verbatim


# ── content_hash and purity ─────────────────────────────────
def test_content_hash_is_sha256_of_the_text_and_the_model() -> None:
    chunk = build_chunks(PROFILE, RAW_TEXT)[0]
    expected = hashlib.sha256(f"gemini-embedding-2@768\0{chunk.text}".encode()).digest()
    assert chunk.content_hash("gemini-embedding-2@768") == expected
    assert len(expected) == 32
    assert chunk.content_hash("fake-hash@768") != expected
    assert chunk_content_hash(chunk.text, "gemini-embedding-2@768") == expected


def test_build_chunks_is_deterministic_and_leaves_its_input_alone() -> None:
    before = PROFILE.model_dump()
    first = build_chunks(PROFILE, RAW_TEXT, summary="Builds payment systems.")
    second = build_chunks(PROFILE, RAW_TEXT, summary="Builds payment systems.")
    assert first == second
    assert PROFILE.model_dump() == before


# ── Never a name, an email, a phone or a link ───────────────
PLAN = build_plan()


def _identifiers(candidate: Candidate) -> list[str]:
    local = candidate.email.split("@")[0]
    return [candidate.first, candidate.last, candidate.name, candidate.email, local]


def _assert_anonymous(chunks: list[Chunk], candidate: Candidate) -> None:
    phone_digits = re.sub(r"\D", "", candidate.phone)
    for chunk in chunks:
        for field in (chunk.label, chunk.text, chunk.search_text, chunk.terms):
            lowered = field.casefold()
            for identifier in _identifiers(candidate):
                pattern = rf"(?<!\w){re.escape(identifier.casefold())}(?!\w)"
                assert not re.search(pattern, lowered), (identifier, field)
            assert phone_digits[-7:] not in re.sub(r"\D", "", field), field
            assert "http" not in lowered and "www." not in lowered, field
            assert "github.com" not in lowered and "linkedin.com" not in lowered, field
            assert "@" not in field, field


def _own_profile(candidate: Candidate, plant: str) -> tuple[PersonProfile, str]:
    """The candidate's fields as an extraction would give them, with ``plant`` (identifying
    text) added to every description, as a careless or hostile extraction might."""
    work: list[dict[str, Any]] = [
        {
            "role": job.title,
            "company": job.company,
            "duration": job.period,
            "description": " ".join([*job.bullets, plant]),
        }
        for job in candidate.jobs
    ]
    projects: list[dict[str, Any]] = [
        {"name": p, "description": f"{p}. {plant}", "technologies": list(candidate.skills[:2])}
        for p in candidate.projects
    ]
    profile = PersonProfile(
        full_name=candidate.name,
        github_url=f"https://github.com/{candidate.first.lower()}",
        linkedin_url=f"linkedin.com/in/{candidate.first.lower()}-{candidate.last.lower()}",
        skills=list(candidate.skills),
        work_experience=work,
        projects=projects,
        education=[{"degree": candidate.education or "", "institution": "", "year": None}],
        certifications=[candidate.certification] if candidate.certification else [],
    )
    return profile, plant


def _plants(candidate: Candidate) -> st.SearchStrategy[str]:
    github = f"https://github.com/{candidate.first.lower()}"
    linkedin = f"linkedin.com/in/{candidate.first.lower()}-{candidate.last.lower()}"
    pieces = [
        candidate.name,
        candidate.name.upper(),
        f"{candidate.first}'s",
        candidate.last,
        candidate.email,
        candidate.email.upper(),
        candidate.phone,
        re.sub(r"\D", "", candidate.phone),
        github,
        linkedin,
        f"www.{candidate.last.lower()}.example/cv",
    ]
    return st.lists(st.sampled_from(pieces), min_size=1, max_size=4).map(
        lambda found: "Contact " + " or ".join(found) + "."
    )


@settings(max_examples=120, deadline=None)
@given(data=st.data())
def test_no_chunk_names_or_contacts_the_candidate(data: st.DataObject) -> None:
    candidate = data.draw(st.sampled_from(PLAN.candidates), label="candidate")
    text = resume_text(candidate)

    # Through the fake provider's extraction of the resume.
    extraction = FakeAIService().extract_profile(text)
    profile = PersonProfile(
        full_name=extraction.name,
        github_url=extraction.github_url,
        linkedin_url=extraction.linkedin_url,
        skills=extraction.skills,
        education=extraction.education,
        work_experience=extraction.work_experience,
        certifications=extraction.certifications,
        projects=extraction.projects,
    )
    chunks = build_chunks(profile, text, summary=extraction.summary)
    assert chunks
    _assert_anonymous(chunks, candidate)

    # The candidate's own fields, with identifying text planted in the descriptions and summary.
    plant = data.draw(_plants(candidate), label="plant")
    profile, plant = _own_profile(candidate, plant)
    chunks = build_chunks(
        profile, f"{text}\n{plant}", summary=f"{candidate.name} is great. {plant}"
    )
    assert {c.section for c in chunks} >= {"summary", "experience", "education", "skills"}
    _assert_anonymous(chunks, candidate)


def test_every_demo_candidate_has_anonymous_chunks() -> None:
    """The property above, exhaustively over the 40 candidates (with one fixed plant)."""
    for candidate in PLAN.candidates:
        text = resume_text(candidate)
        profile, plant = _own_profile(candidate, f"Reach {candidate.name} at {candidate.email}.")
        chunks = build_chunks(profile, f"{text}\n{plant}", summary=plant)
        _assert_anonymous(chunks, candidate)
        # The work itself survives the redaction.
        experience = [c for c in chunks if c.section == "experience"]
        assert len(experience) == len(candidate.jobs)
        for chunk, job in zip(experience, candidate.jobs, strict=True):
            assert chunk.text.startswith(f"{job.title}, {job.company} ({job.period}).")


def test_a_name_that_is_also_a_skill_keeps_the_skill() -> None:
    profile = PersonProfile(full_name="Ruby Marchetti", skills=["Ruby", "Rails"])
    chunks = build_chunks(profile, "", summary="Ruby Marchetti writes Ruby. Marchetti likes Rails.")
    assert chunks[0].text == "the candidate writes Ruby. the candidate likes Rails."
    assert chunks[-1].text == "Skills: Ruby, Rails."


def test_dates_and_counts_are_not_mistaken_for_phone_numbers() -> None:
    profile = PersonProfile(
        work_experience=[
            {
                "role": "Engineer",
                "duration": "2008 - 2012 - 2016",
                "description": "Served 40,000 requests a minute; cut costs from 2019 2020 to 2021.",
            }
        ]
    )
    [chunk] = build_chunks(profile, "")
    assert chunk.text == (
        "Engineer (2008 - 2012 - 2016). Served 40,000 requests a minute; cut costs from "
        "2019 2020 to 2021."
    )


# ── The scoring passages (E7-03, spec EPIC-07 §6.2) ─────────
# ``blind`` is the check ``ai`` gives (``states_personal_detail``); talent may not import ai, so
# the tests pass a stand-in that flags sentences mentioning "married" or a street.
def _flags(sentence: str) -> bool:
    return "married" in sentence.lower() or "Elm Road" in sentence


BLIND_PROFILE = PROFILE.model_copy(
    update={
        "work_experience": [
            {
                "role": "Backend Engineer",
                "company": "Finch Pay",
                "duration": "2019 - 2023",
                "description": "Built card-payment services in Go. Married with two cats. "
                "Lives at 14 Elm Road.",
            }
        ],
        "education": [
            {
                "degree": "BSc Computing",
                "institution": "Ashgrove University",
                "year": "2018",
                "description": "Graduated in June 2018 with honours.",
            }
        ],
    }
)


def test_scoring_passages_have_no_summary() -> None:
    chunks = build_chunks(PROFILE, RAW_TEXT, summary="A backend engineer.", blind=_flags)
    assert "summary" not in {c.section for c in chunks}


def test_scoring_passages_leave_out_the_dates_of_education_entries() -> None:
    chunks = build_chunks(BLIND_PROFILE, RAW_TEXT, blind=_flags)
    [education] = _by_section(chunks)["education"]
    assert "2018" not in education.text
    assert "2018" not in education.label
    assert education.text.startswith("BSc Computing, Ashgrove University.")
    assert "honours" in education.text


def test_scoring_passages_keep_the_dates_of_employment() -> None:
    chunks = build_chunks(BLIND_PROFILE, RAW_TEXT, blind=_flags)
    assert "(2019 - 2023)" in _by_section(chunks)["experience"][0].text


def test_scoring_passages_leave_out_the_sentences_the_check_flags() -> None:
    chunks = build_chunks(BLIND_PROFILE, RAW_TEXT, blind=_flags)
    [experience] = _by_section(chunks)["experience"]
    assert (
        experience.text
        == "Backend Engineer, Finch Pay (2019 - 2023). Built card-payment services in Go."
    )


def test_without_the_scoring_option_the_search_chunks_are_unchanged() -> None:
    chunks = build_chunks(BLIND_PROFILE, RAW_TEXT, summary="A backend engineer.")
    sections = _by_section(chunks)
    assert "Married with two cats." in sections["experience"][0].text
    assert "2018" in sections["education"][0].text
    assert "summary" in sections


def test_the_scoring_skills_passage_is_the_resumes_own_lines_naming_a_skill() -> None:
    """The profile's skill list is the extraction's (reordered, with skills found elsewhere), so
    a quote of it is rarely in the resume: scoring gets the resume's own lines that name a skill
    or certification instead (spec EPIC-07 §17), less those already in an earlier passage, with
    no contact details or years, each ending as a sentence."""
    chunks = build_chunks(BLIND_PROFILE, RAW_TEXT + "Python and SQL, MSc 2016\n", blind=_flags)
    [skills] = _by_section(chunks)["skills"]
    assert skills.label == "Skills"
    assert skills.text.split("\n") == [
        "Built card-payment services in Go and C++.",
        "Ledger: a double-entry ledger for small shops (Node.js, PostgreSQL).",
        "Skills: Python, C++, Go, Node.js.",
        "AWS Certified Developer.",
        "Python and SQL, MSc.",
    ]
    assert skills.verbatim


def test_without_resume_lines_naming_a_skill_the_scoring_skills_passage_is_the_list() -> None:
    chunks = build_chunks(BLIND_PROFILE, "Tamsin Okonkwo\nNothing else here", blind=_flags)
    [skills] = _by_section(chunks)["skills"]
    assert skills.text.startswith("Skills: Python, C++, Go, Node.js.")


def test_a_line_repeated_in_the_resume_is_one_line_of_the_skills_passage() -> None:
    chunks = build_chunks(
        BLIND_PROFILE, RAW_TEXT + "Skills: Python, C++, Go, Node.js\n", blind=_flags
    )
    [skills] = _by_section(chunks)["skills"]
    assert skills.text.split("\n").count("Skills: Python, C++, Go, Node.js.") == 1


def test_a_dated_line_already_in_an_experience_passage_is_not_given_again() -> None:
    """A resume line naming a skill is compared with the earlier passages without its years on
    both sides: the experience passage keeps its dates, so a dated job line was given twice, the
    second time in the skills passage as "(to )" (found by the scoring eval, E7-09)."""
    raw = (
        "Tamsin Okonkwo\nBackend Engineer, Shopnest (2014 to 2025): built shop services with Go.\n"
    )
    profile = PersonProfile(
        name="Tamsin Okonkwo",
        skills=["Go"],
        work_experience=[
            {
                "title": "Backend Engineer",
                "company": "Shopnest",
                "duration": "2014 to 2025",
                "description": "built shop services with Go.",
            }
        ],
    )
    chunks = build_chunks(profile, raw, blind=_flags)
    assert [c.text for c in chunks if "Shopnest" in c.text] == [
        "Backend Engineer, Shopnest (2014 to 2025). built shop services with Go."
    ]
