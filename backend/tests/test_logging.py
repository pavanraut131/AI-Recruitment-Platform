"""Log lines carry ``severity`` (EPIC-05 §4.2; E5-01): outside ``DEBUG`` every line is JSON with
``level`` and ``severity``, structlog's and the standard ``logging`` records (uvicorn's, Celery's,
the libraries') alike. The access-log redaction and the no-secrets checks are in
``tests/identity/test_secrets_in_logs.py``."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
import structlog

from app.platform.logging import _HANDLER_NAME, configure_logging, json_formatter


@pytest.fixture
def json_logging() -> Iterator[None]:
    """``configure_logging`` as a deployed process runs it; the root logger's handlers are put
    back afterwards (pytest's capture handlers stay)."""
    root = logging.getLogger()
    before = list(root.handlers)
    configure_logging(debug=False)
    yield
    for handler in root.handlers:
        if handler not in before:
            root.removeHandler(handler)


def _lines(text: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_structlog_lines_carry_severity(
    json_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    structlog.get_logger().warning("disk_nearly_full", free_mb=12)
    (line,) = _lines(capsys.readouterr().out)
    assert line["event"] == "disk_nearly_full"
    assert (line["level"], line["severity"]) == ("warning", "WARNING")
    assert line["free_mb"] == 12 and "timestamp" in line


@pytest.mark.parametrize(
    ("level", "severity"),
    [(logging.INFO, "INFO"), (logging.WARNING, "WARNING"), (logging.ERROR, "ERROR")],
)
def test_standard_logging_records_become_json_with_severity(level: int, severity: str) -> None:
    record = logging.LogRecord(
        "celery.worker", level, __file__, 1, "Task %s received", ("x",), None
    )
    line = json.loads(json_formatter().format(record))
    assert line["event"] == "Task x received"
    assert line["severity"] == severity and line["level"] == severity.lower()
    assert line["logger"] == "celery.worker" and "timestamp" in line


def test_a_traceback_stays_in_the_json_line() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord(
            "uvicorn.error", logging.ERROR, __file__, 1, "failed", (), sys.exc_info()
        )
    line = json.loads(json_formatter().format(record))
    assert line["severity"] == "ERROR"
    assert "ValueError: boom" in str(line["exception"])


def test_the_root_and_uvicorn_handlers_get_the_json_format() -> None:
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    uvicorn_handler = logging.StreamHandler()
    uvicorn = logging.getLogger("uvicorn")
    uvicorn.addHandler(uvicorn_handler)
    try:
        for handler in list(root.handlers):  # as in a fresh process: nothing configured yet
            root.removeHandler(handler)
        configure_logging(debug=False)
        configure_logging(debug=False)  # again: still one handler of ours
        ours = [h for h in root.handlers if h.get_name() == _HANDLER_NAME]
        assert len(ours) == 1
        assert isinstance(ours[0].formatter, structlog.stdlib.ProcessorFormatter)
        assert isinstance(uvicorn_handler.formatter, structlog.stdlib.ProcessorFormatter)
    finally:
        uvicorn.removeHandler(uvicorn_handler)
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
