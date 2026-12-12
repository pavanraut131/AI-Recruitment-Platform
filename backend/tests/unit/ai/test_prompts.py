"""Every prompt that asks for prose about a candidate asks for neutral prose.

Seen with gemini-3.5-flash-lite (2026-12-12): a summary called a fictional candidate "She",
guessing gender from the first name. The scoring prompt forbids gendered pronouns and any guess
at personal characteristics; since E6-02 the extraction prompt asks for a summary too, under the
same rules (one shared text, ``prompts.NEUTRAL_WRITING_RULES``). These tests keep the rules in
every such prompt we send.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest

from app.modules.ai import prompts


def _scoring_prompt() -> str:
    return prompts.build_scoring_prompt(
        {"name": "Tamsin Okonkwo", "skills": ["Java", "Spring"]},
        role="Java Backend Developer",
        required_skills=["Java", "Spring", "Kafka"],
    )


def _extraction_prompt() -> str:
    return prompts.build_extraction_prompt("Tamsin Okonkwo\nJava developer, 6 years\nSUMMARY\n...")


# (prompt, the prose fields of its schema that the writing rules must name)
PROMPTS: dict[str, tuple[Callable[[], str], tuple[str, ...]]] = {
    "scoring": (_scoring_prompt, ("summary", "strengths", "weaknesses", "recommendation")),
    "extraction": (_extraction_prompt, ("summary",)),
}
each_prompt = pytest.mark.parametrize("name", sorted(PROMPTS))


@each_prompt
def test_the_prompt_carries_the_shared_rules_verbatim(name: str) -> None:
    build, _ = PROMPTS[name]
    assert prompts.NEUTRAL_WRITING_RULES in build()


@each_prompt
def test_the_prompt_forbids_gendered_pronouns(name: str) -> None:
    prompt = PROMPTS[name][0]()
    assert "Never use gendered pronouns" in prompt
    assert 'as "they"' in prompt


@each_prompt
def test_the_prompt_forbids_guessing_personal_characteristics(name: str) -> None:
    prompt = PROMPTS[name][0]()
    for characteristic in ("gender", "age", "ethnicity", "nationality", "religion", "disability"):
        assert characteristic in prompt
    assert "Judge only the skills, experience and work in the resume" in prompt


@each_prompt
def test_the_rules_cover_every_prose_field_of_the_schema(name: str) -> None:
    build, fields = PROMPTS[name]
    prompt = build()
    rules = prompt[prompt.index("Writing rules") :]
    for field in fields:
        assert re.search(rf'"{field}"', prompt), f"{field} is no longer in the schema"
        assert field in rules.split("\n", 1)[0], f"the writing rules don't name {field}"


@each_prompt
def test_the_prompt_itself_uses_no_gendered_pronouns_outside_the_rule(name: str) -> None:
    # The template's own examples must not model the behaviour the rule forbids.
    before_rules = PROMPTS[name][0]().split("Writing rules", 1)[0]
    assert not re.search(r"\b(he|she|him|her|his|hers)\b", before_rules, re.IGNORECASE)


def test_the_extraction_summary_leaves_out_the_name_and_contacts() -> None:
    # The summary becomes a search chunk (spec EPIC-06-08 §6.1), which never names the person:
    # unlike the scoring prose, it may not refer to the candidate by name.
    prompt = _extraction_prompt()
    rules = prompt[prompt.index("Writing rules") :]
    assert "Never write their name, email, phone" in rules
    assert "by name" not in rules


def test_the_extraction_summary_is_never_invented() -> None:
    prompt = _extraction_prompt()
    assert '"summary": "string or null"' in prompt
    assert "null if the resume has no such section" in prompt
