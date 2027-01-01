"""A Person's profile as search chunks (spec EPIC-06-08 §6.1, E6-02). Pure: no I/O, no clock.

:func:`build_chunks` turns the profile (``people``'s columns, as a ``PersonProfile``), the
extraction's summary and the resume's raw text into :class:`~app.modules.talent.schemas.Chunk`
values, deterministically: the same input always gives the same chunks, in the same order.

=============  ====================  ===========================================================
Section        One chunk per         Text
=============  ====================  ===========================================================
``summary``    profile, if any       The summary, as extracted
``experience`` work entry            "{title}, {company} ({dates}). {description}"
``project``    project               "{name}. {description} Technologies: {tech}."
``education``  education entry       "{degree}, {institution} ({dates})."
``skills``     profile               "Skills: …. Certifications: …."
=============  ====================  ===========================================================

- **Never in a chunk:** the Person's name, an email address, a phone number or a link. They are
  not needed to judge fit, and keeping them out of the index keeps them away from the embedding
  provider and the agent's prompts (spec §6.1, §10.4). The profile's name and links are removed
  wherever they appear (the full name, and each part of it as a word unless that word is one of
  the Person's skills, so a "Ruby" keeps her Ruby); any email, phone-like number and URL too.
- **Size:** a chunk's text is at most :data:`MAX_CHUNK_CHARS`. A longer entry is cut on a
  sentence boundary (a word boundary inside an over-long sentence), each piece repeating the
  entry's heading; its chunks take consecutive ordinals.
- **``verbatim``:** whether the chunk's descriptive text (the description, or else the title and
  company; the degree and institution; every skill and certification; the summary) appears in
  the resume's raw text, compared after normalising Unicode (NFKC), case and whitespace.
- **Full text:** ``search_text`` is the text with technology terms normalised
  (:mod:`app.modules.talent.text`); ``terms`` lists the chunk's skills and technologies (the
  profile's skills that the chunk mentions, a project's technologies, the whole list for the
  skills chunk), normalised, for the unstemmed ``simple`` part of the vector.

Extraction writes entries as ``ai.prompts`` asks (``role``, ``company``, ``duration``,
``description``; ``name``, ``description``, ``technologies``; ``degree``, ``institution``,
``year``); a few other common key names are read too, and a plain string is taken as the
description. Anything else in an entry is ignored.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from app.modules.talent.schemas import Chunk, ChunkSection, PersonProfile
from app.modules.talent.text import normalise_skill, normalise_terms

MAX_CHUNK_CHARS: Final = 1500
# A heading or a technologies line is cut to this, so a piece always has room for its body.
_MAX_PART_CHARS: Final = 300
MAX_LABEL_CHARS: Final = 200
LABEL_SEPARATOR: Final = " · "

_TITLE_KEYS: Final = ("role", "title", "position", "job_title")
_COMPANY_KEYS: Final = ("company", "employer", "organization", "organisation")
_DATE_KEYS: Final = ("duration", "dates", "period", "year", "years", "graduation_year")
_DESCRIPTION_KEYS: Final = ("description", "responsibilities", "highlights", "summary")
_NAME_KEYS: Final = ("name", "title")
_TECH_KEYS: Final = ("technologies", "tech", "stack", "tools")
_DEGREE_KEYS: Final = ("degree", "qualification", "field_of_study")
_INSTITUTION_KEYS: Final = ("institution", "school", "university", "college")

# ── Redaction ───────────────────────────────────────────────
_EMAIL_RE: Final = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL_RE: Final = re.compile(
    r"(?:https?://|www\.)\S+|\b(?:github|gitlab|bitbucket|linkedin)\.com/\S*", re.IGNORECASE
)
# A run of digits with the separators phone numbers use; a phone if it has 9 to 15 digits.
_PHONE_CANDIDATE_RE: Final = re.compile(r"(?<![\w+])\+?\(?\d[\d ().-]{6,}\d(?![\w])")
_YEAR_RE: Final = re.compile(r"(?:19|20)\d\d")
_NAME_STANDIN: Final = "the candidate"


def _is_phone(candidate: str) -> bool:
    digits = re.sub(r"\D", "", candidate)
    if not 9 <= len(digits) <= 15:
        return False
    # A run of years ("2008 2012 2016") is dates, not a phone number.
    groups = re.findall(r"\d+", candidate)
    return not all(len(g) == 4 and _YEAR_RE.fullmatch(g) for g in groups)


def _tidy(text: str) -> str:
    """Whitespace and the punctuation a removal leaves behind."""
    text = re.sub(r"\(\s*\)|\[\s*\]", " ", text)
    text = re.sub(r"\s+", " ", text)
    # Space before punctuation that ends a word ("Call  ." -> "Call."), not before ".NET".
    text = re.sub(r"\s+([,.;:!?)])(?=\s|$)", r"\1", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s*[|,;](?:\s*[|,;])+\s*", ", ", text)  # "a | | b" after two removals
    return text.strip(" ,;|")


@dataclass(frozen=True)
class _Redactor:
    """Removes what identifies the Person from a piece of text (see the module docstring)."""

    names: tuple[re.Pattern[str], ...]
    links: tuple[str, ...]

    @classmethod
    def for_profile(cls, profile: PersonProfile) -> _Redactor:
        skills = {s.casefold() for s in _strings(profile.skills)}
        words = (profile.full_name or "").split()
        names: list[re.Pattern[str]] = []
        if words:
            full = r"\s+".join(re.escape(w) for w in words)
            names.append(re.compile(rf"(?<!\w){full}(?!\w)", re.IGNORECASE))
            # Each word of the name, and each part of a hyphenated one, longest first.
            stripped = {p.strip(",.") for w in words for p in (w, *w.split("-"))}
            parts = sorted(
                (p for p in stripped if len(p) >= 2 and p.casefold() not in skills),
                key=lambda p: (-len(p), p),
            )
            names += [re.compile(rf"(?<!\w){re.escape(p)}(?!\w)", re.IGNORECASE) for p in parts]
        links = tuple(
            link.strip()
            for link in (profile.github_url, profile.linkedin_url)
            if link and link.strip()
        )
        return cls(tuple(names), links)

    def __call__(self, text: str) -> str:
        for link in self.links:
            text = re.sub(re.escape(link), " ", text, flags=re.IGNORECASE)
        text = _URL_RE.sub(" ", text)
        text = _EMAIL_RE.sub(" ", text)
        text = _PHONE_CANDIDATE_RE.sub(lambda m: " " if _is_phone(m[0]) else m[0], text)
        for name in self.names:
            text = name.sub(_NAME_STANDIN, text)
        return _tidy(text)


# ── Reading entries ─────────────────────────────────────────
def _string(value: Any) -> str:
    """A value of an extracted entry as one line of text ("" for nothing usable)."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str | int | float):
        return " ".join(str(value).split())
    if isinstance(value, Sequence):
        return " ".join(_sentence(_string(v)) for v in value if _string(v))
    return ""


def _strings(values: Iterable[Any]) -> list[str]:
    """The non-empty items of a list as strings, first occurrence kept (case-insensitively)."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values or ():
        text = _string(value)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)
    return out


def _first(entry: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        text = _string(entry.get(key))
        if text:
            return text
    return ""


def _list(entry: Mapping[str, Any], keys: Sequence[str]) -> list[str]:
    for key in keys:
        value = entry.get(key)
        if isinstance(value, str):
            items = [v.strip() for v in value.split(",")]
        elif isinstance(value, Sequence):
            items = [_string(v) for v in value]
        else:
            continue
        items = _strings(items)
        if items:
            return items
    return []


def _dates(entry: Mapping[str, Any]) -> str:
    dates = _first(entry, _DATE_KEYS)
    if dates:
        return dates
    start = _first(entry, ("start_date", "start", "from"))
    end = _first(entry, ("end_date", "end", "to"))
    return f"{start} - {end}" if start and end else start or end


def _entries(values: Iterable[Any]) -> Iterator[Mapping[str, Any]]:
    """Each entry as a mapping; a plain string is an entry with only a description."""
    for value in values or ():
        if isinstance(value, Mapping):
            yield value
        elif _string(value):
            yield {"description": value}


def _sentence(text: str) -> str:
    """``text`` ending with a full stop (or its own final punctuation)."""
    text = text.strip()
    return text if not text or text[-1] in ".!?" else f"{text}."


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] if " " in text[: limit - 1] else text[: limit - 1]
    return f"{cut.rstrip(' ,;:')}…"


# ── Cutting a long entry ────────────────────────────────────
_SENTENCE_END_RE: Final = re.compile(r"(?<=[.!?])\s+")


def _units(text: str, budget: int) -> list[str]:
    """``text`` as sentences of at most ``budget`` characters: an over-long sentence is cut at
    words, an over-long word at ``budget``."""
    units: list[str] = []
    for sentence in _SENTENCE_END_RE.split(text):
        if len(sentence) <= budget:
            units.append(sentence)
            continue
        line = ""
        for word in sentence.split(" "):
            while len(word) > budget:
                if line:
                    units.append(line)
                    line = ""
                units.append(word[:budget])
                word = word[budget:]
            if line and len(line) + 1 + len(word) > budget:
                units.append(line)
                line = ""
            line = f"{line} {word}" if line else word
        if line:
            units.append(line)
    return [u for u in units if u]


def _pack(units: Sequence[str], budget: int, separator: str = " ") -> list[str]:
    """Consecutive ``units`` joined into pieces of at most ``budget`` characters."""
    pieces: list[str] = []
    piece = ""
    for unit in units:
        if piece and len(piece) + len(separator) + len(unit) > budget:
            pieces.append(piece)
            piece = ""
        piece = f"{piece}{separator}{unit}" if piece else unit
    if piece:
        pieces.append(piece)
    return pieces


# ── Verbatim ────────────────────────────────────────────────
def _normalise_for_match(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _appears(fragment: str, haystack: str) -> bool:
    """Whether ``fragment`` appears in ``haystack`` (both normalised) as whole words."""
    needle = _normalise_for_match(fragment).rstrip(".")
    if not needle:
        return False
    return re.search(rf"(?<![\w+#]){re.escape(needle)}(?![\w+#])", haystack) is not None


# ── Terms ───────────────────────────────────────────────────
def _mention_pattern(skill: str) -> re.Pattern[str]:
    # Short skills ("Go", "C", "R") must keep their case: "go" in prose is the verb.
    flags = 0 if len(skill) <= 2 else re.IGNORECASE
    return re.compile(rf"(?<![\w+#.]){re.escape(skill)}(?![\w+#]|\.\w)", flags)


def _terms(skills: Iterable[str]) -> str:
    out: list[str] = []
    for skill in skills:
        term = normalise_skill(skill)
        if term and term not in out:
            out.append(term)
    return " ".join(out)


@dataclass(frozen=True)
class _Draft:
    """A chunk before its ordinal: its text, label, the fragments ``verbatim`` looks for in the
    raw text and its own technologies (a project's)."""

    section: ChunkSection
    label: str
    text: str
    fragments: tuple[str, ...]
    technologies: tuple[str, ...] = ()
    search_text: str | None = None  # default: normalise_terms(text)


def _pieces(
    section: ChunkSection,
    label: str,
    head: str,
    body: str,
    tail: str = "",
    *,
    fallback: Sequence[str] = (),
    technologies: Sequence[str] = (),
) -> list[_Draft]:
    """One entry's drafts: ``head body tail`` if it fits, else ``body`` cut into pieces, each
    with the head and the tail. ``verbatim`` looks for each piece's body, or for ``fallback``
    when the entry has no body."""
    head, tail = _clip(head, _MAX_PART_CHARS), _clip(tail, _MAX_PART_CHARS)

    def text_of(piece: str) -> str:
        return " ".join(part for part in (head, piece, tail) if part)

    if not body:
        text = text_of("")
        return [_Draft(section, label, text, tuple(fallback), tuple(technologies))] if text else []
    if len(text_of(body)) <= MAX_CHUNK_CHARS:
        return [_Draft(section, label, text_of(body), (body,), tuple(technologies))]
    budget = MAX_CHUNK_CHARS - len(text_of("")) - 1
    return [
        _Draft(section, label, text_of(piece), (piece,), tuple(technologies))
        for piece in _pack(_units(body, budget), budget)
    ]


def _label(section_name: str, *parts: str) -> str:
    detail = ", ".join(p for p in parts if p)
    label = f"{section_name}{LABEL_SEPARATOR}{detail}" if detail else section_name
    return _clip(label, MAX_LABEL_CHARS)


def _summary_drafts(summary: str | None, clean: Callable[[str], str]) -> list[_Draft]:
    text = clean(_string(summary))
    return _pieces("summary", "Summary", "", text)


def _experience_drafts(work: Iterable[Any], clean: Callable[[str], str]) -> list[_Draft]:
    drafts: list[_Draft] = []
    for entry in _entries(work):
        title = clean(_first(entry, _TITLE_KEYS))
        company = clean(_first(entry, _COMPANY_KEYS))
        dates = clean(_dates(entry))
        description = clean(_first(entry, _DESCRIPTION_KEYS))
        head = ", ".join(p for p in (title, company) if p)
        if dates:
            head = f"{head} ({dates})" if head else f"({dates})"
        drafts += _pieces(
            "experience",
            _label("Experience", company or title, dates),
            _sentence(head),
            description,
            fallback=[p for p in (title, company) if p],
        )
    return drafts


def _project_drafts(projects: Iterable[Any], clean: Callable[[str], str]) -> list[_Draft]:
    drafts: list[_Draft] = []
    for entry in _entries(projects):
        name = clean(_first(entry, _NAME_KEYS))
        description = clean(_first(entry, _DESCRIPTION_KEYS))
        if name and _normalise_for_match(name) == _normalise_for_match(description):
            description = ""  # an extraction that repeats the name as the description
        technologies = [t for t in (clean(t) for t in _list(entry, _TECH_KEYS)) if t]
        tail = f"Technologies: {', '.join(technologies)}." if technologies else ""
        drafts += _pieces(
            "project",
            _label("Project", name),
            _sentence(name),
            description,
            tail,
            fallback=[name] if name else [],
            technologies=technologies,
        )
    return drafts


def _education_drafts(
    education: Iterable[Any], clean: Callable[[str], str], *, dates_kept: bool = True
) -> list[_Draft]:
    """Without ``dates_kept`` (scoring), an entry has no dates and no year anywhere in it:
    graduation years are an age proxy."""
    tidy = clean if dates_kept else (lambda text: _no_years(clean(text)))
    drafts: list[_Draft] = []
    for entry in _entries(education):
        degree = tidy(_first(entry, _DEGREE_KEYS))
        institution = tidy(_first(entry, _INSTITUTION_KEYS))
        dates = clean(_dates(entry)) if dates_kept else ""
        description = tidy(_first(entry, _DESCRIPTION_KEYS))
        head = ", ".join(p for p in (degree, institution) if p)
        if dates:
            head = f"{head} ({dates})" if head else f"({dates})"
        drafts += _pieces(
            "education",
            _label("Education", institution or degree, dates),
            _sentence(head),
            description,
            fallback=[p for p in (degree, institution) if p],
        )
    return drafts


def _skills_drafts(
    skills: Sequence[str], certifications: Sequence[str], clean: Callable[[str], str]
) -> list[_Draft]:
    skills = _strings(clean(s) for s in skills)
    certifications = _strings(clean(c) for c in certifications)
    lists = [("Skills", skills, True), ("Certifications", certifications, False)]
    lines = [(f"{name}: ", items, is_skill) for name, items, is_skill in lists if items]
    if not lines:
        return []

    def draft(parts: Sequence[tuple[str, Sequence[str], bool]]) -> _Draft:
        text = " ".join(f"{prefix}{', '.join(items)}." for prefix, items, _ in parts)
        search = " ".join(
            f"{prefix}{', '.join(normalise_terms(i, skill=is_skill) for i in items)}."
            for prefix, items, is_skill in parts
        )
        fragments = tuple(i for _, items, _ in parts for i in items)
        technologies = tuple(i for _, items, is_skill in parts if is_skill for i in items)
        return _Draft("skills", "Skills", text, fragments, technologies, search)

    whole = draft(lines)
    if len(whole.text) <= MAX_CHUNK_CHARS:
        return [whole]
    drafts: list[_Draft] = []
    for prefix, items, is_skill in lines:
        budget = MAX_CHUNK_CHARS - len(prefix) - 1
        clipped = [_clip(i, budget) for i in items]
        for piece in _pack(clipped, budget, ", "):
            drafts.append(draft([(prefix, piece.split(", "), is_skill)]))
    return drafts


# ── Scoring's passages (E7-03, spec EPIC-07 §6.2) ───────────
_MONTH_YEAR_RE: Final = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?\s+(?=(?:19|20)\d\d\b)",
    re.IGNORECASE,
)
_YEAR_WORD_RE: Final = re.compile(r"(?<![\w.])(?:19|20)\d\d(?!\w)")


def _no_years(text: str) -> str:
    """``text`` without its years (and the month before one)."""
    return _tidy(_YEAR_WORD_RE.sub(" ", _MONTH_YEAR_RE.sub(" ", text)))


_WORD_RE: Final = re.compile(r"[\w+#]+")


def _words(text: str) -> str:
    """``text``'s words, lower-cased, one space apart: for telling whether a line is in a passage."""
    return " " + " ".join(_WORD_RE.findall(text.lower())) + " "


def _resume_skill_drafts(
    raw_text: str, names: Sequence[str], clean: Callable[[str], str], earlier: Sequence[_Draft]
) -> list[_Draft]:
    """Scoring's skills passages: the resume's own lines that name one of ``names`` (the profile's
    skills and certifications), cleaned, without years, and less any line already in an
    ``earlier`` passage, each ending as a sentence. Empty when no line names one.

    The profile's skill list is the extraction's (reordered, with skills found elsewhere in the
    resume), so a quote of it is rarely in the resume's text and fails the quote check (spec
    EPIC-07 §6.3, §17); these lines are the resume's words."""
    patterns = [_mention_pattern(n) for n in names]
    # Compared by words, without years, on both sides: an experience passage keeps its dates and
    # joins title and description with its own punctuation.
    seen = [_words(_no_years(d.text)) for d in earlier]
    lines: list[str] = []
    for raw_line in raw_text.splitlines():
        if not any(p.search(raw_line) for p in patterns):
            continue
        line = _no_years(clean(raw_line))
        key = _normalise_for_match(line).rstrip(".")
        sentence = line if line[-1:] in (".", "!", "?") else f"{line}."
        if not key or sentence in lines or any(_words(line) in text for text in seen):
            continue
        lines.append(sentence)
    return [
        _Draft("skills", "Skills", piece, tuple(text.rstrip(".") for text in piece.split("\n")), ())
        for piece in _pack([_clip(text, MAX_CHUNK_CHARS) for text in lines], MAX_CHUNK_CHARS, "\n")
    ]


def _without_flagged(text: str, flagged: Callable[[str], bool]) -> str:
    """``text`` without the sentences ``flagged`` returns true for."""
    return " ".join(s for s in _SENTENCE_END_RE.split(text) if s and not flagged(s))


# ── The chunks ──────────────────────────────────────────────
def build_chunks(
    profile: PersonProfile,
    raw_text: str | None,
    *,
    summary: str | None = None,
    blind: Callable[[str], bool] | None = None,
) -> list[Chunk]:
    """The search chunks of a Person's profile (see the module docstring), in section order:
    summary, experience, projects, education, skills.

    ``raw_text`` is the text of the resume the profile came from (``None`` or empty when it is
    not known: then no chunk is ``verbatim``). ``summary`` is that resume extraction's summary
    (``ExtractionResult.summary``, E6-02), when it has one.

    ``blind`` makes **scoring's passages** instead (spec EPIC-07 §6.2): a check of one sentence
    (``ai.service.states_personal_detail``, passed in because talent imports no other module).
    Every sentence it flags is left out, education entries have no dates or years, there is no
    summary chunk (the summary is the model's rewording, never the resume's words) and the skills
    passage is the resume's own lines that name a skill (``_resume_skill_drafts``), when it has
    any. The search index calls this without ``blind``.
    """
    redact = _Redactor.for_profile(profile)
    clean: Callable[[str], str] = (
        redact if blind is None else (lambda text: _without_flagged(redact(text), blind))
    )
    skills = _strings(profile.skills)
    drafts = [
        *(_summary_drafts(summary, clean) if blind is None else []),
        *_experience_drafts(profile.work_experience, clean),
        *_project_drafts(profile.projects, clean),
        *_education_drafts(profile.education, clean, dates_kept=blind is None),
    ]
    certifications = _strings(profile.certifications)
    named = (
        _resume_skill_drafts(raw_text, [*skills, *certifications], clean, drafts)
        if blind is not None and raw_text
        else []
    )
    drafts += named or _skills_drafts(skills, certifications, clean)
    haystack = _normalise_for_match(redact(raw_text)) if raw_text else ""
    mentions = [(skill, _mention_pattern(skill)) for skill in (redact(s) for s in skills) if skill]

    chunks: list[Chunk] = []
    ordinals: dict[ChunkSection, int] = {}
    for d in drafts:
        ordinal = ordinals.get(d.section, 0)
        ordinals[d.section] = ordinal + 1
        mentioned = [skill for skill, pattern in mentions if pattern.search(d.text)]
        chunks.append(
            Chunk(
                section=d.section,
                ordinal=ordinal,
                label=d.label,
                text=d.text,
                search_text=d.search_text or normalise_terms(d.text),
                terms=_terms([*d.technologies, *mentioned]),
                verbatim=bool(haystack)
                and bool(d.fragments)
                and all(_appears(f, haystack) for f in d.fragments),
            )
        )
    return chunks
