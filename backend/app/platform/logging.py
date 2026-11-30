import logging
import sys
from typing import Final

import structlog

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


def configure_logging(debug: bool = False) -> None:
    """Configure structlog for structured JSON logging, and keep credentials out of uvicorn's
    access log (:class:`RedactAccessLogQuery`). uvicorn configures its own loggers before it
    imports the app, so the filter added here stays on them."""
    level = logging.DEBUG if debug else logging.INFO

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
    )
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactAccessLogQuery) for f in access.filters):
        access.addFilter(RedactAccessLogQuery())

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.dev.ConsoleRenderer() if debug else structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
