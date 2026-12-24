"""The checkpointer (spec EPIC-06-08 §7.1, ADR 0014, E8-01): one connection per task with the
agency set for the session, closed on every path; values encrypted, strict msgpack, and no
LangSmith tracing."""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import psycopg
import pytest
from cryptography.exceptions import InvalidTag
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.modules.agents import checkpointer
from app.platform.config import settings

KEY = bytes(range(32))


@dataclasses.dataclass
class Gadget:
    """Not on the strict msgpack allowlist."""

    value: int


# ── Thread ids ────────────────────────────────────────────────
def test_a_thread_id_names_its_agency() -> None:
    agency, run = uuid.uuid4(), uuid.uuid4()
    thread = checkpointer.thread_id(agency, run)
    assert thread == f"{agency}:{run}"
    assert checkpointer.agency_of_thread(thread) == agency
    for bad in ("", str(agency), f"{agency}:", "not-a-uuid:1"):
        with pytest.raises(ValueError):
            checkpointer.agency_of_thread(bad)


# ── Serialisation ─────────────────────────────────────────────
def test_values_are_encrypted_with_aes_gcm_and_read_back() -> None:
    serde = checkpointer.serializer(KEY)
    value = {"ids": [str(uuid.uuid4())], "round": 2}
    type_name, stored = serde.dumps_typed(value)
    assert type_name == "msgpack+aesgcm"
    assert b"round" not in stored  # ciphertext, not msgpack
    assert serde.loads_typed((type_name, stored)) == value
    # A fresh nonce per value: the same value encrypts differently each time.
    assert serde.dumps_typed(value)[1] != stored


def test_a_changed_byte_or_another_key_fails_decryption() -> None:
    serde = checkpointer.serializer(KEY)
    type_name, stored = serde.dumps_typed({"a": 1})
    tampered = stored[:-1] + bytes([stored[-1] ^ 1])
    with pytest.raises(InvalidTag):
        serde.loads_typed((type_name, tampered))
    with pytest.raises(InvalidTag):
        checkpointer.serializer(bytes(32)).loads_typed((type_name, stored))
    with pytest.raises(ValueError, match="32 bytes"):
        checkpointer.AesGcmCipher(b"short")
    with pytest.raises(ValueError, match="unsupported checkpoint cipher"):
        checkpointer.AesGcmCipher(KEY).decrypt("aes", stored)


def test_an_unencrypted_value_is_refused() -> None:
    """The library's EncryptedSerializer reads a value without the cipher's mark as plain
    msgpack; ours refuses it, so writing the tables without the key gets nothing read."""
    plain = JsonPlusSerializer().dumps_typed({"a": 1})
    with pytest.raises(checkpointer.UnencryptedCheckpoint):
        checkpointer.serializer(KEY).loads_typed(plain)


def test_msgpack_is_strict_whatever_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A type off the allowlist comes back as its plain fields, never as the object (the
    deserialisation advisories need the object built), even with LANGGRAPH_STRICT_MSGPACK off."""
    monkeypatch.delenv("LANGGRAPH_STRICT_MSGPACK", raising=False)
    permissive = JsonPlusSerializer(allowed_msgpack_modules=True)
    type_name, packed = permissive.dumps_typed({"g": Gadget(1)})
    cipher = checkpointer.AesGcmCipher(KEY)
    name, ciphertext = cipher.encrypt(packed)

    loaded = checkpointer.serializer(KEY).loads_typed((f"{type_name}+{name}", ciphertext))

    assert not isinstance(loaded["g"], Gadget)
    assert loaded == {"g": {"value": 1}}
    assert checkpointer.serializer(KEY).serde.pickle_fallback is False  # type: ignore[attr-defined]


def test_the_key_comes_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CHECKPOINT_ENCRYPTION_KEY", KEY.hex())
    assert checkpointer.encryption_key() == KEY
    type_name, stored = checkpointer.serializer().dumps_typed([1])
    assert checkpointer.serializer(KEY).loads_typed((type_name, stored)) == [1]


# ── Tracing ───────────────────────────────────────────────────
@pytest.mark.parametrize("name", checkpointer.TRACING_VARIABLES)
def test_no_graph_runs_with_langsmith_tracing_on(
    monkeypatch: pytest.MonkeyPatch, name: str, agency: uuid.UUID
) -> None:
    monkeypatch.setenv(name, "true")
    with pytest.raises(checkpointer.TracingEnabled, match=name), checkpointer.open_for(agency):
        pytest.fail("opened with tracing on")
    monkeypatch.setenv(name, "false")
    checkpointer.ensure_no_tracing()


# ── The connection ────────────────────────────────────────────
def test_the_connection_url_is_the_application_roles_for_psycopg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "SYNC_DATABASE_URL", "postgresql+psycopg2://hireflow_app:pw@db:5432/hireflow"
    )
    assert checkpointer.connection_info() == "postgresql://hireflow_app:pw@db:5432/hireflow"


class Opened:
    """Records the connections psycopg opened."""

    def __init__(self) -> None:
        self.connections: list[psycopg.Connection[Any]] = []


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Opened:
    record = Opened()
    real_connect = psycopg.connect

    def connect(*args: Any, **kwargs: Any) -> psycopg.Connection[Any]:
        conn = real_connect(*args, **kwargs)
        record.connections.append(conn)
        return conn

    monkeypatch.setattr(psycopg, "connect", connect)
    return record


def test_one_connection_with_the_agency_for_the_session(opened: Opened, agency: uuid.UUID) -> None:
    with checkpointer.open_for(agency) as saver:
        conn = saver.conn
        assert isinstance(conn, psycopg.Connection)
        assert conn.autocommit
        assert conn.prepare_threshold == 0
        # Set for the session: it outlasts each autocommitted statement.
        for _ in range(2):
            row = conn.execute("SELECT current_setting('app.agency_id') AS agency").fetchone()
            assert row == {"agency": str(agency)}
        assert conn.execute("SELECT current_user AS who").fetchone() == {"who": "hireflow_app"}
    assert [c.closed for c in opened.connections] == [True]


class Boom(Exception):
    pass


@pytest.mark.parametrize(
    "error",
    [Boom("a node failed"), KeyboardInterrupt(), SystemExit(1)],
    ids=["exception", "interrupt", "exit"],
)
def test_the_connection_is_closed_on_every_path(
    opened: Opened, agency: uuid.UUID, error: BaseException
) -> None:
    """A failed task, a cancelled one (Celery raises in the task) and a dying worker all close
    it: the session-level setting never outlives the task (test_no_session_level_setting)."""
    with pytest.raises(type(error)), checkpointer.open_for(agency):
        raise error
    assert len(opened.connections) == 1
    assert opened.connections[0].closed


def test_a_failed_setting_closes_the_connection(
    opened: Opened, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_execute = psycopg.Connection.execute

    def failing_execute(
        self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any
    ) -> Any:
        if "set_config" in str(query):
            raise psycopg.OperationalError("connection lost")
        return real_execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", failing_execute)
    with pytest.raises(psycopg.OperationalError):
        checkpointer.connect(uuid.uuid4())
    assert [c.closed for c in opened.connections] == [True]


def test_an_agency_that_is_not_a_uuid_fails_before_connecting(opened: Opened) -> None:
    with pytest.raises(ValueError), checkpointer.open_for("default"):  # type: ignore[arg-type]
        pass
    assert opened.connections == []
