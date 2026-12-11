# The backend image: the API (uvicorn), the Celery workers and beat, Alembic and the operator
# commands. Two stages (E5-01, EPIC-05 §4.2):
# - builder: the compiler and headers, and uv, which installs the dependencies into /opt/venv;
# - runtime (the image): Python, the runtime libraries, /opt/venv and the code, run as the
#   unprivileged user `hireflow` (uid 10001). No compiler, no uv, no build headers.
# Both stages build on linux/amd64 and linux/arm64 alike (Debian packages and PyPI wheels; no
# architecture-specific download).
#
# The code in /app belongs to root and is read-only for `hireflow`: nothing in the release or E2E
# stack writes there (Celery beat keeps its schedule in /tmp, uploads are spooled in /tmp).
# .dockerignore keeps .env files and the tests out of the image.
# The dev stack (docker-compose.yml) bind-mounts ./backend over /app and runs as root
# (`user: root`), as before: there the files belong to whoever owns them on the host, and
# `make migration`, the seed's manifest and beat's schedule write into the checkout.

# ── builder ───────────────────────────────────────────────────
FROM python:3.11-slim AS builder

# gcc and the libpq headers for any dependency without a wheel for the platform.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# uv: static binary from the official image (multi-arch), pinned for reproducible builds.
COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Runtime dependencies only (cached until pyproject.toml / uv.lock change): tests, lint and type
# checks run on the host / in CI via `uv run`. Bytecode is compiled here, since the runtime user
# cannot write into the virtualenv.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# ── runtime ───────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

# PDF text extraction and rendering (poppler), OCR (tesseract), file type detection (libmagic),
# libpq for the database drivers, curl for the health checks.
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    tesseract-ocr \
    libmagic1 \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 hireflow \
    && useradd --system --uid 10001 --gid hireflow --create-home --home-dir /home/hireflow \
       --shell /usr/sbin/nologin hireflow

# The virtualenv lives OUTSIDE /app: the dev stack bind-mounts ./backend over /app, which would
# otherwise hide a /app/.venv.
COPY --from=builder /opt/venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY . .

USER hireflow:hireflow

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
