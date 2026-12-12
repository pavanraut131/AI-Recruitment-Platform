"""``talent.text.normalise_terms``: the one map documents and queries share (spec EPIC-06-08 §6.3).

The database side ("C++" finds C++ and not C, through the generated ``tsv`` and
``websearch_to_tsquery``) is in ``tests/talent/test_profile_chunks.py``.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.modules.talent.text import TERM_MAP, normalise_skill, normalise_terms


@pytest.mark.parametrize(
    ("term", "word"),
    [
        ("C++", "cplusplus"),
        ("c#", "csharp"),
        ("F#", "fsharp"),
        (".NET", "dotnet"),
        ("Node.js", "nodejs"),
        ("next.js", "nextjs"),
        ("Vue.js", "vuejs"),
        ("CI/CD", "cicd"),
        ("K8s", "kubernetes"),
    ],
)
def test_each_term_becomes_one_word_in_any_case(term: str, word: str) -> None:
    assert normalise_terms(term) == word
    assert normalise_terms(term.upper()) == word
    assert (
        normalise_terms(f"Built it in {term}, then shipped.")
        == f"Built it in {word}, then shipped."
    )
    assert normalise_terms(f"({term})") == f"({word})"
    assert normalise_terms(f"Used {term}.") == f"Used {word}."


def test_the_map_is_the_specs() -> None:
    assert TERM_MAP == {
        "c++": "cplusplus",
        "c#": "csharp",
        "f#": "fsharp",
        ".net": "dotnet",
        "node.js": "nodejs",
        "next.js": "nextjs",
        "vue.js": "vuejs",
        "ci/cd": "cicd",
        "k8s": "kubernetes",
    }


def test_the_ts_debug_string() -> None:
    text = "C++ C# Node.js .NET CI/CD Go"
    assert normalise_terms(text) == "cplusplus csharp nodejs dotnet cicd Go"
    assert normalise_terms(text, skill=True) == "cplusplus csharp nodejs dotnet cicd golang"


@pytest.mark.parametrize(
    "text",
    [
        "C",  # the language C is not C++
        "Objective-C",
        "ASP.NET Core",  # ".NET" inside a longer name
        "Node.json files",
        "abc++",
        "CI/CD/CT",
        "the C++17 standard",  # a term followed by a word character is left alone
        "k8ss",
    ],
)
def test_terms_inside_longer_words_are_left_alone(text: str) -> None:
    assert normalise_terms(text) == text


def test_go_becomes_golang_only_as_a_skill() -> None:
    assert normalise_terms("Ready to go live with Go services") == (
        "Ready to go live with Go services"
    )
    assert normalise_terms("Go", skill=True) == "golang"
    assert normalise_terms("go", skill=True) == "golang"
    assert normalise_terms("Golang", skill=True) == "Golang"
    assert normalise_terms("Google", skill=True) == "Google"
    assert normalise_terms("Go-kit", skill=True) == "golang-kit"  # "-" is not a word character


def test_normalise_skill_is_one_lowercase_term() -> None:
    assert normalise_skill(" C++ ") == "cplusplus"
    assert normalise_skill("Go") == "golang"
    assert normalise_skill("Machine   Learning") == "machine learning"
    assert normalise_skill("PostgreSQL") == "postgresql"


@given(st.text(alphabet="cCgGoO+#./ dDnNeEtTjJsSiIkK8 ,.()-", max_size=60), st.booleans())
def test_normalising_is_idempotent(text: str, skill: bool) -> None:
    once = normalise_terms(text, skill=skill)
    assert normalise_terms(once, skill=skill) == once
