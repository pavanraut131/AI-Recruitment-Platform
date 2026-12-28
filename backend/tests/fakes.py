"""In-memory stand-ins for external services, installed by autouse fixtures in ``conftest.py``.

- :class:`CeleryRecorder` records task dispatch instead of sending it to a broker.
- :class:`InMemoryStorage` replaces the MinIO functions in ``app.platform.storage``.
- :class:`FakeGemini` replaces ``google.genai.Client``.
- :class:`FakeRedis` gives every ``redis.Redis.from_url`` / ``redis.asyncio.Redis.from_url`` call a
  fakeredis client on one shared in-memory server, so pub/sub works across sync and async clients.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import fakeredis
from botocore.exceptions import ClientError
from google.genai import errors as genai_errors
from google.genai import types


# ── Celery ────────────────────────────────────────────────────
@dataclass
class CeleryCall:
    """One recorded ``apply_async`` / ``delay`` call.

    Has an ``id`` so code that reads ``result.id`` from the returned value keeps working.
    """

    task: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    options: dict[str, Any]
    id: str


@dataclass
class CeleryRecorder:
    calls: list[CeleryCall] = field(default_factory=list)

    def record(
        self,
        task: str,
        args: Any = None,
        kwargs: Any = None,
        task_id: str | None = None,
        **options: Any,
    ) -> CeleryCall:
        call = CeleryCall(
            task=task,
            args=tuple(args or ()),
            kwargs=dict(kwargs or {}),
            options=options,
            id=task_id or str(uuid.uuid4()),
        )
        self.calls.append(call)
        return call

    def for_task(self, name: str) -> list[CeleryCall]:
        """Calls for one task, by its registered name, e.g. ``tasks.EXTRACT_TASK_NAME``."""
        return [c for c in self.calls if c.task == name]

    def __len__(self) -> int:
        return len(self.calls)


# ── Object storage (MinIO) ────────────────────────────────────
@dataclass
class StoredObject:
    body: bytes
    content_type: str
    last_modified: datetime = field(default_factory=lambda: datetime.now(UTC))


class InMemoryStorage:
    """Same function signatures and observable behaviour as ``app.platform.storage``."""

    def __init__(self, bucket: str) -> None:
        self.bucket = bucket
        self.objects: dict[str, StoredObject] = {}
        self.bucket_ensured = False

    def ensure_bucket_exists(self) -> None:
        self.bucket_ensured = True

    def upload_file(
        self, file_bytes: bytes, object_key: str, content_type: str = "application/pdf"
    ) -> str:
        self.objects[object_key] = StoredObject(bytes(file_bytes), content_type)
        return object_key

    def download_file(self, object_key: str) -> bytes:
        try:
            return self.objects[object_key].body
        except KeyError:
            # Same error type and code boto3 raises for a missing key.
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "The specified key does not exist."}},
                "GetObject",
            ) from None

    def copy_file(self, source_key: str, object_key: str) -> str:
        source = self.objects.get(source_key)
        if source is None:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "The specified key does not exist."}},
                "CopyObject",
            )
        self.objects[object_key] = StoredObject(source.body, source.content_type)
        return object_key

    def delete_file(self, object_key: str) -> None:
        # S3/MinIO DeleteObject succeeds for missing keys too.
        self.objects.pop(object_key, None)

    def list_objects(self, prefix: str = "") -> dict[str, datetime]:
        return {k: o.last_modified for k, o in self.objects.items() if k.startswith(prefix)}

    def get_presigned_url(self, object_key: str, expires_in: int = 3600) -> str:
        return f"http://storage.test/{self.bucket}/{object_key}?X-Amz-Expires={expires_in}"


# ── Gemini (google.genai) ─────────────────────────────────────
class GeminiNotConfiguredError(RuntimeError):
    """Raised when code under test calls Gemini but the test did not script a response."""


@dataclass
class GeminiCall:
    """One ``generate_content`` call: ``prompt`` is the ``contents`` argument as sent."""

    model: str
    prompt: Any
    config: Any = None


@dataclass
class EmbedCall:
    """One ``embed_content`` call (one HTTP request): ``contents`` as sent."""

    model: str
    contents: Any
    config: Any = None

    def texts(self) -> list[str]:
        """The text of each ``Content`` sent (a plain string counts as its own text)."""
        return [_content_text(c) for c in self.contents]


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.text or "" for part in content.parts or [])


def fake_vector(text: str, dimensions: int) -> list[float]:
    """A deterministic, *unnormalised* stand-in for a Gemini embedding of ``text``."""
    digest = hashlib.sha256(text.encode()).digest()
    return [float(digest[i % len(digest)] - 128 + (i % 7)) for i in range(dimensions)]


class FakeGemini:
    """Scriptable stand-in for ``google.genai.Client`` (installed by the autouse ``fake_gemini``).

    Generation (``client.models.generate_content`` and ``client.aio.models.generate_content``):
    ``respond_with(text)`` makes later calls answer ``text``; ``respond_with(exc)`` makes them
    raise ``exc``; ``respond_in_turn(a, b, ...)`` answers the next calls in order first (a repair
    attempt after an invalid answer, E8-03). Until a response is scripted every call raises
    :class:`GeminiNotConfiguredError`, so an unexpected AI call fails loudly instead of reaching
    the network. Answers are real ``google.genai.types.GenerateContentResponse`` objects with
    ``usage`` as their token counts (prompt, candidates, thoughts).

    Embeddings (``client.models.embed_content``) answer like the API: one vector per ``Content``
    in ``contents`` (:func:`fake_vector` of its text), but **one aggregated vector** for a list
    of plain strings, which the SDK folds into a single ``Content``; ``embed_error`` makes them
    raise instead. Every call is recorded in ``calls`` / ``embed_calls``, every client created in
    ``clients`` (its keyword arguments).
    """

    def __init__(self) -> None:
        self.calls: list[GeminiCall] = []
        self.embed_calls: list[EmbedCall] = []
        self.clients: list[dict[str, Any]] = []
        self.usage: tuple[int, int, int] = (11, 7, 3)
        self.embedding_tokens: int | None = 5
        self.embed_error: BaseException | None = None
        self._turns: list[str | BaseException] = []
        self._response: str | BaseException = GeminiNotConfiguredError(
            "Gemini was called but the test did not script a response (fake_gemini.respond_with)"
        )

    def respond_with(self, response: str | BaseException) -> None:
        self._response = response

    def respond_in_turn(self, *responses: str | BaseException) -> None:
        """The next calls answer ``responses`` in order; after them, ``respond_with``'s."""
        self._turns.extend(responses)

    def Client(self, **kwargs: Any) -> FakeGeminiClient:  # noqa: N802
        self.clients.append(kwargs)
        return FakeGeminiClient(self)

    def answer(self, model: str, contents: Any, config: Any) -> types.GenerateContentResponse:
        self.calls.append(GeminiCall(model=model, prompt=contents, config=config))
        response = self._turns.pop(0) if self._turns else self._response
        if isinstance(response, BaseException):
            raise response
        prompt_tokens, candidate_tokens, thought_tokens = self.usage
        return types.GenerateContentResponse(
            candidates=[
                types.Candidate(
                    content=types.Content(role="model", parts=[types.Part(text=response)]),
                    finish_reason=types.FinishReason.STOP,
                )
            ],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=prompt_tokens,
                candidates_token_count=candidate_tokens,
                thoughts_token_count=thought_tokens,
            ),
        )

    def embed(self, model: str, contents: Any, config: Any) -> types.EmbedContentResponse:
        self.embed_calls.append(EmbedCall(model=model, contents=contents, config=config))
        if self.embed_error is not None:
            raise self.embed_error
        dimensions = config.output_dimensionality if config else 3072
        if all(isinstance(c, str) for c in contents):
            texts = [" ".join(contents)]  # the SDK sends a list of strings as one Content
        else:
            texts = [_content_text(c) for c in contents]
        return types.EmbedContentResponse(
            embeddings=[
                types.ContentEmbedding(values=fake_vector(text, dimensions)) for text in texts
            ],
            usage_metadata=(
                types.UsageMetadata(prompt_token_count=self.embedding_tokens)
                if self.embedding_tokens is not None
                else None
            ),
        )


class FakeGeminiClient:
    def __init__(self, fake: FakeGemini) -> None:
        self.models = _FakeModels(fake)
        self.aio = SimpleNamespace(models=_FakeAsyncModels(fake))


class _FakeModels:
    def __init__(self, fake: FakeGemini) -> None:
        self._fake = fake

    def generate_content(
        self, *, model: str, contents: Any, config: Any = None
    ) -> types.GenerateContentResponse:
        return self._fake.answer(model, contents, config)

    def embed_content(
        self, *, model: str, contents: Any, config: Any = None
    ) -> types.EmbedContentResponse:
        return self._fake.embed(model, contents, config)


class _FakeAsyncModels:
    def __init__(self, fake: FakeGemini) -> None:
        self._fake = fake

    async def generate_content(
        self, *, model: str, contents: Any, config: Any = None
    ) -> types.GenerateContentResponse:
        return self._fake.answer(model, contents, config)

    async def embed_content(
        self, *, model: str, contents: Any, config: Any = None
    ) -> types.EmbedContentResponse:
        return self._fake.embed(model, contents, config)


def quota_error(
    message: str = "Resource has been exhausted", *details: Any
) -> genai_errors.ClientError:
    """The SDK's error for an HTTP 429 with this JSON body (as Google sends it)."""
    return genai_errors.ClientError(
        429,
        {
            "error": {
                "code": 429,
                "message": message,
                "status": "RESOURCE_EXHAUSTED",
                "details": list(details),
            }
        },
    )


# ── Redis ─────────────────────────────────────────────────────
class FakeRedis:
    """One in-memory Redis server per test; hands out sync and async fakeredis clients for it.

    Set ``server.connected = False`` to simulate Redis being down (commands raise
    ``redis.exceptions.ConnectionError``).
    """

    def __init__(self) -> None:
        self.server = fakeredis.FakeServer()

    def sync_client(self, url: str = "", **kwargs: Any) -> fakeredis.FakeRedis:
        return fakeredis.FakeRedis(server=self.server, **kwargs)

    def async_client(self, url: str = "", **kwargs: Any) -> fakeredis.FakeAsyncRedis:
        return fakeredis.FakeAsyncRedis(server=self.server, **kwargs)
