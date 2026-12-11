"""Home v2's pure pieces (H1): a review item's one-line reason and a candidate's current role."""

from __future__ import annotations

from typing import Any

import pytest

from app.modules.hiring.schemas_v2 import SUMMARY_MAX
from app.modules.hiring.service import one_line
from app.modules.talent.service import current_role


@pytest.mark.parametrize(
    ("strengths", "summary", "expected"),
    [
        (
            ["Go and Kubernetes in production", "Led a team"],
            "Ignored.",
            "Go and Kubernetes in production",
        ),
        (["", "  ", "Kafka at scale"], None, "Kafka at scale"),  # the first non-empty one
        ([], "Seven years of Java. Then Kotlin.", "Seven years of Java."),
        (None, "Wrote a compiler! Also a kernel.", "Wrote a compiler!"),
        ([], "No full stop at all", "No full stop at all"),
        ([], "Version 2.5 of the API. Next.", "Version 2.5 of the API."),  # no break inside 2.5
        (["  Spaces \n and\tnewlines  "], None, "Spaces and newlines"),
        ([], "   ", None),
        ([], None, None),
        (None, None, None),
    ],
)
def test_one_line_is_the_first_strength_else_the_summarys_first_sentence(
    strengths: list[str] | None, summary: str | None, expected: str | None
) -> None:
    assert one_line(strengths, summary) == expected


def test_one_line_is_shortened_on_a_word_with_an_ellipsis() -> None:
    long = "word " * 60
    line = one_line([long], None)
    assert line is not None
    assert len(line) <= SUMMARY_MAX
    assert line.endswith("word…")
    exact = "x" * SUMMARY_MAX
    assert one_line([exact], None) == exact  # at the limit: unchanged
    one_word = "y" * (SUMMARY_MAX + 5)
    assert one_line([one_word], None) == "y" * (SUMMARY_MAX - 1) + "…"


@pytest.mark.parametrize(
    ("work_experience", "expected"),
    [
        ([{"role": "Backend lead", "company": "Finch Pay"}], "Backend lead at Finch Pay"),
        ([{"title": "Data engineer", "company": "Velmora"}], "Data engineer at Velmora"),
        ([{"role": "SRE", "company": ""}], "SRE"),  # the fake provider's entries
        ([{"role": "SRE"}, {"role": "Older job", "company": "X"}], "SRE"),  # the first entry
        ([{"company": "Nobody's"}], None),
        ([{"role": "  "}], None),
        (["not an object"], None),
        ([], None),
        (None, None),
    ],
)
def test_current_role(work_experience: list[Any] | None, expected: str | None) -> None:
    assert current_role(work_experience) == expected
