"""``python -m app.modules.ai.check``: the owner's smoke test, here only on the fakes."""

from __future__ import annotations

import pytest

from app.modules.ai import check
from app.modules.ai.fake import FakeAIService
from app.platform.config import settings
from tests.fakes import FakeGemini, quota_error


def test_check_on_the_fake_provider(
    fake_ai: FakeAIService, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main() == 0

    out = capsys.readouterr().out
    assert "AI_PROVIDER=fake" in out
    assert "embedding: OK fake-hash@768, 768 dimensions, norm 1.0000" in out
    assert "generation: OK {'role_title': 'Senior Backend Engineer'" in out


def test_check_makes_one_embedding_and_one_generation_call_and_shows_the_usage(
    fake_gemini: FakeGemini, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gemini.respond_with('{"role_title": "Backend Engineer", "skills": ["Python"]}')

    assert check.main() == 0

    assert len(fake_gemini.embed_calls) == 1
    assert len(fake_gemini.calls) == 1
    out = capsys.readouterr().out
    assert f"GEMINI_MODEL={settings.GEMINI_MODEL}" in out
    assert "embedding: OK gemini-embedding-2@768, 768 dimensions, norm 1.0000" in out
    assert (
        "model=gemini-embedding-2 calls=1 input_tokens=0 output_tokens=0 embedding_tokens=5" in out
    )
    assert "generation: OK" in out
    assert "input_tokens=11 output_tokens=10" in out
    assert str(settings.GEMINI_API_KEY) not in out


def test_check_reports_a_failure(
    fake_gemini: FakeGemini, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_gemini.respond_with(quota_error())

    assert check.main() == 1

    out = capsys.readouterr().out
    assert "embedding: OK" in out
    assert "generation: FAILED AIQuotaExceeded" in out
