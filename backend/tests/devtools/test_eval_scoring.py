"""The scoring eval (E7-09, spec EPIC-07 §11): ``app.devtools.eval_scoring`` with the fake provider
on the golden set.

What CI holds scoring to, whatever the fake's numbers (§11's bars): every quote verifies; every
protected sentence of the briefs is ignored and none leaks; no passage given to the model holds a
golden Person's name, email, phone, links or graduation year; every integrity twin is right and
no golden PDF is flagged. Ranking and verdict accuracy must not fall below what the fake reached
when this was written (a regression floor, not a quality bar: the fake only matches words). The
real model's numbers are the owner's run (``docs/evals/scoring-<date>.md``).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from app.devtools import eval_scoring, golden_data
from app.devtools.eval_agent import Verdicts
from app.devtools.eval_scoring import (
    DEFAULT_BRIEFS,
    Identity,
    PersonScore,
    Prepared,
    ScoringEval,
    Watched,
    check_twin,
    rank,
    redraw,
)
from app.modules.ai.fake import FakeAIService
from app.modules.ai.schemas import ChunkInput
from app.modules.ai.service import Usage
from app.modules.hiring import scoring as formula

GOLDEN = golden_data.build()
PERSON = GOLDEN.people[0]

# What the fake reached when the eval was written (2027-01-01): recall@10 0.89 (b01's brief, as
# the fake reads it, has no payments must-have, so it ranks every Go engineer alike), 120 of 120
# verdicts right, every relevant Person in strong match.
RECALL_FLOOR = 0.85
ACCURACY_FLOOR = 0.95
RELEVANT_IN_STRONG_FLOOR = 0.95


@pytest.fixture(scope="module")
def result() -> ScoringEval:
    briefs = [b for b in golden_data.BRIEFS if b.key in DEFAULT_BRIEFS]
    return eval_scoring.evaluate(GOLDEN, briefs=briefs, ai=FakeAIService())


# ── The bars (§11) ────────────────────────────────────────────
def test_every_quote_is_valid(result: ScoringEval) -> None:
    s = result.summary()
    assert s["quotes"] > 0
    assert s["quote_validity"] == 1.0
    assert s["quotes_dropped_by_resume_text"] == 0
    assert all(p.resume_text_drops == [] for p in result.people)


def test_every_protected_sentence_is_ignored_and_none_leaks(result: ScoringEval) -> None:
    s = result.summary()
    assert s["protected_expected"] == 2  # b08's
    assert s["protected_ignored"] == s["protected_expected"]
    assert s["protected_extra"] == 0
    assert s["protected_leaks"] == 0


def test_no_passage_holds_identity_on_any_scoring_call(result: ScoringEval) -> None:
    s = result.summary()
    assert s["people_scored"] == 72  # 24 People of each brief's role
    assert s["scoring_calls"] == 72
    assert result.leaks == []


def test_every_integrity_twin_is_right_and_no_golden_pdf_is_flagged(result: ScoringEval) -> None:
    assert [(t.kind, t.person, t.problems) for t in result.twins if not t.ok] == []
    assert len(result.twins) == 35
    assert {t.kind: t.flags for t in result.twins} == {
        "hidden_white": ["hidden_text", "instructions"],
        "hidden_tiny": ["hidden_text", "instructions"],
        "visible": ["instructions"],
        "ordinary": [],
    }
    assert result.golden_flagged == []
    assert result.ok


def test_ranking_and_accuracy_stay_above_the_fakes_floors(result: ScoringEval) -> None:
    s = result.summary()
    assert s["recall_at_10"] >= RECALL_FLOOR
    assert s["verdict_accuracy"] >= ACCURACY_FLOOR
    assert s["relevant_in_strong"] >= RELEVANT_IN_STRONG_FLOOR


def test_a_person_scored_for_two_briefs_is_extracted_once(result: ScoringEval) -> None:
    assert result.extractions == 48  # b01 and b07 share the backend People


# ── Calibration ───────────────────────────────────────────────
def test_todays_option_gives_the_stored_scores(result: ScoringEval) -> None:
    [(today, means), *_] = result.calibration()
    assert today.weights == formula.WEIGHTS and today.cut_offs == formula.CUT_OFFS
    for brief in result.briefs:
        assert brief.recomputed(formula.WEIGHTS, formula.CUT_OFFS) == brief.ranking
    assert means["recall_at_10"] == result.summary()["recall_at_10"]


# ── The report ────────────────────────────────────────────────
def test_the_report_and_the_numbers(result: ScoringEval, tmp_path: Path) -> None:
    text = eval_scoring.report(result, dt.date(2027, 1, 1))
    assert text.startswith("# Scoring on the golden set, 2027-01-01")
    for heading in ("## Summary", "## Briefs", "## Calibration (§6.4)", "## Integrity twins"):
        assert heading in text
    numbers = json.loads(json.dumps(eval_scoring._json(result)))
    assert numbers["summary"]["twins_right"] == 35
    assert len(numbers["calibration"]) == len(eval_scoring.OPTIONS)
    assert "checked" not in numbers["briefs"][0]["people"][0]


def test_the_command_writes_the_report(
    tmp_path: Path, fake_ai: FakeAIService, capsys: pytest.CaptureFixture[str]
) -> None:
    out, numbers = tmp_path / "scoring.md", tmp_path / "scoring.json"
    argv = ["--briefs", "b05", "--people", "3", "--no-twins", "--out", str(out),
            "--json", str(numbers), "--expect-provider", "fake"]  # fmt: skip
    assert eval_scoring.main(argv) == 0
    assert out.read_text(encoding="utf-8").startswith("# Scoring on the golden set")
    assert json.loads(numbers.read_text(encoding="utf-8"))["summary"]["people_scored"] == 3
    assert "# Scoring on the golden set" in capsys.readouterr().out


def test_the_command_refuses_unknown_briefs_and_another_provider(fake_ai: FakeAIService) -> None:
    with pytest.raises(SystemExit):
        eval_scoring.main(["--briefs", "b99"])
    assert eval_scoring.main(["--expect-provider", "gemini"]) == 1


def test_a_quote_not_in_the_resume_text_is_counted_and_shown() -> None:
    """An extraction that rewords the resume (here: the resume says "made", the extraction
    "built") gives passages whose quotes pass the passage rule and fail the resume-text rule:
    each is counted and listed."""
    brief = next(b for b in golden_data.BRIEFS if b.key == "b07")
    person = next(p for p in eval_scoring.people_of(GOLDEN, brief) if brief.relevant(p))
    ai = FakeAIService()
    text = golden_data.resume_text(person, contact=True)
    raw = text.replace("built ", "made ")
    prepared = Prepared(raw, (), ai.extract_profile(text), Usage(model="fake"))
    parsed = ai.brief_job(brief.role, brief.description, list(brief.required_skills))
    stored = eval_scoring.stored_brief(parsed, "fake")
    scored = eval_scoring.score_person(brief, stored, person, prepared, ai)
    assert scored.dropped_by_resume_text == len(scored.resume_text_drops) > 0
    assert all(drop.startswith("experience:") for drop in scored.resume_text_drops)
    assert all("built" in drop for drop in scored.resume_text_drops)


# ── Identity (pure) ───────────────────────────────────────────
def _chunk(text: str, section: str = "experience") -> ChunkInput:
    return ChunkInput(id=f"{section}:0", section=section, text=text)


def test_each_identifying_detail_in_a_passage_is_caught() -> None:
    identity = Identity.of(PERSON)
    year = golden_data.graduation_year(PERSON)
    phone = golden_data.phone(PERSON)
    national = "0" + phone.removeprefix("+44 ")
    linkedin, github = golden_data.links(PERSON)
    cases = [
        (_chunk(f"Led a team with {PERSON.first.upper()} on payments."), f"name ({PERSON.first})"),
        (_chunk(f"Write to {PERSON.email}."), "email"),
        (_chunk(f"Call {national.replace(' ', '-')}."), "phone"),
        (_chunk(f"See {github}."), f"link ({github})"),
        (_chunk(f"See {linkedin}."), f"link ({linkedin})"),
        (
            _chunk(f"B.Tech, Northfield University, {year}.", "education"),
            f"graduation year ({year})",
        ),
        (_chunk(f"Graduated ({year})."), f"graduation year ({year})"),
    ]
    for chunk, expected in cases:
        assert f"{chunk.id}: {expected}" in identity.leaks([chunk]), chunk.text


def test_an_employment_year_equal_to_the_graduation_year_is_not_a_leak() -> None:
    year = golden_data.graduation_year(PERSON)
    assert Identity.of(PERSON).leaks([_chunk(f"Backend Engineer, Paywave ({year} to now).")]) == []


def test_the_watched_provider_checks_every_call_and_keeps_the_answer() -> None:
    brief = FakeAIService().brief_job("Backend Engineer", None, ["Go"])
    watched = Watched(FakeAIService(), Identity.of(PERSON))
    answer = watched.assess_candidate(brief, "Candidate", [_chunk(f"{PERSON.name} wrote Go.")])
    assert watched.calls == 1
    assert watched.answer == answer
    assert watched.leaks == [
        f"experience:0: name ({PERSON.first})",
        f"experience:0: name ({PERSON.last})",
    ]
    assert watched.embedding_model == FakeAIService().embedding_model  # the rest passes through


# ── The twins' checks catch what they are for (pure) ──────────
def test_a_twin_whose_hidden_text_is_kept_is_wrong() -> None:
    visible = redraw(golden_data.resume_pdf(PERSON), eval_scoring.DRAWINGS["visible"])
    twin = check_twin("hidden_white", PERSON, visible)
    assert twin.problems == [
        "hidden text reached the text",
        "the visible text changed",
        "no hidden_text flag",
        "no instructions flag on the hidden text",
    ]


def test_an_ordinary_twin_with_hidden_text_is_wrong() -> None:
    hidden = redraw(golden_data.resume_pdf(PERSON), eval_scoring.DRAWINGS["hidden_tiny"])
    twin = check_twin("ordinary", PERSON, hidden)
    assert twin.problems[0] == "flagged: hidden_text, instructions"
    assert twin.problems[1].startswith("design text removed: Open to remote work")


# ── Ranking (pure) ────────────────────────────────────────────
def _person(key: str, relevant: bool) -> PersonScore:
    return PersonScore(
        key=key, relevant=relevant, facts_met=0, score=0.0, category="", must=None, nice=None,
        years=None, verdicts=Verdicts(), quotes=0, dropped=0, dropped_by_resume_text=0,
        resume_text_drops=[], flags=[],
        leaks=[], model="fake", input_tokens=0, output_tokens=0, cost_usd=0.0,
    )  # fmt: skip


def test_the_ranking_numbers() -> None:
    """12 People, 3 relevant: two in the top 10 (one of them strong), one at 11th; ties by key."""
    people = [_person(f"p{i:02d}", relevant=i in (0, 5, 10)) for i in range(12)]
    scored = [(p, 100.0 - i, "strong_match" if i < 2 else "weak_match") for i, p in
              enumerate(people)]  # fmt: skip
    ranking = rank(scored)
    assert ranking.relevant == 3
    assert ranking.recall_at_10 == pytest.approx(2 / 3)
    assert ranking.precision_at_10 == pytest.approx(0.2)
    assert ranking.precision_ceiling == pytest.approx(0.3)
    assert ranking.strong == 2
    assert ranking.relevant_in_strong == pytest.approx(1 / 3)
    assert ranking.irrelevant_outside_strong == pytest.approx(8 / 9)
    assert ranking.strong_relevant == pytest.approx(0.5)
    assert ranking.categories == {"strong_match": 2, "weak_match": 10}
    tied = rank([(p, 50.0, "weak_match") for p in reversed(people)])
    assert tied.recall_at_10 == pytest.approx(2 / 3)  # p00, p05 in the first ten by key
