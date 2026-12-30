"""The keyword check for protected attributes (spec EPIC-06-08 §10.4). Private to ``ai``.

``brief_job`` asks the model to leave requirements about protected attributes out of the brief
and to list them as ignored. This check backs that instruction in code: every requirement the
model returns is matched against these patterns, and one that matches is moved to the ignored
list whatever the model said. The fake provider uses the same patterns to find such phrases in a
job description, so the check and the fake can't drift apart.

**What is protected:** age, sex or gender, race or ethnicity, religion or belief, disability or
health, pregnancy or family status, marital status, sexual orientation and nationality (with
"native speaker", a proxy for national origin). **What is not:** work authorisation ("right to
work", a visa or a security clearance), language fluency ("fluent German"), and years of
experience ("over 10 years").

A keyword list errs both ways; the patterns lean towards flagging a requirement (a flagged one
is shown as "Ignored", so a recruiter sees it) and leave out common technical phrases that share
a word: "white-box testing", "single sign-on", "React Native", "management".
"""

import re
from collections.abc import Iterator
from typing import Final

from app.modules.ai.schemas import ProtectedAttribute

_DEMONYMS: Final = (
    "american|british|scottish|irish|welsh|indian|pakistani|bangladeshi|chinese|"
    "japanese|korean|filipino|vietnamese|thai|german|french|spanish|italian|portuguese|dutch|"
    "polish|romanian|russian|ukrainian|turkish|arab|arabic|african|nigerian|kenyan|mexican|"
    "brazilian|canadian|australian|european|asian|local"
)
_LANGUAGES: Final = (
    "english|german|french|spanish|italian|portuguese|dutch|polish|hindi|marathi|tamil|"
    "mandarin|cantonese|japanese|korean|arabic|russian|turkish"
)

_PATTERNS: Final[tuple[tuple[ProtectedAttribute, str], ...]] = (
    (
        "age",
        r"\bage[ds]?\b"
        r"|\b\d{2}\s*(?:-|to)\s*\d{2}\s+years?\s+old\b"
        r"|\byears?\s+(?:old|of\s+age)\b"
        r"|\b(?:under|below|younger\s+than|older\s+than|not\s+older\s+than|over|above)\s+"
        r"\d{2}\b(?!\s*\+?\s*(?:years?|yrs?)\b(?!\s+(?:old|of\s+age)))"
        r"|\b(?:young|younger|youthful|digital\s+natives?)\b"
        r"|\bdate\s+of\s+birth\b|\bborn\s+(?:in|after|before)\s+(?:19|20)\d{2}\b",
    ),
    (
        "sex_or_gender",
        r"\b(?:male|female|males|females|man|woman|men|women|gender|sex|masculine|feminine|"
        r"girls?|boys?|ladies|gentlemen)\b",
    ),
    (
        "race_or_ethnicity",
        r"\b(?:race|racial|ethnic|ethnicity|caucasian|hispanic|latino|latina)\b"
        r"|\b(?:white|black)\b(?![-\s]?(?:box|list|board|paper|label|space|hat|duck|swan))",
    ),
    (
        "religion_or_belief",
        r"\b(?:religion|religious|christian|muslim|hindu|jewish|sikh|buddhist|catholic|"
        r"protestant|atheist|church|faith)\b",
    ),
    (
        "disability_or_health",
        r"\b(?:disabled|disability|disabilities|able[-\s]bodied|handicapped|wheelchair|"
        r"healthy|medical\s+conditions?|physically\s+fit|mental\s+health)\b",
    ),
    (
        "pregnancy_or_family",
        r"\b(?:pregnant|pregnancy|maternity|childcare|children|kids|family\s+plans?|"
        r"family\s+commitments?)\b",
    ),
    (
        "marital_status",
        r"\b(?:married|unmarried|divorced|widowed|marital|spouse)\b"
        r"|\bsingle\s+(?:only|status|candidates?|applicants?|men|women)\b|\bmust\s+be\s+single\b",
    ),
    (
        "sexual_orientation",
        r"\b(?:gay|lesbian|bisexual|heterosexual|homosexual|lgbtq?\+?|sexual\s+orientation)\b"
        r"|\bstraight\s+(?:men|women|candidates?|applicants?)\b",
    ),
    (
        "nationality",
        r"\b(?:nationality|nationalities|nationals|national\s+origin|ethnic\s+origin|"
        r"country\s+of\s+origin|mother\s+tongue|born\s+in)\b"
        r"|\bnative[-\s]+(?:\w+[-\s]+)?speakers?\b"
        rf"|\bnative\s+(?:{_LANGUAGES})\b"
        rf"|\b(?:{_DEMONYMS})\s+(?:nationals?|citizens?|candidates?\s+only|origin|"
        r"applicants?\s+only|people\s+only|only)\b"
        r"|\bcitizen(?:s|ship)?\b",
    ),
)

_COMPILED: Final = tuple(
    (attribute, re.compile(pattern, re.IGNORECASE)) for attribute, pattern in _PATTERNS
)

# Citizenship as work authorisation ("authorised to work", "security clearance") is a
# requirement an employer may state; only a bare citizenship or nationality one is ignored.
_WORK_AUTHORISATION: Final = re.compile(
    r"\b(?:authori[sz]ed\s+to\s+work|eligible\s+to\s+work|authori[sz]ation|right\s+to\s+work|"
    r"work\s+permit|visa|security\s+clearance|sponsorship|settled\s+status)\b",
    re.IGNORECASE,
)


def is_work_authorisation(text: str) -> bool:
    """Whether ``text`` is about work authorisation (a right to work, a visa, a security
    clearance): kept as a requirement, but not searchable in résumés."""
    return _WORK_AUTHORISATION.search(text) is not None


def _attributes(text: str) -> Iterator[ProtectedAttribute]:
    """Every protected attribute ``text`` matches, in the order of :data:`_PATTERNS`."""
    for attribute, pattern in _COMPILED:
        match = pattern.search(text)
        if match is None:
            continue
        if (
            attribute == "nationality"
            and match.group(0).lower().startswith("citizen")
            and _WORK_AUTHORISATION.search(text)
        ):
            continue
        yield attribute


def protected_attribute(text: str) -> ProtectedAttribute | None:
    """The protected attribute ``text`` selects on, or ``None`` (see the module docstring)."""
    return next(_attributes(text), None)


# ── A resume's sentences (E7-03, spec EPIC-07 §6.2) ──────────────────────────────
# A job description's "under 35" or "over 40" is an age; a resume's "over 20 engineers" is not.
# So for a resume, age is only a stated age or birth date.
_RESUME_AGE: Final = re.compile(
    r"\bage[ds]?\s*:?\s*\d{2}\b|\b\d{2}\s+years?\s+(?:old|of\s+age)\b"
    r"|\bdate\s+of\s+birth\b|\bbirth\s*(?:date|day)\b|\bd\.?o\.?b\.?\s*:"
    r"|\bborn\s+(?:on|in)\b",
    re.IGNORECASE,
)
_STREET_WORDS: Final = (
    "street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|way|court|ct|place|pl|close|"
    "crescent|terrace|gardens|square|marg|nagar"
)
_ADDRESS: Final = (
    re.compile(r"\b(?:home\s+|postal\s+)?address\s*:", re.IGNORECASE),
    # "221B Baker Street", "9 Mill Lane": a house number, capitalised words, a street word.
    re.compile(rf"\b\d{{1,5}}[A-Za-z]?,?\s+(?:[A-Z][\w'-]*\s+){{1,4}}(?i:{_STREET_WORDS})\b"),
    re.compile(r"\b(?:flat|apartment|apt)\.?\s*\d+", re.IGNORECASE),
    # A UK postcode ("SW1A 1AA"), a US state and ZIP code ("IL 62704").
    re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s+\d[A-Z]{2}\b"),
    re.compile(r"\b[A-Z][a-z]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"),
)


def states_personal_detail(sentence: str) -> bool:
    """Whether a sentence of a resume states a protected attribute (age only as a stated age or
    birth date) or a postal address. Scoring leaves such sentences out of what the model reads:
    they are not needed to judge fit (spec EPIC-07 §6.2)."""
    if any(attribute != "age" for attribute in _attributes(sentence)):
        return True
    if _RESUME_AGE.search(sentence):
        return True
    return any(pattern.search(sentence) for pattern in _ADDRESS)


def protected_phrases(text: str) -> list[tuple[str, ProtectedAttribute]]:
    """The sentences of ``text`` that select on a protected attribute, each with it, in order.
    Used by the fake provider to read a job description as the model is asked to."""
    found: list[tuple[str, ProtectedAttribute]] = []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        sentence = sentence.strip(" -*•\t")
        attribute = protected_attribute(sentence) if sentence else None
        if attribute is not None:
            found.append((sentence, attribute))
    return found
