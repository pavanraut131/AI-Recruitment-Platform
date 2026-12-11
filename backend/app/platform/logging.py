import logging
import sys
from typing import Final

import structlog
from structlog.typing import EventDict, Processor

# uvicorn's access log prints every request line with its query string. Under these paths the
# query can carry a credential: the Google / Microsoft callback's authorization ``code`` and
# ``state`` (EPIC-02 §4.3). Their values are dropped from the log line and the names stay
# (spec §10: no secrets, tokens or session ids in logs). Invitation and password-reset tokens
# never reach a URL: they travel in the link's fragment, then in request bodies.
REDACTED_QUERY_PATH_PREFIXES: Final = ("/api/v2/auth/",)
REDACTED: Final = "[redacted]"


def redact_query(path_with_query: str) -> str:
    """``path_with_query`` with the values of its query parameters replaced by ``[redacted]``
    when the path starts with one of :data:`REDACTED_QUERY_PATH_PREFIXES`; any other path is
    returned unchanged."""
    path, separator, query = path_with_query.partition("?")
    if not separator or not path.startswith(REDACTED_QUERY_PATH_PREFIXES):
        return path_with_query
    names = [part.partition("=")[0] for part in query.split("&") if part]
    return f"{path}?" + "&".join(f"{name}={REDACTED}" for name in names)


class RedactAccessLogQuery(logging.Filter):
    """Redacts the query of the sign-in paths in uvicorn's access log records, whose arguments
    are ``(client, method, path_with_query, http_version, status)``."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = (*args[:2], redact_query(args[2]), *args[3:])
        return True


def add_severity(_: object, __: str, event_dict: EventDict) -> EventDict:
    """``severity`` next to ``level``, upper-case (``INFO``, ``WARNING``, ``ERROR``): the field
    log collectors read the level from (Google Cloud Logging among them; EPIC-05 §4.2)."""
    level = event_dict.get("level")
    if isinstance(level, str):
        event_dict["severity"] = level.upper()
    return event_dict


# The root handler configure_logging installs, by name, so a second call replaces it.
_HANDLER_NAME: Final = "hireflow-json"
# uvicorn's loggers keep their own handlers (it configures them before importing the app).
_UVICORN_LOGGERS: Final = ("uvicorn", "uvicorn.error", "uvicorn.access")


def json_formatter() -> logging.Formatter:
    """Formats ``logging`` records (uvicorn's, Celery's, libraries') as the JSON lines structlog
    writes: ``event``, ``level``, ``severity``, ``logger``, ``timestamp`` and any traceback."""
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[
            structlog.stdlib.add_logger_name,
            structlog.processors.add_log_level,
            add_severity,
            structlog.processors.TimeStamper(fmt="iso"),
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
    )


def _json_standard_logging(level: int) -> None:
    """Every ``logging`` record as a JSON line on stdout: the root handler (unless something
    else, e.g. pytest, has configured the root logger), and uvicorn's own handlers."""
    formatter = json_formatter()
    root = logging.getLogger()
    ours = [h for h in root.handlers if h.get_name() == _HANDLER_NAME]
    if ours or not root.handlers:
        handler = ours[0] if ours else logging.StreamHandler(sys.stdout)
        handler.set_name(_HANDLER_NAME)
        handler.setFormatter(formatter)
        if not ours:
            root.addHandler(handler)
        root.setLevel(level)
    for name in _UVICORN_LOGGERS:
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)


def configure_logging(debug: bool = False) -> None:
    """Configure structlog for structured JSON logging, and keep credentials out of uvicorn's
    access log (:class:`RedactAccessLogQuery`). uvicorn configures its own loggers before it
    imports the app, so the filter added here stays on them.

    Outside ``DEBUG`` every line is JSON with ``level`` and ``severity`` (E5-01): structlog's,
    and the ``logging`` records of uvicorn, Celery (``app.platform.celery_app`` keeps Celery
    from installing its own format) and the libraries. With ``DEBUG`` (development) structlog
    prints for a console and the other lines keep their plain formats."""
    level = logging.DEBUG if debug else logging.INFO

    if debug:
        logging.basicConfig(
            format="%(message)s",
            stream=sys.stdout,
            level=level,
        )
    else:
        _json_standard_logging(level)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactAccessLogQuery) for f in access.filters):
        access.addFilter(RedactAccessLogQuery())

    renderer: Processor = (
        structlog.dev.ConsoleRenderer() if debug else structlog.processors.JSONRenderer()
    )
    severity: list[Processor] = [] if debug else [add_severity]
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            *severity,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
