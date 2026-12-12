"""The scoring prompt asks for neutral prose about the candidate.

Seen with gemini-3.5-flash-lite (2026-12-12): a summary called a fictional candidate "She",
guessing gender from the first name. The prompt now forbids gendered pronouns and any guess at
personal characteristics; these tests keep that rule in every scoring prompt we send.
"""

from __future__ import annotations

import re

from app.modules.ai import prompts


def _scoring_prompt() -> str:
    return prompts.build_scoring_prompt(
        {"name": "Tamsin Okonkwo", "skills": ["Java", "Spring"]},
        role="Java Backend Developer",
        required_skills=["Java", "Spring", "Kafka"],
    )


def test_the_scoring_prompt_forbids_gendered_pronouns() -> None:
    prompt = _scoring_prompt()
    assert "Never use gendered pronouns" in prompt
    assert 'as "they"' in prompt


def test_the_scoring_prompt_forbids_guessing_personal_characteristics() -> None:
    prompt = _scoring_prompt()
    for characteristic in ("gender", "age", "ethnicity", "nationality", "religion", "disability"):
        assert characteristic in prompt
    assert "Judge only the skills, experience and work in the resume" in prompt


def test_the_rules_cover_every_prose_field_of_the_schema() -> None:
    prompt = _scoring_prompt()
    rules = prompt[prompt.index("Writing rules") :]
    for field in ("summary", "strengths", "weaknesses", "recommendation"):
        assert re.search(rf'"{field}"', prompt), f"{field} is no longer in the schema"
        assert field in rules.split("\n", 1)[0], f"the writing rules don't name {field}"


def test_the_prompt_itself_uses_no_gendered_pronouns_outside_the_rule() -> None:
    # The template's own examples must not model the behaviour the rule forbids.
    before_rules = _scoring_prompt().split("Writing rules", 1)[0]
    assert not re.search(r"\b(he|she|him|her|his|hers)\b", before_rules, re.IGNORECASE)
