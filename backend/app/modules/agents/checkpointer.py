"""The agents' checkpointer (spec EPIC-06-08 §7.1, ADR 0014): LangGraph's ``PostgresSaver`` on
one psycopg connection per task, under the agency's row-level security.

**One connection per task, with a session-level setting.** :func:`open_for` opens a psycopg 3
connection (``autocommit``, ``dict_row``, ``prepare_threshold=0``, as the saver needs), sets
``app.agency_id`` on it **for the session** (``set_config(…, false)``) and closes it when the
block ends, on every path. The saver runs each statement in autocommit, so the transaction-local
``SET LOCAL`` the rest of the backend uses (``app.platform.tenancy``) would not outlast one
statement. A session-level setting is safe here, and only here, because the connection is never
pooled or reused: it dies with the block. That is the one reasoned exception of
``tests/tenancy/test_no_session_level_setting.py``. Open it inside the task, never at import or
before the worker forks.

**Tenant isolation.** A thread id is ``{agency_id}:{run_id}`` (:func:`thread_id`). Each
checkpoint table has ``agency_id`` generated from that prefix and the standard tenant policy,
so this connection reads and writes only its agency's threads: another agency's thread reads as
empty, and writing one fails the policy's ``WITH CHECK``.

**Serialisation.** Values go through :class:`StrictEncryptedSerializer`: LangGraph's
``EncryptedSerializer`` with AES-256-GCM (``CHECKPOINT_ENCRYPTION_KEY``) around a
``JsonPlusSerializer`` with the strict msgpack allowlist (no pickle fallback), and it refuses a
value that was stored unencrypted. What it covers: the channel values the saver stores as blobs
(lists, dicts, anything not a primitive) and every pending write. What it does not: the saver
keeps **primitive** channel values (strings, numbers, booleans, ``None``) inline in the
``checkpoints`` row's JSON, in the clear, with the checkpoint's metadata. So a graph's state keeps
facts out of primitive top-level keys: the checkpoint holds control flow and ids (spec §7.1),
and the facts users see live in the ``agent_*`` tables (E8-02).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

import psycopg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import DictRow, dict_row
from sqlalchemy.engine import make_url

from app.platform.config import settings

THREAD_SEPARATOR: Final = ":"
CIPHER_NAME: Final = "aesgcm"
NONCE_BYTES: Final = 12  # AES-GCM's standard nonce; a fresh random one per value
KEY_BYTES: Final = 32  # AES-256

# LangSmith tracing would send every node's inputs and outputs to LangChain's service (ADR 0014).
TRACING_VARIABLES: Final = ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING")


class UnencryptedCheckpoint(ValueError):
    """A checkpoint value without the cipher's mark: written without the key, so never read."""


class TracingEnabled(RuntimeError):
    """LangSmith tracing is switched on in the environment."""


def thread_id(agency_id: uuid.UUID, run_id: uuid.UUID) -> str:
    """The LangGraph thread of an agency's run: ``{agency_id}:{run_id}``. The checkpoint tables
    generate their ``agency_id`` from the prefix, so a thread id of any other shape fails the
    insert."""
    return f"{agency_id}{THREAD_SEPARATOR}{run_id}"


def agency_of_thread(thread: str) -> uuid.UUID:
    """The agency a thread id names (its prefix). Raises ``ValueError`` for another shape."""
    prefix, separator, run = thread.partition(THREAD_SEPARATOR)
    if not separator or not run:
        raise ValueError(f"not a thread id of the form <agency_id>:<run_id>: {thread!r}")
    return uuid.UUID(prefix)


class AesGcmCipher:
    """LangGraph's ``CipherProtocol`` with AES-256-GCM (``cryptography``, already a dependency;
    the library's own ``from_pycryptodome_aes`` would add pycryptodome). The stored value is the
    nonce followed by the ciphertext and its tag; a changed byte fails decryption."""

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError(f"the checkpoint key must be {KEY_BYTES} bytes, not {len(key)}")
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        nonce = os.urandom(NONCE_BYTES)
        return CIPHER_NAME, nonce + self._aead.encrypt(nonce, plaintext, None)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        if ciphername != CIPHER_NAME:
            raise ValueError(f"unsupported checkpoint cipher: {ciphername!r}")
        return self._aead.decrypt(ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:], None)


class StrictEncryptedSerializer(EncryptedSerializer):
    """``EncryptedSerializer`` that refuses unencrypted values. The library's reads a value with
    no cipher mark as plain msgpack, so whoever could write the tables could skip the key."""

    def loads_typed(self, data: tuple[str, bytes]) -> Any:
        type_name, _ = data
        if "+" not in type_name:
            raise UnencryptedCheckpoint(f"a checkpoint value of type {type_name!r} is unencrypted")
        return super().loads_typed(data)


def encryption_key() -> bytes:
    """``CHECKPOINT_ENCRYPTION_KEY`` as bytes (the settings check its format at start-up)."""
    return bytes.fromhex(settings.CHECKPOINT_ENCRYPTION_KEY.strip())


def serializer(key: bytes | None = None) -> StrictEncryptedSerializer:
    """The checkpoints' serializer: AES-256-GCM around msgpack with the strict allowlist only
    (``allowed_msgpack_modules=None``; never ``pickle_fallback``), whatever
    ``LANGGRAPH_STRICT_MSGPACK`` says."""
    inner = JsonPlusSerializer(pickle_fallback=False, allowed_msgpack_modules=None)
    return StrictEncryptedSerializer(AesGcmCipher(key or encryption_key()), inner)


def connection_info() -> str:
    """``SYNC_DATABASE_URL`` (the application role) as a libpq URL for psycopg 3."""
    url = make_url(settings.SYNC_DATABASE_URL).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


def ensure_no_tracing() -> None:
    """Refuse to run a graph with LangSmith tracing on: nothing leaves the stack (ADR 0014)."""
    on = [name for name in TRACING_VARIABLES if os.getenv(name, "").strip().lower() == "true"]
    if on:
        raise TracingEnabled(f"unset {', '.join(on)}: LangSmith tracing would send run data out")


def connect(agency_id: uuid.UUID) -> psycopg.Connection[DictRow]:
    """A new psycopg connection as the application role, with ``app.agency_id`` set for the
    session. Only for :func:`open_for` and its tests: the caller must close it."""
    agency = uuid.UUID(str(agency_id))  # a str that is not a UUID fails here, before connecting
    conn = psycopg.connect(
        connection_info(), autocommit=True, row_factory=dict_row, prepare_threshold=0
    )
    try:
        # Session-level on purpose: the connection is never pooled (module docstring).
        conn.execute("SELECT set_config('app.agency_id', %s, false)", (str(agency),))
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def open_for(agency_id: uuid.UUID) -> Iterator[PostgresSaver]:
    """The checkpointer of one task for ``agency_id``: a saver on a connection of its own,
    closed when the block ends, however it ends (an exception, a cancelled task, a timeout)."""
    ensure_no_tracing()
    conn = connect(agency_id)
    try:
        yield PostgresSaver(conn, serde=serializer())
    finally:
        conn.close()
