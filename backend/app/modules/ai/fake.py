"""Deterministic, offline implementation of :class:`~app.modules.ai.service.AIService`.

Selected with ``AI_PROVIDER=fake``. No network, no API key and no randomness: the same input
always gives the same output, and the output is derived from the input text with simple rules
(regular expressions and a fixed skill vocabulary), so it is plausible enough to click through
the app locally, run an end-to-end smoke test, or write unit tests against:

- **Profile:** the first line that looks like a name, the first e-mail, phone, GitHub and
  LinkedIn URL, every vocabulary skill mentioned, ``N years`` as experience, lines naming a
  degree as education and lines naming an engineering role as work experience. A **summary**
  only when the resume has a summary section (a line reading "Summary", "Profile", "Objective"
  or "About me"): one sentence of the experience and skills found, about "the candidate", never
  the name, as the extraction prompt asks of the model.
- **Score:** the share of required skills present (40 pts), years of experience (30), projects
  (15), education (10) and a constant for writing quality (3); the category follows the same
  thresholds as the Gemini scoring prompt.
- **Job description:** the first sentence as the title, seniority from keywords or
  ``N+ years``, and the vocabulary skills mentioned.
- **OCR:** a fixed text naming the page count and a digest of the images.
- **Embeddings (E6-01, spec EPIC-06-08 §11.1):** feature hashing. The text is normalised (NFKC,
  case-folded) and split into tokens; every token and every pair of adjacent tokens is hashed
  with BLAKE2b (not Python's ``hash()``, which is salted per process) to a dimension and a sign,
  and the vector is scaled to unit length. Cosine similarity then tracks word overlap: enough to
  test ranking and fusion end to end, not semantic quality. Documents and queries are embedded
  alike, titles ignored, so ``embed_query(t)`` equals ``embed_documents([t])[0]``.
- **The agent's calls (E8-03, spec EPIC-06-08 §11.1).** They answer JSON text through the same
  parsing, repair and cleaning code as Gemini (:mod:`app.modules.ai.agent_calls`):

  - ``brief_job``: the required skills as must-haves, the vocabulary skills of the description
    as nice-to-haves, seniority and minimum years from keywords, and the description's sentences
    about a protected attribute as ignored (the keyword list of :mod:`app.modules.ai.protected`).
  - ``plan_queries``: one query per pair of must-haves; on a later round one per weakly covered
    must-have.
  - ``assess_candidate``: for each requirement, the first sentence of a given chunk that
    mentions it: ``met`` with that sentence as the quote (so quotes verify), else ``missing``.
  - ``draft_outreach``: a fixed template naming the role and the must-haves, and a line per
    candidate from their first quote.

  **The script hook:** ``FakeAIService(script={"assess_candidate": [...], ...})`` answers the
  named calls from the script instead, in order, then falls back to the rules. An answer is the
  model's text (``str``: invalid JSON too), a dict or Pydantic model (sent as JSON), an
  exception (raised: a quota error, a timeout) or a callable taking the
  :class:`~app.modules.ai.agent_calls.ModelCall` and returning one of those, or ``None`` for the
  rules (a slow call: sleep, then ``None``). A callable instead of a list answers every call.
  ``calls`` records every request (the repair one too), to read the prompts sent.
- **Usage:** every method reports a :class:`~app.modules.ai.service.Usage` with whitespace-
  separated words as tokens (model ``fake``; ``fake-hash`` for embeddings), and embeds in the
  same batches of 100 as Gemini, so call counts match. The agent's calls name their prompt
  version, as Gemini's do.
"""

import hashlib
import json
import math
import re
import threading
import unicodedata
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from app.modules.ai import agent_calls
from app.modules.ai.agent_calls import ModelCall
from app.modules.ai.protected import protected_phrases
from app.modules.ai.schemas import (
    CandidateAssessment,
    ChunkInput,
    Embedding,
    ExtractionResult,
    JDParseResult,
    JobBrief,
    JobRequirements,
    OutreachCandidate,
    OutreachDraft,
    PlannedQuery,
    ScoringResult,
)
from app.modules.ai.service import Usage, record_usage
from app.platform.config import settings

ScriptAnswer = str | Mapping[str, Any] | BaseModel | BaseException | None
ScriptEntry = ScriptAnswer | Callable[[ModelCall], ScriptAnswer]
Script = Mapping[str, Sequence[ScriptEntry] | Callable[[ModelCall], ScriptAnswer]]

# The model names the fake reports in its usage and stores with its vectors.
FAKE_MODEL = "fake"
FAKE_EMBEDDING_MODEL = "fake-hash"
# As many texts per embedding "request" as the Gemini adapter sends (gemini.MAX_EMBEDDING_BATCH).
EMBEDDING_BATCH = 100

# Skills the fake recognises, in the spelling it reports them in. Matching is case-insensitive
# and on word boundaries ("Go" does not match "Google").
SKILL_VOCABULARY = (
    "Python",
    "Java",
    "JavaScript",
    "TypeScript",
    "Go",
    "Rust",
    "C++",
    "C#",
    "Ruby",
    "PHP",
    "Kotlin",
    "Swift",
    "SQL",
    "PostgreSQL",
    "MySQL",
    "MongoDB",
    "Redis",
    "Kafka",
    "RabbitMQ",
    "Celery",
    "FastAPI",
    "Django",
    "Flask",
    "Spring",
    "Node.js",
    "React",
    "Next.js",
    "Vue",
    "Angular",
    "GraphQL",
    "REST",
    "Docker",
    "Kubernetes",
    "Terraform",
    "AWS",
    "GCP",
    "Azure",
    "Linux",
    "Git",
    "CI/CD",
    "Machine Learning",
    "Pandas",
    "PyTorch",
    "TensorFlow",
)

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"\+?\d[\d ()-]{7,}\d")
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[\w-]+", re.IGNORECASE)
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[\w-]+", re.IGNORECASE)
_YEARS_RE = re.compile(r"(\d{1,2}(?:\.\d)?)\+?\s*(?:years?|yrs?)", re.IGNORECASE)
_NAME_RE = re.compile(r"^[A-Z][A-Za-z'.-]+(?: [A-Z][A-Za-z'.-]+){1,3}$")
_DEGREE_RE = re.compile(
    r"\b(B\.?S\.?c?|M\.?S\.?c?|B\.?Tech|M\.?Tech|B\.?E|Bachelor|Master|Ph\.?D|MBA)\b"
)
_ROLE_RE = re.compile(r"\b(Engineer|Developer|Architect|Scientist|Analyst|Manager|Lead)\b")
_SUMMARY_HEADING_RE = re.compile(
    r"^(?:professional\s+)?(?:summary|profile|objective|about me)\s*:?$", re.IGNORECASE
)


def _skill_pattern(skill: str) -> re.Pattern[str]:
    # \b does not work next to "+", "#" or "." at the end of a skill; use look-arounds instead.
    return re.compile(rf"(?<![\w+#]){re.escape(skill)}(?![\w+#])", re.IGNORECASE)


_SKILL_PATTERNS = [(skill, _skill_pattern(skill)) for skill in SKILL_VOCABULARY]


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def find_skills(text: str) -> list[str]:
    """The vocabulary skills mentioned in ``text``, in vocabulary order."""
    return [skill for skill, pattern in _SKILL_PATTERNS if pattern.search(text)]


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return match.group(0) if match else None


def _years(text: str) -> float | None:
    values = [float(m) for m in _YEARS_RE.findall(text)]
    return max(values) if values else None


def _category(score: float) -> str:
    if score >= 75:
        return "strong_match"
    if score >= 50:
        return "moderate_match"
    if score >= 25:
        return "weak_match"
    return "rejected"


def _has(skills: Sequence[str], skill: str) -> bool:
    return skill.casefold() in {s.casefold() for s in skills}


def _words(text: str) -> int:
    return len(text.split())


def _summary(lines: Sequence[str], skills: Sequence[str], years: float | None) -> str | None:
    """A neutral one-sentence summary, only if the resume has a summary section (see the module
    docstring)."""
    if not any(_SUMMARY_HEADING_RE.match(line) for line in lines):
        return None
    facts = []
    if years is not None:
        facts.append(f"{years:g} year{'' if years == 1 else 's'} of experience")
    if skills:
        listed = list(skills[:4])
        named = listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"
        facts.append(f"skills in {named}")
    if not facts:
        return "The candidate summarises their background in the resume."
    return f"The candidate brings {' and '.join(facts)}."


def _record(*, input_text: str = "", output_text: str = "", prompt_version: str = "") -> None:
    record_usage(
        Usage(
            model=FAKE_MODEL,
            input_tokens=_words(input_text),
            output_tokens=_words(output_text),
            prompt_version=prompt_version,
        )
    )


# Tokens keep "+", "#" and inner dots, so "C++", "C#" and "Node.js" stay distinct.
_TOKEN_RE = re.compile(r"[\w+#]+(?:\.[\w+#]+)*")


def _features(text: str) -> list[str]:
    """The tokens of the normalised text and every pair of adjacent tokens."""
    tokens = _TOKEN_RE.findall(unicodedata.normalize("NFKC", text).casefold())
    return tokens + [f"{a} {b}" for a, b in zip(tokens, tokens[1:], strict=False)]


def _slot(feature: str, dimensions: int) -> tuple[int, float]:
    """The dimension and sign of a feature: from BLAKE2b, the same in every process."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest[:4], "big") % dimensions, 1.0 if digest[4] & 1 else -1.0


def hash_embedding(text: str, dimensions: int) -> list[float]:
    """The unit-length feature-hashing vector of ``text`` (see the module docstring)."""
    vector = [0.0] * dimensions
    for feature in _features(text):
        index, sign = _slot(feature, dimensions)
        vector[index] += sign
    norm = math.sqrt(math.fsum(v * v for v in vector))
    if norm == 0:
        # No tokens, or features that cancelled out: a fixed unit vector, never a zero one
        # (cosine distance to it would be undefined).
        index, sign = _slot("", dimensions)
        vector = [0.0] * dimensions
        vector[index] = sign
        return vector
    return [v / norm for v in vector]


_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]


def _seniority(text: str) -> str:
    lowered = text.lower()
    years = _years(text)
    if re.search(r"\b(staff|principal)\b", lowered):
        return "staff"
    if re.search(r"\b(senior|sr\.?|lead)\b", lowered) or (years or 0) >= 5:
        return "senior"
    if re.search(r"\b(junior|jr\.?|graduate|intern|entry[- ]level)\b", lowered):
        return "junior"
    return "mid"


def _no_braces(text: str) -> str:
    return text.replace("{", "(").replace("}", ")")


class FakeAIService:
    """:class:`~app.modules.ai.service.AIService` with deterministic, rule-based answers, and a
    script for the agent's calls (see the module docstring)."""

    def __init__(self, script: Script | None = None) -> None:
        self._script: dict[str, deque[ScriptEntry] | Callable[[ModelCall], ScriptAnswer]] = {
            name: entry if callable(entry) else deque(entry)
            for name, entry in (script or {}).items()
        }
        self._lock = threading.Lock()  # the agent assesses candidates in parallel threads
        self.calls: list[ModelCall] = []

    @property
    def embedding_model(self) -> str:
        return f"{FAKE_EMBEDDING_MODEL}@{settings.EMBEDDING_DIMENSIONS}"

    def extract_profile(self, text: str) -> ExtractionResult:
        result = self._extract_profile(text)
        _record(input_text=text, output_text=result.model_dump_json())
        return result

    def score(self, profile: ExtractionResult, requirements: JobRequirements) -> ScoringResult:
        result = self._score(profile, requirements)
        _record(
            input_text=profile.model_dump_json() + requirements.model_dump_json(),
            output_text=result.model_dump_json(),
        )
        return result

    async def parse_job_description(self, text: str) -> JDParseResult:
        result = self._parse_job_description(text)
        _record(input_text=text, output_text=result.model_dump_json())
        return result

    def transcribe_page_images(self, images: Sequence[bytes]) -> str:
        text = self._transcribe_page_images(images)
        _record(output_text=text)
        return text

    def embed_documents(
        self, texts: Sequence[str], titles: Sequence[str | None] | None = None
    ) -> list[Embedding]:
        if titles is not None and len(titles) != len(texts):
            raise ValueError(f"{len(titles)} titles for {len(texts)} texts")
        embeddings: list[Embedding] = []
        for start in range(0, len(texts), EMBEDDING_BATCH):
            embeddings += self._embed(texts[start : start + EMBEDDING_BATCH])
        return embeddings

    def embed_query(self, text: str) -> Embedding:
        [embedding] = self._embed([text])
        return embedding

    def brief_job(
        self, role: str, description: str | None, required_skills: Sequence[str]
    ) -> JobBrief:
        return agent_calls.brief_job(self._answer, role, description, required_skills)

    def plan_queries(
        self, brief: JobBrief, feedback: Sequence[str] = (), tried: Sequence[str] = ()
    ) -> list[PlannedQuery]:
        return agent_calls.plan_queries(self._answer, brief, feedback, tried)

    def assess_candidate(
        self, brief: JobBrief, label: str, chunks: Sequence[ChunkInput]
    ) -> CandidateAssessment:
        return agent_calls.assess_candidate(self._answer, brief, label, chunks)

    def draft_outreach(
        self, brief: JobBrief, suggestions: Sequence[OutreachCandidate]
    ) -> OutreachDraft:
        return agent_calls.draft_outreach(self._answer, brief, suggestions)

    # ── the agent's answers ─────────────────────────────────

    def _scripted(self, call: ModelCall) -> ScriptAnswer:
        with self._lock:
            self.calls.append(call)
            entry = self._script.get(call.name)
            if entry is None:
                return None
            if isinstance(entry, deque):
                if not entry:
                    return None
                answer = entry.popleft()
            else:
                answer = entry
        return answer(call) if callable(answer) else answer

    def _answer(self, call: ModelCall) -> str:
        """The answer's text: the script's, else the rules' (see the module docstring)."""
        answer = self._scripted(call)
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            answer = self._rules(call)
        if isinstance(answer, BaseModel):
            text = answer.model_dump_json()
        elif isinstance(answer, str):
            text = answer
        else:
            text = json.dumps(answer)
        _record(input_text=call.prompt, output_text=text, prompt_version=call.version)
        return text

    def _rules(self, call: ModelCall) -> dict[str, Any]:
        rules: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "brief_job": self._brief_rules,
            "plan_queries": self._queries_rules,
            "assess_candidate": self._assess_rules,
            "draft_outreach": self._draft_rules,
        }
        return rules[call.name](call.inputs)

    def _brief_rules(self, inputs: dict[str, Any]) -> dict[str, Any]:
        description: str = inputs["description"] or ""
        skills: list[str] = inputs["required_skills"]
        taken = {s.casefold() for s in skills}
        years = _years(description)
        return {
            "must_haves": [{"text": s, "kind": "skill"} for s in skills],
            "nice_to_haves": [
                {"text": s, "kind": "skill"}
                for s in find_skills(description)
                if s.casefold() not in taken
            ],
            "seniority": _seniority(f"{inputs['role']}\n{description}"),
            "min_years": int(years) if years is not None else None,
            "ignored": [
                {"text": sentence, "attribute": attribute}
                for sentence, attribute in protected_phrases(description)
            ],
        }

    def _queries_rules(self, inputs: dict[str, Any]) -> dict[str, Any]:
        role: str = inputs["role"]
        tried = {t.casefold() for t in inputs["tried"]}
        queries: list[dict[str, Any]]
        if inputs["weak"]:
            queries = [{"text": f"{r['text']} {role}", "covers": [r["id"]]} for r in inputs["weak"]]
        else:
            must = [r for r in inputs["requirements"] if r["id"].startswith("m")]
            queries = [
                {
                    "text": " ".join(r["text"] for r in pair),
                    "covers": [r["id"] for r in pair],
                }
                for pair in (must[i : i + 2] for i in range(0, len(must), 2))
            ] or [{"text": role, "covers": []}]
        return {
            "queries": [q for q in queries if q["text"].casefold() not in tried][:5] or queries[:1]
        }

    def _assess_rules(self, inputs: dict[str, Any]) -> dict[str, Any]:
        verdicts = []
        for requirement in inputs["requirements"]:
            pattern = _skill_pattern(requirement["text"])
            found = next(
                (
                    (chunk["key"], sentence)
                    for chunk in inputs["chunks"]
                    for sentence in _sentences(chunk["text"])
                    if pattern.search(sentence)
                ),
                None,
            )
            verdicts.append(
                {
                    "requirement_id": requirement["id"],
                    "verdict": "met" if found else "missing",
                    "evidence": [{"chunk": found[0], "quote": found[1][:300]}] if found else [],
                }
            )
        return {"verdicts": verdicts}

    def _draft_rules(self, inputs: dict[str, Any]) -> dict[str, Any]:
        role = _no_braces(inputs["role"])
        needs = [_no_braces(r["text"]) for r in inputs["requirements"]]
        asks = f" with {', '.join(needs)}" if needs else ""
        template = (
            "Hi {first_name},\n\n"
            f"We are looking for a {role}{asks}. Your background looks like a good fit, and I "
            "would like to tell you more about the role.\n\n"
            "Best regards,\n{recruiter_name}"
        )
        lines = [
            {"label": c["label"], "line": f"Your resume mentions: {c['evidence'][0][:200]}"}
            for c in inputs["candidates"]
            if c["evidence"]
        ]
        return {"template": template, "lines": lines}

    def _embed(self, texts: Sequence[str]) -> list[Embedding]:
        record_usage(
            Usage(model=FAKE_EMBEDDING_MODEL, embedding_tokens=sum(_words(t) for t in texts))
        )
        dimensions = settings.EMBEDDING_DIMENSIONS
        return [
            Embedding(values=hash_embedding(text, dimensions), model=self.embedding_model)
            for text in texts
        ]

    def _extract_profile(self, text: str) -> ExtractionResult:
        lines = _lines(text)
        name = next((line for line in lines[:5] if _NAME_RE.match(line)), None)
        education: list[dict[str, Any]] = [
            {"degree": line, "institution": "", "year": None}
            for line in lines
            if _DEGREE_RE.search(line)
        ]
        work_experience: list[dict[str, Any]] = [
            {"company": "", "role": line, "duration": "", "description": None}
            for line in lines
            if _ROLE_RE.search(line) and line != name
        ]
        projects: list[dict[str, Any]] = [
            {"name": line, "description": line, "technologies": find_skills(line)}
            for line in lines
            if line.lower().startswith("project")
        ]
        skills = find_skills(text)
        years = _years(text)
        return ExtractionResult(
            name=name,
            email=_first(_EMAIL_RE, text),
            phone=_first(_PHONE_RE, text),
            github_url=_first(_GITHUB_RE, text),
            linkedin_url=_first(_LINKEDIN_RE, text),
            skills=skills,
            education=education[:3],
            work_experience=work_experience[:5],
            certifications=[line for line in lines if "certified" in line.lower()][:5],
            projects=projects[:5],
            years_of_experience=years,
            summary=_summary(lines, skills, years),
        )

    def _score(self, profile: ExtractionResult, requirements: JobRequirements) -> ScoringResult:
        required = requirements.required_skills
        matched = [s for s in required if _has(profile.skills, s)]
        missing = [s for s in required if not _has(profile.skills, s)]
        share = len(matched) / len(required) if required else 1.0
        years = profile.years_of_experience or 0.0
        breakdown = {
            "skills_match": round(40 * share),
            "experience_match": min(30, round(years * 5)),
            "project_relevance": min(15, 5 * len(profile.projects)),
            "education_bonus": 7 if profile.education else 0,
            "communication_quality": 3,
        }
        score = float(sum(breakdown.values()))
        category = _category(score)
        who = profile.name or "The candidate"
        strengths = [f"Knows {s}" for s in matched[:5]] or ["Clear resume"]
        weaknesses = [f"No {s} on the resume" for s in missing[:3]]
        if years < 2:
            weaknesses.append("Limited professional experience")
        recommendation = {
            "strong_match": "Proceed to technical interview",
            "moderate_match": "Phone screen first",
        }.get(category, "Not recommended")
        return ScoringResult(
            score=score,
            score_breakdown=breakdown,
            category=category,
            summary=(
                f"{who} matches {len(matched)} of {len(required)} required skills for the "
                f"{requirements.role} role with {years:g} years of experience."
            ),
            strengths=strengths,
            weaknesses=weaknesses,
            missing_skills=missing,
            recommendation=recommendation,
        )

    def _parse_job_description(self, text: str) -> JDParseResult:
        lines = _lines(text)
        seniority = _seniority(text)
        # First sentence of the first line, e.g. "Senior Python Engineer. 5+ years ..."
        title = re.split(r"(?<=[.!?])\s", lines[0])[0].rstrip(".") if lines else ""
        return JDParseResult(
            role_title=title[:120] or "Unknown Role",
            seniority=seniority,
            skills=find_skills(text),
        )

    def _transcribe_page_images(self, images: Sequence[bytes]) -> str:
        digest = hashlib.sha256(b"".join(images)).hexdigest()[:12]
        return (
            f"Scanned resume ({len(images)} page(s), digest {digest}).\n"
            "Text recognition is simulated by the fake AI provider (AI_PROVIDER=fake)."
        )
