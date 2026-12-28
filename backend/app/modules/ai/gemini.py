"""Google Gemini implementation of :class:`~app.modules.ai.service.AIService`.

The only place in the app that imports ``google.*`` (import-linter enforces it). On Google's
``google-genai`` SDK since E6-01 (before: the archived ``google-generativeai``), with the
behaviour E0-10 and E0-16 recorded:

- Extraction and scoring use ``settings.GEMINI_MODEL`` with JSON output, and retry transient
  errors with tenacity, up to 3 attempts with exponential backoff. A client error (HTTP 4xx other
  than 408, e.g. an invalid request or a refused key) is not retried: it would fail again.
- A quota / rate-limit error (HTTP 429 ``RESOURCE_EXHAUSTED``) is **not** retried here (E0-16,
  spec §5.5). It becomes :class:`~app.modules.ai.service.AIQuotaExceeded` at once, carrying
  Google's retry delay (``retry_after``) when the error has one; the pipeline schedules the retry.
  The SDK's own retries are switched off (``HttpRetryOptions(attempts=1)``), so it cannot retry a
  429 behind our back either.
- Job description parsing uses ``settings.GEMINI_JD_MODEL`` (before E6-01 a fixed
  ``gemini-2.5-flash``, shut down on 2026-12-01), needs ``GEMINI_API_KEY`` (else
  :class:`~app.modules.ai.service.AIConfigurationError`), strips a Markdown code fence from the
  answer and falls back to defaults for missing keys.
- Scoring overrides the model's category with the one its score implies.
- Embeddings (E6-01, spec EPIC-06-08 §6.2) use ``settings.GEMINI_EMBEDDING_MODEL`` at
  ``settings.EMBEDDING_DIMENSIONS``, with the model's document and query prefixes
  (gemini-embedding-2 takes no ``task_type``), one ``Content`` per text (several texts in one
  ``Content`` give one aggregated vector), at most :data:`MAX_EMBEDDING_BATCH` per request.
- The agent's four calls (E8-03) use ``settings.GEMINI_AGENT_MODEL`` with structured output:
  JSON with the call's schema as ``response_json_schema``. Each request is retried like
  extraction (transient errors, 3 attempts); parsing, the repair attempt and cleaning the answer
  are shared with the fake (:mod:`app.modules.ai.agent_calls`).
- Every request times out after ``settings.GEMINI_TIMEOUT_SECONDS`` (60 s).
- Every response's token counts are reported as a :class:`~app.modules.ai.service.Usage`.

Gemini 3 models (``gemini-3.5-flash-lite``, the default since E6-01) ignore ``temperature``,
``top_p`` and ``top_k`` and Google will reject them in later models, so no request sets them
(extraction and scoring used to send 0.1 and 0.2). Thinking is left at the model's default
(``minimal`` on 3.5 Flash-Lite), which suits extraction; ``thinking_level`` is not sent, because
Gemini 2.5 models don't take it.

One ``genai.Client`` per API key and timeout, created on first use (so importing this module has
no side effects) and reused, since it holds the HTTP connection pool. Tests replace
``google.genai.Client`` (``tests.fakes.FakeGemini``) and empty :data:`_clients`.
"""

import json
import math
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import structlog
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.modules.ai import agent_calls, prompts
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
from app.modules.ai.service import (
    AIConfigurationError,
    AIError,
    AIQuotaExceeded,
    Usage,
    record_usage,
)
from app.platform.config import settings

logger = structlog.get_logger()

# Inputs per batchEmbedContents request. 100 is the limit Google documented for its batch embedding
# requests; the current reference states none, so this stays on the safe side (spec §6.2).
MAX_EMBEDDING_BATCH = 100

# The clients made so far, by (API key, timeout in ms); see _client.
_clients: dict[tuple[str, int], genai.Client] = {}


def _client() -> genai.Client:
    """The SDK client for ``settings.GEMINI_API_KEY``, created on first use.

    :class:`AIConfigurationError` without a key. Settings validation guarantees one when
    ``AI_PROVIDER=gemini``; the check is for callers that use this adapter anyway.
    """
    key = (settings.GEMINI_API_KEY or "").strip()
    if not key:
        raise AIConfigurationError("Gemini API key not configured")
    timeout_ms = round(settings.GEMINI_TIMEOUT_SECONDS * 1000)
    client = _clients.get((key, timeout_ms))
    if client is None:
        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                timeout=timeout_ms,
                # No retries inside the SDK: tenacity below retries transient errors, and a
                # quota error must reach the pipeline at once (E0-16).
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        _clients[(key, timeout_ms)] = client
    return client


# ── errors ────────────────────────────────────────────────────


def _is_quota_error(exc: BaseException) -> bool:
    return isinstance(exc, genai_errors.APIError) and exc.code == 429


def _is_transient(exc: BaseException) -> bool:
    """Worth another attempt: not our own errors (quota, configuration), and not a client error
    the API would give again (4xx), except a request timeout (408)."""
    if isinstance(exc, AIError):
        return False
    if isinstance(exc, genai_errors.ClientError):
        return exc.code == 408
    return True


# Transient failures (network, timeouts, 5xx, invalid model output, ...) are retried here, up to 3
# attempts with exponential backoff. A quota error is not: it surfaces at once as AIQuotaExceeded,
# so the pipeline can show it and schedule its own retry (spec §5.5).
_retry_transient_errors = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception(_is_transient),
    reraise=True,
)

# When the structured RetryInfo detail is missing: the delay in the message text, e.g. "Please
# retry in 43.2s." or "retryDelay": "43s".
_RETRY_DELAY_PATTERNS = (
    re.compile(r"retry in (\d+(?:\.\d+)?)\s*s", re.IGNORECASE),
    re.compile(r"retryDelay\W+(\d+(?:\.\d+)?)s"),
)


def _error_details(exc: genai_errors.APIError) -> list[Any]:
    """The ``error.details`` list of the API's JSON error body (``google.rpc.Status``)."""
    body = exc.details
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict) and isinstance(error.get("details"), list):
            return list(error["details"])
    return []


def quota_retry_after(exc: genai_errors.APIError) -> float | None:
    """The delay (seconds) Google asks for before retrying, if the error carries one.

    Read from the ``google.rpc.RetryInfo`` detail (``{"@type": ".../google.rpc.RetryInfo",
    "retryDelay": "43s"}``), else from the message text. ``None`` when there is none.
    """
    for detail in _error_details(exc):
        if isinstance(detail, dict):
            raw = detail.get("retryDelay")
            if isinstance(raw, str) and raw.endswith("s"):
                try:
                    seconds = float(raw[:-1])
                except ValueError:
                    continue
                if seconds > 0:
                    return seconds
    text = f"{exc.message or ''} {exc}"
    for pattern in _RETRY_DELAY_PATTERNS:
        match = pattern.search(text)
        if match:
            return float(match.group(1))
    return None


@contextmanager
def _quota_errors() -> Iterator[None]:
    """Turn the API's quota error (HTTP 429) into :class:`AIQuotaExceeded`."""
    try:
        yield
    except genai_errors.APIError as e:
        if _is_quota_error(e):
            raise AIQuotaExceeded(str(e), retry_after=quota_retry_after(e)) from e
        raise


# ── generation ────────────────────────────────────────────────


def _record_generation(
    model: str, response: types.GenerateContentResponse, prompt_version: str = ""
) -> None:
    meta = response.usage_metadata
    if meta is None:
        record_usage(Usage(model=model, prompt_version=prompt_version))
        return
    record_usage(
        Usage(
            model=model,
            input_tokens=meta.prompt_token_count or 0,
            # Thinking tokens are billed as output.
            output_tokens=(meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0),
            prompt_version=prompt_version,
        )
    )


def _text(response: types.GenerateContentResponse) -> str:
    """The answer's text; an error (retried) when there is none, e.g. a blocked answer."""
    text = response.text
    if text is None:
        reason = response.candidates[0].finish_reason if response.candidates else None
        raise ValueError(f"Gemini returned no text (finish_reason={reason})")
    return text.strip()


def _generate(model: str, contents: Any, config: types.GenerateContentConfig | None) -> str:
    with _quota_errors():
        response = _client().models.generate_content(model=model, contents=contents, config=config)
    _record_generation(model, response)
    return _text(response)


def _json_output() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(response_mime_type="application/json")


def category_for_score(score: float) -> str:
    """The category a score implies (the scoring prompt's rules)."""
    if score >= 75:
        return "strong_match"
    if score >= 50:
        return "moderate_match"
    if score >= 25:
        return "weak_match"
    return "rejected"


@_retry_transient_errors
def extract_candidate_info(resume_text: str) -> ExtractionResult:
    """Call Gemini to extract structured candidate info from raw resume text."""
    raw = _generate(
        settings.GEMINI_MODEL, prompts.build_extraction_prompt(resume_text), _json_output()
    )
    logger.debug("gemini_extraction_response", length=len(raw))

    data = json.loads(raw)
    return ExtractionResult(**data)


@_retry_transient_errors
def score_candidate(
    candidate_profile: dict[str, Any],
    role: str,
    required_skills: list[str],
) -> ScoringResult:
    """Call Gemini to score and classify a candidate against a job role."""
    raw = _generate(
        settings.GEMINI_MODEL,
        prompts.build_scoring_prompt(candidate_profile, role, required_skills),
        _json_output(),
    )
    logger.debug("gemini_scoring_response", length=len(raw))

    data = json.loads(raw)

    # Enforce category based on score if Gemini drifts
    data["category"] = category_for_score(float(data.get("score", 0)))

    return ScoringResult(**data)


@_retry_transient_errors
def answer_agent_call(call: agent_calls.ModelCall) -> str:
    """One agent request (E8-03): structured JSON output with the call's schema. Its answer is
    parsed, repaired once if need be and cleaned by :mod:`app.modules.ai.agent_calls`."""
    model = settings.GEMINI_AGENT_MODEL
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_json_schema=call.output.model_json_schema(),
    )
    with _quota_errors():
        response = _client().models.generate_content(
            model=model, contents=call.prompt, config=config
        )
    _record_generation(model, response, call.version)
    raw = _text(response)
    logger.debug("gemini_agent_response", call=call.name, attempt=call.attempt, length=len(raw))
    return raw


# ── embeddings ────────────────────────────────────────────────


def document_input(text: str, title: str | None) -> str:
    """gemini-embedding-2's retrieval-document prefix (it takes no ``task_type``)."""
    return f"title: {title or 'none'} | text: {text}"


def query_input(text: str) -> str:
    """gemini-embedding-2's search-query prefix."""
    return f"task: search result | query: {text}"


def embedding_model_name() -> str:
    """The name stored with each vector: the model and its dimensions."""
    return f"{settings.GEMINI_EMBEDDING_MODEL}@{settings.EMBEDDING_DIMENSIONS}"


def _unit(values: Sequence[float]) -> list[float]:
    """``values`` scaled to length 1. gemini-embedding-2 normalises truncated vectors itself;
    this keeps the guarantee for any model (gemini-embedding-001 does not)."""
    norm = math.sqrt(math.fsum(v * v for v in values))
    if norm == 0:
        raise ValueError("Gemini returned a zero vector")
    return [v / norm for v in values]


def _embedding_tokens(response: types.EmbedContentResponse) -> int:
    """The request's input tokens: the response's usage, else the per-vector statistics."""
    if response.usage_metadata and response.usage_metadata.prompt_token_count:
        return response.usage_metadata.prompt_token_count
    return round(
        sum(
            (e.statistics.token_count or 0) if e.statistics else 0
            for e in response.embeddings or []
        )
    )


@_retry_transient_errors
def _embed_batch(inputs: Sequence[str]) -> list[Embedding]:
    """One request: one ``Content`` per input, so one vector per input."""
    model = settings.GEMINI_EMBEDDING_MODEL
    dimensions = settings.EMBEDDING_DIMENSIONS
    with _quota_errors():
        response = _client().models.embed_content(
            model=model,
            contents=[types.Content(parts=[types.Part.from_text(text=text)]) for text in inputs],
            config=types.EmbedContentConfig(output_dimensionality=dimensions),
        )
    record_usage(Usage(model=model, embedding_tokens=_embedding_tokens(response)))

    vectors = [e.values or [] for e in response.embeddings or []]
    if len(vectors) != len(inputs):
        raise ValueError(f"Gemini returned {len(vectors)} embeddings for {len(inputs)} inputs")
    if any(len(v) != dimensions for v in vectors):
        raise ValueError(f"Gemini returned embeddings that are not {dimensions}-dimensional")
    name = embedding_model_name()
    return [Embedding(values=_unit(v), model=name) for v in vectors]


class GeminiAIService:
    """:class:`~app.modules.ai.service.AIService` backed by Google Gemini."""

    @property
    def embedding_model(self) -> str:
        return embedding_model_name()

    def extract_profile(self, text: str) -> ExtractionResult:
        return extract_candidate_info(text)

    def score(self, profile: ExtractionResult, requirements: JobRequirements) -> ScoringResult:
        # Without the summary (E6-02): it is for the search index, and the scoring prompt's
        # profile stays what it was.
        return score_candidate(
            profile.model_dump(exclude={"summary"}),
            requirements.role,
            requirements.required_skills,
        )

    async def parse_job_description(self, text: str) -> JDParseResult:
        if not settings.GEMINI_API_KEY:
            raise AIConfigurationError("Gemini API key not configured")

        model = settings.GEMINI_JD_MODEL
        with _quota_errors():
            response = await _client().aio.models.generate_content(
                model=model, contents=prompts.build_jd_prompt(text)
            )
        _record_generation(model, response)
        answer = _text(response)
        if answer.startswith("```json"):
            answer = answer[7:]
        if answer.endswith("```"):
            answer = answer[:-3]

        data = json.loads(answer.strip())
        return JDParseResult(
            role_title=data.get("role_title", "Unknown Role"),
            seniority=data.get("seniority", "mid"),
            skills=data.get("skills", []),
        )

    def transcribe_page_images(self, images: Sequence[bytes]) -> str:
        # No retries here (there never were); the extract task retries the whole step.
        return "\n".join(
            _generate(
                settings.GEMINI_MODEL,
                [prompts.OCR_PROMPT, types.Part.from_bytes(data=image, mime_type="image/png")],
                None,
            )
            for image in images
        )

    def embed_documents(
        self, texts: Sequence[str], titles: Sequence[str | None] | None = None
    ) -> list[Embedding]:
        if titles is not None and len(titles) != len(texts):
            raise ValueError(f"{len(titles)} titles for {len(texts)} texts")
        inputs = [
            document_input(text, titles[i] if titles is not None else None)
            for i, text in enumerate(texts)
        ]
        embeddings: list[Embedding] = []
        for start in range(0, len(inputs), MAX_EMBEDDING_BATCH):
            embeddings += _embed_batch(inputs[start : start + MAX_EMBEDDING_BATCH])
        return embeddings

    def embed_query(self, text: str) -> Embedding:
        [embedding] = _embed_batch([query_input(text)])
        return embedding

    def brief_job(
        self, role: str, description: str | None, required_skills: Sequence[str]
    ) -> JobBrief:
        return agent_calls.brief_job(answer_agent_call, role, description, required_skills)

    def plan_queries(
        self, brief: JobBrief, feedback: Sequence[str] = (), tried: Sequence[str] = ()
    ) -> list[PlannedQuery]:
        return agent_calls.plan_queries(answer_agent_call, brief, feedback, tried)

    def assess_candidate(
        self, brief: JobBrief, label: str, chunks: Sequence[ChunkInput]
    ) -> CandidateAssessment:
        return agent_calls.assess_candidate(answer_agent_call, brief, label, chunks)

    def draft_outreach(
        self, brief: JobBrief, suggestions: Sequence[OutreachCandidate]
    ) -> OutreachDraft:
        return agent_calls.draft_outreach(answer_agent_call, brief, suggestions)
