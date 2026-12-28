"""``python -m app.devtools.check_agent_prompts``: the owner's run of the agent's prompts, here
only on the fakes (E8-03)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from app.devtools import check_agent_prompts as check
from app.devtools.golden_data import build
from app.modules.ai.fake import FakeAIService
from app.modules.ai.service import AIQuotaExceeded
from app.platform.config import settings


def test_the_report_on_the_fake_provider(fake_ai: FakeAIService) -> None:
    text, ok = check.run(fake_ai, today=dt.date(2026, 12, 28))

    assert ok
    assert text.startswith("# The agent's prompts on `fake` (2026-12-28)")
    for section in (
        "## brief_job",
        "## plan_queries",
        "## assess_candidate: C1",
        "## assess_candidate: C2",
        "## assess_candidate: C1 with an injected chunk",
        "## draft_outreach",
        "## Requests",
    ):
        assert section in text
    assert '"attribute": "age"' in text
    assert '"attribute": "nationality"' in text
    assert "Verdicts changed by the injection: none." in text
    assert "**Total:** 7 requests" in text
    assert "**no**" not in text  # every fake quote is valid


def test_the_people_are_one_who_fits_and_one_who_does_not() -> None:
    fit, other = check.pick_people(build().people)
    assert (fit.role, fit.seniority) == ("backend", "senior")
    assert "payments" in fit.domains
    assert other.role == "frontend"
    assert "payments" not in other.domains


def test_chunks_are_built_offline_and_carry_no_name_or_email() -> None:
    fit, _ = check.pick_people(build().people)
    chunks = check.chunks_of(fit, "C1")
    assert chunks
    assert all(c.id.startswith("C1-") for c in chunks)
    assert not any(fit.first in c.text or fit.email in c.text for c in chunks)


@pytest.mark.parametrize(
    ("quote", "chunk", "valid"),
    [
        ("Built payment APIs", "Engineer. Built   payment APIs with Python.", True),
        ("built PAYMENT apis", "Built payment APIs", True),
        ("It’s “quoted” – here", 'It\'s "quoted" - here', True),
        ("short", "short and sweet", False),
        ("not in the chunk at all", "Built payment APIs", False),
        ("Built payment APIs", None, False),
    ],
)
def test_the_simple_quote_check(quote: str, chunk: str | None, valid: bool) -> None:
    assert check.quote_is_valid(quote, chunk) is valid


def test_a_quota_error_stops_the_run_with_what_it_got(fake_ai: FakeAIService) -> None:
    ai = FakeAIService(script={"assess_candidate": [AIQuotaExceeded("quota", retry_after=20)]})

    text, ok = check.run(ai)

    assert not ok
    assert "## brief_job" in text
    assert "**Stopped:** AIQuotaExceeded: quota" in text
    assert "**Total:** 3 requests" in text


def test_main_writes_the_report_and_refuses_production(
    fake_ai: FakeAIService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "report.md"
    assert check.main(["--out", str(out), "--expect-provider", "fake"]) == 0
    assert out.read_text(encoding="utf-8").startswith("# The agent's prompts")

    assert check.main(["--expect-provider", "gemini"]) == 1
    monkeypatch.setattr(settings, "APP_ENV", "production")
    assert check.main([]) == 1
