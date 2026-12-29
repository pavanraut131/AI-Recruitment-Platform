"""ai service: the public interface of the ``ai`` module (ports and adapters).

Every language-model call in the app goes through an :class:`AIService`. Callers get one from
:func:`get_ai_service`, which picks the implementation from the ``AI_PROVIDER`` setting:

- ``gemini`` (default): :class:`~app.modules.ai.gemini.GeminiAIService`, Google Gemini.
- ``fake``: :class:`~app.modules.ai.fake.FakeAIService`, deterministic answers derived from the
  input text, no network and no API key. For local development, end-to-end smoke tests and unit
  tests.

Provider errors never leak out of this module: callers catch :class:`AIQuotaExceeded` (the
provider's quota is used up; retry after its ``retry_after``) and :class:`AIConfigurationError`
(the provider cannot be used as configured), so nothing outside ``app.modules.ai`` imports a
provider SDK such as ``google.*`` (import-linter enforces it). Any other exception means the call
failed (network, invalid model output, ...) and may be retried.

The methods the Celery workers call are synchronous (the workers have no event loop);
:meth:`AIService.parse_job_description` serves an HTTP request and is a coroutine.

**Usage (E6-01).** Every call to the model reports what it used (input, output and embedding
tokens, and the model) as a :class:`Usage`. Results are unchanged, so callers that don't care
ignore it; a caller that does wraps its calls in :func:`metered`::

    with metered() as meter:
        vectors = get_ai_service().embed_documents(texts, titles)
    meter.total.embedding_tokens, meter.by_model()

Meters nest (a run's meter and one step's meter both see a call) and follow the context: a
meter opened in a request or a task sees the calls made in it, also from a thread started with
``asyncio.to_thread`` (it copies the context), but not from another request or task.

**The agent's calls (E8-03, spec EPIC-06-08 §7.4).** :meth:`AIService.brief_job`,
``plan_queries``, ``assess_candidate`` and ``draft_outreach`` return checked, structured
results (``app.modules.ai.schemas``). Each request's :class:`Usage` names the prompt's version
(``prompt_version``, e.g. ``assess_candidate/1``). An answer that is still invalid after one
repair attempt raises :class:`AIInvalidOutput`; like a network error it is worth retrying.
"""

import contextvars
import functools
import operator
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Protocol

from app.modules.ai.evidence import verify as verify_evidence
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
from app.platform.config import settings

__all__ = [
    "AIConfigurationError",
    "AIError",
    "AIInvalidOutput",
    "AIQuotaExceeded",
    "AIService",
    "Usage",
    "UsageMeter",
    "get_ai_service",
    "metered",
    "record_usage",
    "verify_evidence",
]


class AIError(Exception):
    """Base class of the errors this module raises on purpose."""


class AIConfigurationError(AIError):
    """The provider cannot be used as configured (e.g. no API key). The message is user-facing."""


class AIQuotaExceeded(AIError):
    """The provider's quota is exhausted (Gemini: HTTP 429 ``RESOURCE_EXHAUSTED``). Raised on the
    first quota error, without waiting: the caller decides when to try again (spec §5.5).

    ``retry_after`` is how many seconds the provider asked us to wait before retrying, when it
    said so (Gemini's ``RetryInfo.retryDelay``), else ``None``.
    """

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AIInvalidOutput(AIError):
    """The model's answer was not valid JSON for the call's schema, even after one repair
    attempt (E8-03). Worth retrying: another attempt usually answers well. The message names
    the call and the problems, never the answer's text."""


@dataclass(frozen=True)
class Usage:
    """What one or more model calls used.

    ``output_tokens`` include the model's thinking tokens, which are billed as output.
    ``embedding_tokens`` are the input tokens of embedding calls. ``model`` is the provider's
    model name (``gemini-3.5-flash-lite``, ``gemini-embedding-2``, ``fake``); a sum over
    several models has ``model=""``. A count the provider did not report is 0.
    ``prompt_version`` names the prompt of an agent call (``brief_job/1``, E8-03), else ``""``;
    a sum over several prompts has ``""``.
    """

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    calls: int = 1
    prompt_version: str = ""

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            model=self.model if self.model == other.model else "",
            prompt_version=(
                self.prompt_version if self.prompt_version == other.prompt_version else ""
            ),
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            embedding_tokens=self.embedding_tokens + other.embedding_tokens,
            calls=self.calls + other.calls,
        )


@dataclass
class UsageMeter:
    """The :class:`Usage` of every call made while it was open (see :func:`metered`)."""

    records: list[Usage] = field(default_factory=list)

    @property
    def total(self) -> Usage:
        """Everything recorded, summed (``calls=0`` when nothing was)."""
        if not self.records:
            return Usage(model="", calls=0)
        return functools.reduce(operator.add, self.records)

    def by_model(self) -> dict[str, Usage]:
        """The records summed per model, e.g. for a per-model daily counter."""
        sums: dict[str, Usage] = {}
        for usage in self.records:
            sums[usage.model] = sums[usage.model] + usage if usage.model in sums else usage
        return sums


_meters: contextvars.ContextVar[tuple[UsageMeter, ...]] = contextvars.ContextVar(
    "ai_usage_meters", default=()
)


@contextmanager
def metered() -> Iterator[UsageMeter]:
    """Collect the :class:`Usage` of the model calls made inside the ``with`` block."""
    meter = UsageMeter()
    token = _meters.set((*_meters.get(), meter))
    try:
        yield meter
    finally:
        _meters.reset(token)


def record_usage(usage: Usage) -> None:
    """Report one call's usage to every open meter. Called by the implementations."""
    for meter in _meters.get():
        meter.records.append(usage)


class AIService(Protocol):
    """What the rest of the app may ask a language model to do.

    Every method reports its usage through :func:`record_usage` (read it with :func:`metered`).
    """

    @property
    def embedding_model(self) -> str:
        """The name stored with each vector, e.g. ``gemini-embedding-2@768``: the model and its
        dimensions. Vectors with different names must never be compared."""
        ...

    def extract_profile(self, text: str) -> ExtractionResult:
        """Structured candidate profile from raw resume text."""
        ...

    def score(self, profile: ExtractionResult, requirements: JobRequirements) -> ScoringResult:
        """Score and categorise ``profile`` against a role's requirements."""
        ...

    async def parse_job_description(self, text: str) -> JDParseResult:
        """Role title, seniority and required skills from a job description."""
        ...

    def transcribe_page_images(self, images: Sequence[bytes]) -> str:
        """OCR: the text of scanned pages (PNG images, one per page), pages joined by newlines.

        Used for PDFs without a text layer.
        """
        ...

    def embed_documents(
        self, texts: Sequence[str], titles: Sequence[str | None] | None = None
    ) -> list[Embedding]:
        """One vector per text, in order, for storing and searching (``titles[i]`` labels
        ``texts[i]``, e.g. the profile section a chunk comes from; ``None`` for no title).

        Large lists are sent in several requests. An empty list makes no call.
        """
        ...

    def embed_query(self, text: str) -> Embedding:
        """The vector of a search query, comparable with :meth:`embed_documents`' vectors."""
        ...

    def brief_job(
        self, role: str, description: str | None, required_skills: Sequence[str]
    ) -> JobBrief:
        """A campaign's brief: up to 6 must-haves and 6 nice-to-haves, seniority and minimum
        years. Requirements about a protected attribute are never in it: they are listed in
        ``ignored`` (spec §10.4)."""
        ...

    def plan_queries(
        self, brief: JobBrief, feedback: Sequence[str] = (), tried: Sequence[str] = ()
    ) -> list[PlannedQuery]:
        """Up to 5 talent search queries for ``brief``'s searchable requirements, none of them
        in ``tried``. ``feedback``
        names the must-haves (requirement ids) the last round found weakly covered."""
        ...

    def assess_candidate(
        self, brief: JobBrief, label: str, chunks: Sequence[ChunkInput]
    ) -> CandidateAssessment:
        """A verdict with quoted evidence on every searchable requirement of ``brief`` (work
        authorisation is not judged), from ``chunks`` only. The quotes are not verified: the caller checks them against the chunks (spec
        §7.5)."""
        ...

    def draft_outreach(
        self, brief: JobBrief, suggestions: Sequence[OutreachCandidate]
    ) -> OutreachDraft:
        """A message template for ``brief`` and a "why you" line per suggestion, from their
        quotes."""
        ...


def get_ai_service() -> AIService:
    """The :class:`AIService` selected by ``settings.AI_PROVIDER``.

    Read on every call (implementations are cheap to create and hold no connections), so a
    changed setting, e.g. in a test, takes effect immediately.
    """
    # Imported here: the implementations import this module for the error types.
    if settings.AI_PROVIDER == "fake":
        from app.modules.ai.fake import FakeAIService

        return FakeAIService()

    from app.modules.ai.gemini import GeminiAIService

    return GeminiAIService()
