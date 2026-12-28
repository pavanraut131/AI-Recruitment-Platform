"""``GeminiAIService`` on top of the ``FakeGemini`` fixture (no network).

Pins what the Gemini adapter sends (model, prompt, config), how it reads the answer, how a quota
error (HTTP 429) surfaces as ``AIQuotaExceeded`` at once with Google's retry delay, how texts
are embedded (one ``Content`` each, with the model's prefixes, in batches of 100), and the usage
every call reports.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.modules.ai import gemini, prompts
from app.modules.ai.gemini import GeminiAIService
from app.modules.ai.schemas import (
    ChunkInput,
    ExtractionResult,
    JobBrief,
    JobRequirements,
    Requirement,
)
from app.modules.ai.service import (
    AIConfigurationError,
    AIInvalidOutput,
    AIQuotaExceeded,
    Usage,
    metered,
)
from app.platform import config
from app.platform.config import settings
from tests.fakes import FakeGemini, quota_error

PROFILE = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": None,
    "github_url": None,
    "linkedin_url": None,
    "skills": ["Python", "FastAPI"],
    "education": [{"degree": "BSc", "institution": "Uni", "year": "2015"}],
    "work_experience": [],
    "certifications": [],
    "projects": [],
    "years_of_experience": 6.0,
}

RETRY_INFO_43S = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "43s"}


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record tenacity's waits instead of sleeping (every retried function)."""
    recorded: list[float] = []
    for fn in (
        gemini.extract_candidate_info,
        gemini.score_candidate,
        gemini._embed_batch,
        gemini.answer_agent_call,
    ):
        monkeypatch.setattr(fn.retry, "sleep", recorded.append)  # type: ignore[attr-defined]
    return recorded


def _norm(values: list[float]) -> float:
    return math.sqrt(math.fsum(v * v for v in values))


# ── settings ──────────────────────────────────────────────────


def test_models_are_settings_with_current_defaults() -> None:
    fields = config.Settings.model_fields
    # gemini-2.5-flash was shut down on 2026-12-01 (its requests go to gemini-3.5-flash-lite).
    assert fields["GEMINI_MODEL"].default == "gemini-3.5-flash-lite"
    assert fields["GEMINI_JD_MODEL"].default == "gemini-3.5-flash-lite"
    assert fields["GEMINI_EMBEDDING_MODEL"].default == "gemini-embedding-2"
    assert fields["EMBEDDING_DIMENSIONS"].default == 768
    assert fields["GEMINI_TIMEOUT_SECONDS"].default == 60.0


def test_the_client_is_made_once_per_key_with_a_60s_timeout_and_no_sdk_retries(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "key-1")

    assert gemini._client() is gemini._client()
    [made] = fake_gemini.clients
    assert made["api_key"] == "key-1"
    options: types.HttpOptions = made["http_options"]
    assert options.timeout == 60_000  # milliseconds
    assert options.retry_options == types.HttpRetryOptions(attempts=1)

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "key-2")
    gemini._client()
    assert [c["api_key"] for c in fake_gemini.clients] == ["key-1", "key-2"]


def test_no_client_without_a_key(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    monkeypatch.setattr(settings, "GEMINI_API_KEY", " ")

    with pytest.raises(AIConfigurationError):
        GeminiAIService().extract_profile("resume")

    assert fake_gemini.clients == []
    assert sleeps == []  # a configuration error is not retried


# ── generation ────────────────────────────────────────────────


def test_extract_profile_sends_the_resume_and_parses_the_json(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_with(json.dumps(PROFILE))

    result = GeminiAIService().extract_profile("Jane Doe\nPython developer")

    assert result == ExtractionResult(**PROFILE)
    [call] = fake_gemini.calls
    assert call.model == settings.GEMINI_MODEL
    assert call.prompt == prompts.build_extraction_prompt("Jane Doe\nPython developer")
    assert "---\nJane Doe\nPython developer\n---" in call.prompt
    assert call.config.response_mime_type == "application/json"


def test_requests_set_no_sampling_parameters(fake_gemini: FakeGemini) -> None:
    """Gemini 3 ignores temperature, top_p and top_k, and later models reject them."""
    fake_gemini.respond_with(json.dumps({"score": 50, "summary": "s", "recommendation": "r"}))

    GeminiAIService().extract_profile("resume")
    GeminiAIService().score(ExtractionResult(), JobRequirements(role="Dev"))

    for call in fake_gemini.calls:
        assert call.config.temperature is None
        assert call.config.top_p is None
        assert call.config.top_k is None
        assert call.config.thinking_config is None  # the model's default (minimal on 3.5 Lite)


def test_extract_profile_truncates_long_resumes(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_with("{}")

    GeminiAIService().extract_profile("x" * 20000)

    prompt = fake_gemini.calls[0].prompt
    assert "x" * prompts.MAX_RESUME_CHARS + "\n---" in prompt
    assert "x" * (prompts.MAX_RESUME_CHARS + 1) not in prompt


@pytest.mark.parametrize(
    ("score", "category"),
    [
        (80, "strong_match"),
        (75, "strong_match"),
        (60, "moderate_match"),
        (30, "weak_match"),
        (5, "rejected"),
    ],
)
def test_score_overrides_the_category_from_the_score(
    fake_gemini: FakeGemini, score: float, category: str
) -> None:
    fake_gemini.respond_with(
        json.dumps(
            {"score": score, "category": "strong_match", "summary": "s", "recommendation": "r"}
        )
    )

    result = GeminiAIService().score(
        ExtractionResult(**PROFILE), JobRequirements(role="Backend", required_skills=["Go", "SQL"])
    )

    assert (result.score, result.category) == (score, category)
    [call] = fake_gemini.calls
    assert call.model == settings.GEMINI_MODEL
    assert "Job Role: Backend\nRequired Skills: Go, SQL\n" in call.prompt
    assert json.dumps(PROFILE, indent=2) in call.prompt
    assert call.config.response_mime_type == "application/json"


def test_quota_error_is_raised_at_once_as_ai_quota_exceeded(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.respond_with(quota_error("Resource has been exhausted (e.g. check quota)."))

    with pytest.raises(AIQuotaExceeded, match="quota") as raised:
        GeminiAIService().extract_profile("resume")

    # No retry and no wait here (E0-16, spec §5.5): the pipeline shows quota_exceeded and
    # schedules the retry itself.
    assert len(fake_gemini.calls) == 1
    assert sleeps == []
    assert raised.value.retry_after is None


def test_score_quota_error_is_raised_as_ai_quota_exceeded(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.respond_with(quota_error("quota", RETRY_INFO_43S))

    with pytest.raises(AIQuotaExceeded) as raised:
        GeminiAIService().score(ExtractionResult(), JobRequirements(role="Dev"))

    assert len(fake_gemini.calls) == 1
    assert raised.value.retry_after == 43.0


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        # The google.rpc.RetryInfo detail of the JSON error body
        (
            quota_error(
                "quota",
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure"},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"},
            ),
            17.0,
        ),
        (
            quota_error(
                "quota", {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "2.5s"}
            ),
            2.5,
        ),
        # Only in the message
        (quota_error("You exceeded your quota. Please retry in 31.2s."), 31.2),
        (quota_error("quota"), None),
        # A body that is not Google's JSON error
        (genai_errors.ClientError(429, ["unexpected"]), None),
    ],
)
def test_quota_retry_after_reads_googles_retry_delay(
    error: genai_errors.APIError, expected: float | None
) -> None:
    assert gemini.quota_retry_after(error) == expected


def test_other_errors_are_retried_three_times_and_reraised(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.respond_with("not json")

    with pytest.raises(json.JSONDecodeError):
        GeminiAIService().extract_profile("resume")

    assert len(fake_gemini.calls) == 3
    assert 65 not in sleeps


def test_server_errors_are_retried(fake_gemini: FakeGemini, sleeps: list[float]) -> None:
    fake_gemini.respond_with(genai_errors.ServerError(503, {"error": {"status": "UNAVAILABLE"}}))

    with pytest.raises(genai_errors.ServerError):
        GeminiAIService().extract_profile("resume")

    assert len(fake_gemini.calls) == 3


def test_client_errors_are_not_retried(fake_gemini: FakeGemini, sleeps: list[float]) -> None:
    """An invalid request or a refused key fails the same way every time (Google: don't retry
    400, 402 or 403)."""
    fake_gemini.respond_with(
        genai_errors.ClientError(400, {"error": {"status": "INVALID_ARGUMENT"}})
    )

    with pytest.raises(genai_errors.ClientError):
        GeminiAIService().extract_profile("resume")

    assert len(fake_gemini.calls) == 1
    assert sleeps == []


def test_an_answer_without_text_is_an_error(fake_gemini: FakeGemini, sleeps: list[float]) -> None:
    fake_gemini.respond_with("")

    with pytest.raises(ValueError):
        GeminiAIService().extract_profile("resume")

    assert len(fake_gemini.calls) == 3  # retried, like any invalid answer


async def test_parse_job_description_uses_the_jd_model_and_strips_a_code_fence(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_JD_MODEL", "jd-model")
    fake_gemini.respond_with('```json\n{"role_title": "SRE", "skills": ["Go"]}\n```')

    result = await GeminiAIService().parse_job_description("We need an SRE")

    assert result.model_dump() == {"role_title": "SRE", "seniority": "mid", "skills": ["Go"]}
    [call] = fake_gemini.calls
    assert call.model == "jd-model"
    assert call.prompt == prompts.build_jd_prompt("We need an SRE")


async def test_parse_job_description_without_api_key_does_not_call_gemini(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")

    with pytest.raises(AIConfigurationError, match="^Gemini API key not configured$"):
        await GeminiAIService().parse_job_description("JD")

    assert fake_gemini.calls == []


async def test_parse_job_description_quota_error_is_ai_quota_exceeded(
    fake_gemini: FakeGemini,
) -> None:
    fake_gemini.respond_with(quota_error("quota", RETRY_INFO_43S))

    with pytest.raises(AIQuotaExceeded) as raised:
        await GeminiAIService().parse_job_description("JD")

    assert raised.value.retry_after == 43.0


def test_transcribe_page_images_calls_gemini_once_per_page(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_with("page text")

    text = GeminiAIService().transcribe_page_images([b"png-1", b"png-2"])

    assert text == "page text\npage text"
    prompts_sent: list[Any] = [c.prompt for c in fake_gemini.calls]
    assert prompts_sent == [
        [prompts.OCR_PROMPT, types.Part.from_bytes(data=b"png-1", mime_type="image/png")],
        [prompts.OCR_PROMPT, types.Part.from_bytes(data=b"png-2", mime_type="image/png")],
    ]
    assert {c.model for c in fake_gemini.calls} == {settings.GEMINI_MODEL}


def test_transcribe_quota_error_is_raised_as_ai_quota_exceeded(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_with(quota_error())

    with pytest.raises(AIQuotaExceeded):
        GeminiAIService().transcribe_page_images([b"png"])


# ── embeddings ────────────────────────────────────────────────


def test_embed_documents_sends_one_content_per_text_and_gets_one_vector_each(
    fake_gemini: FakeGemini,
) -> None:
    texts = ["Python and FastAPI", "Java and Spring", "Go and Kubernetes"]

    embeddings = GeminiAIService().embed_documents(texts, ["skills", "experience", None])

    [call] = fake_gemini.embed_calls  # one request
    assert call.model == "gemini-embedding-2"
    assert all(isinstance(c, types.Content) for c in call.contents)
    assert call.texts() == [
        "title: skills | text: Python and FastAPI",
        "title: experience | text: Java and Spring",
        "title: none | text: Go and Kubernetes",
    ]
    assert call.config.output_dimensionality == 768
    assert call.config.task_type is None  # gemini-embedding-2 rejects it; prefixes instead
    # N texts, N different vectors (several texts in one Content would give one, aggregated)
    assert len(embeddings) == 3
    assert len({tuple(e.values) for e in embeddings}) == 3
    for embedding in embeddings:
        assert embedding.model == "gemini-embedding-2@768"
        assert len(embedding.values) == 768
        assert _norm(embedding.values) == pytest.approx(1.0)


def test_the_fake_api_aggregates_plain_strings_into_one_vector(fake_gemini: FakeGemini) -> None:
    """What the test above guards against: the SDK folds a list of strings into one Content,
    and gemini-embedding-2 answers one vector for it (Google's embeddings guide)."""
    client: Any = fake_gemini.Client()

    response = client.models.embed_content(model="gemini-embedding-2", contents=["a", "b", "c"])

    assert len(response.embeddings) == 1


def test_embed_documents_without_titles(fake_gemini: FakeGemini) -> None:
    GeminiAIService().embed_documents(["a", "b"])

    assert fake_gemini.embed_calls[0].texts() == ["title: none | text: a", "title: none | text: b"]


def test_embed_documents_sends_at_most_100_texts_per_request(fake_gemini: FakeGemini) -> None:
    texts = [f"chunk {i}" for i in range(250)]

    embeddings = GeminiAIService().embed_documents(texts)

    assert [len(c.contents) for c in fake_gemini.embed_calls] == [100, 100, 50]
    assert len(embeddings) == 250
    # In order: the vector of text i is the one the API gave for text i.
    alone = GeminiAIService().embed_documents([texts[137]])
    assert embeddings[137] == alone[0]


def test_embed_documents_of_nothing_makes_no_call(fake_gemini: FakeGemini) -> None:
    assert GeminiAIService().embed_documents([]) == []
    assert fake_gemini.embed_calls == []


def test_embed_documents_needs_a_title_per_text(fake_gemini: FakeGemini) -> None:
    with pytest.raises(ValueError, match="2 titles for 1 texts"):
        GeminiAIService().embed_documents(["a"], ["x", "y"])


def test_embed_query_uses_the_query_prefix(fake_gemini: FakeGemini) -> None:
    embedding = GeminiAIService().embed_query("senior python engineer")

    [call] = fake_gemini.embed_calls
    assert call.texts() == ["task: search result | query: senior python engineer"]
    assert embedding.model == GeminiAIService().embedding_model == "gemini-embedding-2@768"
    assert _norm(embedding.values) == pytest.approx(1.0)


def test_embedding_settings_are_used(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSIONS", 1536)

    embedding = GeminiAIService().embed_query("q")

    assert fake_gemini.embed_calls[0].model == "gemini-embedding-001"
    assert fake_gemini.embed_calls[0].config.output_dimensionality == 1536
    assert (embedding.model, len(embedding.values)) == ("gemini-embedding-001@1536", 1536)


def test_embedding_quota_error_is_raised_at_once(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.embed_error = quota_error("quota", RETRY_INFO_43S)

    with pytest.raises(AIQuotaExceeded) as raised:
        GeminiAIService().embed_documents(["a"])

    assert raised.value.retry_after == 43.0
    assert len(fake_gemini.embed_calls) == 1
    assert sleeps == []


def test_a_wrong_number_of_vectors_is_an_error(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    requests: list[Any] = []

    def one_vector(model: str, contents: Any, config: Any) -> types.EmbedContentResponse:
        requests.append(contents)
        return types.EmbedContentResponse(embeddings=[types.ContentEmbedding(values=[1.0] * 768)])

    monkeypatch.setattr(fake_gemini, "embed", one_vector)

    with pytest.raises(ValueError, match="1 embeddings for 2 inputs"):
        GeminiAIService().embed_documents(["a", "b"])

    assert len(requests) == 3  # retried, like any invalid answer


# ── usage ─────────────────────────────────────────────────────


def test_generation_reports_its_usage(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_with(json.dumps(PROFILE))
    fake_gemini.usage = (1200, 300, 40)

    with metered() as meter:
        GeminiAIService().extract_profile("resume")

    # Thinking tokens are billed as output.
    assert meter.records == [
        Usage(model=settings.GEMINI_MODEL, input_tokens=1200, output_tokens=340)
    ]


def test_every_attempt_is_reported(fake_gemini: FakeGemini, sleeps: list[float]) -> None:
    fake_gemini.respond_with("not json")

    with metered() as meter, pytest.raises(json.JSONDecodeError):
        GeminiAIService().extract_profile("resume")

    assert meter.total.calls == 3  # each attempt was billed


async def test_job_description_parsing_reports_its_usage(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_JD_MODEL", "jd-model")
    fake_gemini.respond_with('{"role_title": "SRE"}')

    with metered() as meter:
        await GeminiAIService().parse_job_description("JD")

    assert meter.records == [Usage(model="jd-model", input_tokens=11, output_tokens=10)]


def test_embeddings_report_their_tokens_per_request(fake_gemini: FakeGemini) -> None:
    fake_gemini.embedding_tokens = 900

    with metered() as meter:
        GeminiAIService().embed_documents([f"t{i}" for i in range(150)])

    assert meter.records == [Usage(model="gemini-embedding-2", embedding_tokens=900)] * 2
    assert meter.total == Usage(model="gemini-embedding-2", embedding_tokens=1800, calls=2)


def test_embedding_tokens_fall_back_to_the_per_vector_statistics() -> None:
    response = types.EmbedContentResponse(
        embeddings=[
            types.ContentEmbedding(
                values=[1.0], statistics=types.ContentEmbeddingStatistics(token_count=4.0)
            ),
            types.ContentEmbedding(
                values=[1.0], statistics=types.ContentEmbeddingStatistics(token_count=6.0)
            ),
        ]
    )

    assert gemini._embedding_tokens(response) == 10
    assert gemini._embedding_tokens(types.EmbedContentResponse(embeddings=[])) == 0


# ── the agent's calls (E8-03) ─────────────────────────────────

BRIEF = JobBrief(
    role="Backend Engineer",
    must_haves=[Requirement(id="m1", text="Python", kind="skill")],
)
BRIEF_ANSWER = json.dumps(
    {"must_haves": [{"text": "Python", "kind": "skill"}], "seniority": "senior", "min_years": 5}
)


def test_agent_calls_use_the_agent_model_with_the_schema_as_structured_output(
    fake_gemini: FakeGemini, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GEMINI_AGENT_MODEL", "agent-model")
    fake_gemini.respond_with(BRIEF_ANSWER)

    brief = GeminiAIService().brief_job("Backend Engineer", "Python APIs.", ["Python"])

    assert brief.must_haves == [Requirement(id="m1", text="Python", kind="skill")]
    assert brief.seniority == "senior"
    [call] = fake_gemini.calls
    assert call.model == "agent-model"
    assert call.config.response_mime_type == "application/json"
    schema = call.config.response_json_schema
    assert set(schema["properties"]) >= {"must_haves", "nice_to_haves", "ignored"}
    assert "Python APIs." in call.prompt


def test_the_agent_model_defaults_to_flash_lite() -> None:
    assert config.Settings.model_fields["GEMINI_AGENT_MODEL"].default == "gemini-3.5-flash-lite"


def test_agent_calls_report_their_prompt_version(fake_gemini: FakeGemini) -> None:
    fake_gemini.usage = (100, 20, 5)
    fake_gemini.respond_with(BRIEF_ANSWER)

    with metered() as meter:
        GeminiAIService().brief_job("Backend Engineer", None, ["Python"])

    assert meter.records == [
        Usage(
            model=settings.GEMINI_AGENT_MODEL,
            input_tokens=100,
            output_tokens=25,
            prompt_version="brief_job/1",
        )
    ]


def test_an_invalid_agent_answer_gets_one_repair_request(fake_gemini: FakeGemini) -> None:
    fake_gemini.respond_in_turn("not json", json.dumps({"queries": [{"text": "Python APIs"}]}))

    with metered() as meter:
        queries = GeminiAIService().plan_queries(BRIEF)

    assert [q.text for q in queries] == ["Python APIs"]
    first, repair = fake_gemini.calls
    assert repair.prompt.startswith(first.prompt)
    assert "not a valid JSON object" in repair.prompt
    assert len(meter.records) == 2  # both requests are paid for


def test_an_agent_answer_invalid_twice_raises_ai_invalid_output(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.respond_with(json.dumps({"verdicts": [{"requirement_id": "m1", "verdict": "yes"}]}))

    with pytest.raises(AIInvalidOutput, match="assess_candidate"):
        GeminiAIService().assess_candidate(
            BRIEF, "C1", [ChunkInput(id="c1", section="skills", text="Python")]
        )

    assert len(fake_gemini.calls) == 2  # the answer and its repair; tenacity doesn't retry it
    assert sleeps == []


def test_an_agent_quota_error_is_raised_at_once(
    fake_gemini: FakeGemini, sleeps: list[float]
) -> None:
    fake_gemini.respond_with(quota_error("Quota exceeded", RETRY_INFO_43S))

    with pytest.raises(AIQuotaExceeded) as caught:
        GeminiAIService().draft_outreach(BRIEF, [])

    assert caught.value.retry_after == 43.0
    assert len(fake_gemini.calls) == 1
    assert sleeps == []


def test_a_transient_agent_error_is_retried(fake_gemini: FakeGemini, sleeps: list[float]) -> None:
    fake_gemini.respond_in_turn(
        genai_errors.ServerError(503, {"error": {"code": 503}}), BRIEF_ANSWER
    )

    GeminiAIService().brief_job("Backend Engineer", None, ["Python"])

    assert len(fake_gemini.calls) == 2
    assert len(sleeps) == 1
