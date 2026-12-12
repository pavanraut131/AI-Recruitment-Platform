"""Technology terms that Postgres's text-search parser would break (spec EPIC-06-08 §6.3).

Postgres's default parser treats ``+`` and ``#`` as blanks, so "C++" and "C#" both become the
lexeme ``c``; ".NET" becomes ``net``; "Node.js" parses as a host name and "CI/CD" as a file path.
A synonym dictionary cannot help: dictionaries only see tokens after the parser has split them.
So the application rewrites these terms **before** ``to_tsvector`` (a chunk's ``search_text``
and ``terms``) and **before** ``websearch_to_tsquery`` (a search query), with the one map below
that both sides use: a term only ever meets its own spelling.

Pure functions, no I/O. The ``ts_debug`` output before and after is recorded in the E6-02 pull
request; ``tests/talent/test_profile_chunks.py`` proves on a real database that "C++" finds C++
and not C.
"""

from __future__ import annotations

import re
from typing import Final

# term -> the single word it becomes. Case-insensitive; matched as a whole term (not inside a
# longer word: "ASP.NET" keeps its ".NET", "Objective-C" has no "++").
TERM_MAP: Final[dict[str, str]] = {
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

# "Go" the language, only where the text is a skill (an item of a skills or technologies list):
# in prose "go" is usually the verb, and "golang" must never meet "going" or "go-live".
SKILL_ONLY_MAP: Final[dict[str, str]] = {"go": "golang"}

# A term starts where no word character, "+", "#", "." or "/" is just before it, and ends where
# none follows (a sentence's full stop or a comma after it is fine: "C++, Go." or "uses C#.").
_BEFORE: Final = r"(?<![\w+#./])"
_AFTER: Final = r"(?![\w+#/]|\.\w)"


def _pattern(terms: dict[str, str]) -> re.Pattern[str]:
    # Longest first, so a longer term is never cut short by a shorter one.
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    return re.compile(rf"{_BEFORE}(?:{alternatives}){_AFTER}", re.IGNORECASE)


_SKILL_MAP: Final = {**TERM_MAP, **SKILL_ONLY_MAP}
_TERMS: Final = _pattern(TERM_MAP)
_SKILL_TERMS: Final = _pattern(_SKILL_MAP)


def normalise_terms(text: str, *, skill: bool = False) -> str:
    """``text`` with every term of :data:`TERM_MAP` replaced by its single-word form.

    ``skill=True`` when ``text`` is a skill or technology name (an item of a list, or a query
    for one): then the skill "Go" becomes ``golang`` too. Everything else is left as it is
    (case included: ``to_tsvector`` lowercases). Idempotent.
    """
    if skill:
        return _SKILL_TERMS.sub(lambda m: _SKILL_MAP[m[0].lower()], text)
    return _TERMS.sub(lambda m: TERM_MAP[m[0].lower()], text)


def normalise_skill(skill: str) -> str:
    """One skill or technology name as a single lowercase term for the ``simple`` text-search
    configuration: normalised (:func:`normalise_terms` with ``skill=True``), lowercased, and its
    remaining spaces kept (``"Machine Learning"`` -> ``"machine learning"``: two lexemes)."""
    return " ".join(normalise_terms(skill.strip(), skill=True).lower().split())
