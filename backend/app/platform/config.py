import re
from datetime import timedelta
from functools import lru_cache
from typing import Final, Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Environments where development-only settings are allowed (insecure cookies, a template
# SECRET_KEY, the console email backend). Anything else (staging, production, ...) is treated as
# a deployment and refuses them at start-up (EPIC-02 spec §10).
DEV_ENVIRONMENTS: Final = frozenset({"development", "test"})

# SECRET_KEY values that are never acceptable in a deployment: the defaults and the value of
# .env.example. Each also fails the length check below except the template, which is long.
TEMPLATE_SECRET_KEYS: Final = frozenset(
    {"change_me", "change_me_in_production_use_openssl_rand_hex_32", "changeme", "secret"}
)
MIN_SECRET_KEY_BYTES: Final = 32

# CHECKPOINT_ENCRYPTION_KEY (E8-01): 32 bytes as 64 hex characters. The default is for development
# and test only, refused anywhere else (_check_deployment_safety).
DEV_CHECKPOINT_ENCRYPTION_KEY: Final = "0123456789abcdef" * 4
_HEX_KEY: Final = re.compile(r"[0-9a-fA-F]{64}")

# The database passwords of .env.example and docker-compose.yml (the dev stack's defaults): a
# deployment that connects with one of them was configured from the template (E5-01).
TEMPLATE_DATABASE_PASSWORDS: Final = frozenset(
    {"hireflow_app_secret", "hireflow_owner_secret", "resumeai_secret"}
)
# .env.example's SMTP server: the dev stack's Mailpit, which catches every message and delivers
# none. A deployment uses it only on purpose (SMTP_ALLOW_MAIL_CATCHER, below).
TEMPLATE_SMTP_HOSTS: Final = frozenset({"mailpit"})

# An Entra ID tenant as it may appear in a URL path: "organizations", a tenant id (GUID) or a
# domain such as contoso.onmicrosoft.com.
_TENANT: Final = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


class Settings(BaseSettings):
    # extra="ignore": a variable the settings no longer know is ignored rather than refused, so
    # an older .env keeps working, e.g. one that still has AUTH_REQUIRED=false (the development
    # fallback owner, removed in E2-11: every /api/v2 request now needs a session, everywhere).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # App
    APP_ENV: str = "development"
    # Echoes every SQL statement and formats the logs for a console. Development only: refused
    # outside development and test (_check_deployment_safety).
    DEBUG: bool = True
    # Signs the CSRF tokens, encrypts the OIDC state cookie (E2-08) and keys the hashes of
    # rate-limit identifiers; each use derives its own key from it. Outside development
    # and test it must be at least 32 bytes and not a template value (_check_deployment_safety);
    # generate one with `openssl rand -hex 32`.
    SECRET_KEY: str = "change_me"
    API_V2_PREFIX: str = "/api/v2"

    # Database (EPIC-02 spec §6.2, §7.2). The API (async) and the Celery workers (sync) connect
    # as the application role, hireflow_app: under row-level security, owning nothing; they
    # refuse to start as anything more (app.platform.rls.check_app_role).
    DATABASE_URL: str
    SYNC_DATABASE_URL: str
    # The owner role, hireflow_owner: Alembic and the operator commands that span agencies
    # (app.platform.maintenance). Optional for the API and the workers, which never use it.
    MIGRATION_DATABASE_URL: str | None = None
    # Connection pools (E5-01): per process. The API's engine keeps DB_POOL_SIZE connections and
    # opens up to DB_MAX_OVERFLOW more under load; each Celery worker process (every one of a
    # worker's --concurrency children) has its own pool of WORKER_DB_POOL_SIZE +
    # WORKER_DB_MAX_OVERFLOW. Their sum over every process must stay under the server's
    # max_connections (100 for the Postgres image; small managed tiers allow fewer).
    DB_POOL_SIZE: int = Field(default=10, ge=1)
    DB_MAX_OVERFLOW: int = Field(default=20, ge=0)
    WORKER_DB_POOL_SIZE: int = Field(default=5, ge=1)
    WORKER_DB_MAX_OVERFLOW: int = Field(default=10, ge=0)

    # Redis / Celery
    REDIS_URL: str = "redis://redis:6379/0"
    CELERY_BROKER_URL: str = "redis://redis:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/1"

    # MinIO / S3
    MINIO_ENDPOINT: str = "minio:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin_secret"
    MINIO_BUCKET_NAME: str = "resumes"
    MINIO_USE_SSL: bool = False

    # AI provider behind app.modules.ai.service.get_ai_service(): "gemini" (Google Gemini, needs
    # GEMINI_API_KEY) or "fake" (deterministic offline answers for local dev and smoke tests).
    AI_PROVIDER: Literal["gemini", "fake"] = "gemini"

    # Gemini. Required (non-blank) when AI_PROVIDER is "gemini", optional otherwise; see
    # _require_gemini_key.
    GEMINI_API_KEY: str | None = None
    # Models (E6-01). gemini-2.5-flash, the old default, was shut down on 2026-12-01; Google
    # routes its requests to gemini-3.5-flash-lite. GEMINI_MODEL: resume extraction, scoring and
    # OCR; GEMINI_JD_MODEL: job description parsing.
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_JD_MODEL: str = "gemini-3.5-flash-lite"
    # The rediscovery agent's calls (E8-03, spec EPIC-06-08 §12.1): brief, queries, assessments
    # and the outreach draft.
    GEMINI_AGENT_MODEL: str = "gemini-3.5-flash-lite"
    # Embeddings (spec EPIC-06-08 §6.2). The dimensions must match the vector column (768);
    # changing the model or the dimensions means re-embedding everything.
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-2"
    EMBEDDING_DIMENSIONS: int = Field(default=768, ge=128, le=3072)
    # Every Gemini request gives up after this many seconds (then counts as a transient error).
    GEMINI_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0)
    # The paid-tier guard (spec EPIC-06-08 §10.6, E6-07). Talent search and the rediscovery agent
    # send profile text to the provider, and Gemini's free tier may use what it receives to
    # improve Google's products. So the operator command that turns an agency's AI features on
    # (python -m app.modules.identity.cli features) refuses, for any agency not marked as holding
    # only fictional demo data (agencies.demo, set by app.devtools.seed_demo), unless this says
    # the key is a paid one (a Cloud project with billing). Set it only with a paid key.
    AI_PAID_TIER: bool = False
    # Indexing People for talent search (spec EPIC-06-08 §6.7, E6-03): how many People a minute
    # the reindex command, and the backfill an agency gets when semantic_search is turned on,
    # queue for indexing (about one embedding request each), so a backfill stays under the
    # provider's free-tier rate limits. The reindex command takes --rate to override it.
    INDEX_BACKFILL_PEOPLE_PER_MINUTE: int = Field(default=30, ge=1, le=6000)

    # ── Agents (spec EPIC-06-08 §7.1, ADR 0014; E8-01) ──
    # Encrypts what an agent run's checkpoints hold (app.modules.agents.checkpointer: AES-256-GCM
    # through LangGraph's EncryptedSerializer). 32 bytes as 64 hex characters: generate one with
    # `openssl rand -hex 32` (the release stack generates it into .env.release). The default is
    # for development and test only; anywhere else it is refused (_check_deployment_safety).
    # Changing it makes the checkpoints of runs in progress unreadable: let them finish first.
    CHECKPOINT_ENCRYPTION_KEY: str = DEV_CHECKPOINT_ENCRYPTION_KEY
    # Run limits (spec §7.7; E8-02): runs an agency may start a day (UTC; a 429 beyond), runs of
    # an agency executing at once (the others wait queued), and how long a run waits for
    # approval before it expires.
    # The global kill switch (spec §13): false refuses new runs (503) and lets running ones finish.
    AGENTS_ENABLED: bool = True
    AGENT_RUNS_PER_AGENCY_PER_DAY: int = Field(default=20, ge=1)
    AGENT_MAX_RUNNING_PER_AGENCY: int = Field(default=2, ge=1)
    AGENT_APPROVAL_DAYS: int = Field(default=14, ge=1)
    # Retention (spec §10.5; E8-08): a failed run's checkpoints are kept this many days after it
    # failed (to look into it), then deleted with every other thread no run needs; finished runs
    # and their suggestions, decisions and steps are purged this many days after they ended. At
    # least 183: the EU AI Act asks deployers to keep a high-risk system's logs six months or
    # more (Art. 26(6)). Owner decision §16 (6): 12 months.
    AGENT_FAILED_THREAD_DAYS: int = Field(default=7, ge=0)
    AGENT_RETENTION_DAYS: int = Field(default=365, ge=183)
    # What the AI calls cost (spec EPIC-06-08 §11.4, §12; E8-04): US dollars per million tokens,
    # [input, output], per model; an embedding model's tokens are priced as input. Paid-tier
    # prices read on 2026-12-11; a settings table, not code, because they change (JSON in .env).
    # A model missing from the table costs 0 and is logged.
    AI_PRICES_USD_PER_MTOKEN: dict[str, tuple[float, float]] = {
        "gemini-3.5-flash-lite": (0.30, 2.50),
        "gemini-2.5-flash-lite": (0.10, 0.40),
        "gemini-3.8-flash": (0.75, 3.75),
        "gemini-embedding-2": (0.20, 0.0),
        "fake": (0.0, 0.0),
        "fake-hash": (0.0, 0.0),
    }

    # Upload limits
    MAX_FILE_SIZE_MB: int = 10
    MAX_FILES_PER_BATCH: int = 50
    # The largest request body the API reads, in MB (app.platform.request_size, E5-01): a larger
    # one is answered 413 before it is read. It fits every host in front of the API (Cloudflare's
    # free plan: 100 MB; Cloud Run: 32 MiB), so the frontend sends the files of a large drop in
    # batches of at most this size. It must hold one file of MAX_FILE_SIZE_MB with room to spare.
    MAX_UPLOAD_REQUEST_MB: int = Field(default=25, ge=1)

    # ── Behind proxies (E5-01; EPIC-05 §4.2) ──
    # How many proxies in front of the API append to X-Forwarded-For. The client's address is the
    # entry this many places from the right (each proxy appends the address it saw, so the
    # entries to its left are whatever the client sent), and the scheme comes from
    # X-Forwarded-Proto. 0 (the default, development): the headers are ignored and the address is
    # the socket's. The release stack sets 1: Caddy, which sends the one address it resolved
    # (behind a tunnel too: Caddy's CADDY_TRUSTED_PROXIES / CADDY_CLIENT_IP_HEADERS take that
    # hop). Set it only when nothing can reach the API without passing those proxies.
    TRUSTED_PROXY_HOPS: int = Field(default=0, ge=0, le=10)
    # uvicorn's own proxy setting, read here only to refuse it: with "*" uvicorn takes the
    # left-most X-Forwarded-For entry, which the client chooses. Use TRUSTED_PROXY_HOPS (and run
    # uvicorn with --no-proxy-headers) instead.
    FORWARDED_ALLOW_IPS: str | None = None

    # Identity matching: region assumed for phone numbers written without a country code
    # (ISO 3166-1 alpha-2, e.g. "IN", "US"). See app/modules/talent/identity.py.
    PHONE_DEFAULT_REGION: str = "IN"

    # CORS. Also the allowed origins of the CSRF Origin check on /api/v2 (app.platform.csrf).
    # Comma-separated explicit origins; a wildcard is refused (_check_cors_origins).
    CORS_ORIGINS: str = "http://localhost:3000"

    # ── Authentication (EPIC-02 §4) ──
    # Every /api/v2 route except the anonymous auth endpoints requires a session, in every
    # environment (spec §5.4).
    #
    # The Secure flag on the session and CSRF cookies; with it the cookies get the __Host-
    # prefix (__Host-hf_session, __Host-hf_csrf), without it they are hf_session / hf_csrf so
    # they work over plain http://localhost. Unset: Secure everywhere but development and test.
    # False is refused outside development and test.
    SESSION_COOKIE_SECURE: bool | None = None
    # Sessions end after this long without a request, and this long after sign-in in any case.
    # Seconds or ISO 8601 durations (e.g. 28800 or PT8H).
    SESSION_IDLE_TIMEOUT: timedelta = timedelta(hours=8)
    SESSION_ABSOLUTE_TIMEOUT: timedelta = timedelta(days=7)
    # An open event stream authenticates its session again, and re-checks its campaign's scope,
    # this often (seconds); it closes when either has ended (spec §6.3, E5-03).
    SSE_RECHECK_SECONDS: float = 60.0
    # Argon2id cost (RFC 9106 low-memory profile: 64 MiB, 3 passes, 4 lanes). Raising them takes
    # effect for existing users at their next sign-in (rehash on login).
    PASSWORD_HASH_MEMORY_KIB: int = 65536
    PASSWORD_HASH_TIME_COST: int = 3
    PASSWORD_HASH_PARALLELISM: int = 4
    # Login throttling (never lockout): failed sign-ins per email, and attempts per client IP,
    # per window. Over a limit is 429 with Retry-After.
    LOGIN_MAX_FAILURES_PER_EMAIL: int = 5
    LOGIN_MAX_ATTEMPTS_PER_IP: int = 30
    LOGIN_RATE_LIMIT_WINDOW: timedelta = timedelta(minutes=15)

    # ── Invitations, password reset and email (EPIC-02 §4.3, §4.4, §4.6; E2-07) ──
    # The frontend's base URL: the links in emails point at it ({FRONTEND_URL}/accept-invite,
    # /reset-password), with the token in the URL fragment.
    FRONTEND_URL: str = "http://localhost:3000"
    # An invitation link works this long; a password-reset link this long, once.
    INVITATION_TTL: timedelta = timedelta(days=7)
    PASSWORD_RESET_TTL: timedelta = timedelta(minutes=30)
    # Password-reset requests per email and per client IP, per window (429 with Retry-After).
    PASSWORD_RESET_MAX_PER_EMAIL: int = 3
    PASSWORD_RESET_MAX_PER_IP: int = 10
    PASSWORD_RESET_RATE_LIMIT_WINDOW: timedelta = timedelta(hours=1)
    # The endpoints that take an emailed token (invitation preview and accept, reset confirm):
    # attempts per client IP per window.
    TOKEN_MAX_ATTEMPTS_PER_IP: int = 20
    TOKEN_RATE_LIMIT_WINDOW: timedelta = timedelta(minutes=15)
    # Invitation emails (new and resent) an agency may send per day: the product must not be
    # usable to send spam.
    INVITATIONS_MAX_PER_AGENCY_PER_DAY: int = 50
    # identity.purge_expired (daily) deletes sessions and invitations this long after they
    # ended; used or expired reset tokens go at once.
    IDENTITY_PURGE_AFTER: timedelta = timedelta(days=30)
    # "console" logs messages (development and test only: it logs the links, tokens included);
    # "smtp" sends them through SMTP_HOST:SMTP_PORT (Mailpit in the Compose stack).
    EMAIL_BACKEND: Literal["console", "smtp"] = "console"
    EMAIL_FROM: str = "HireFlow AI <no-reply@hireflow.localhost>"
    SMTP_HOST: str = "localhost"
    SMTP_PORT: int = 1025
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_STARTTLS: bool = False
    SMTP_TIMEOUT: float = 10.0
    # Outside development, SMTP_HOST=mailpit (.env.example's mail catcher) is refused unless this
    # says the catcher is meant: the release stack on a laptop and the stage-1 demo (EPIC-05 §5)
    # read every email in Mailpit. A deployment that must deliver email leaves it false.
    SMTP_ALLOW_MAIL_CATCHER: bool = False

    # ── Seeded sign-in accounts (app.devtools.seed_users) ──
    # The password of the seeded accounts outside development and test, where the
    # development-only password is never used: the release stack (APP_ENV=staging) generates one
    # into .env.release. Unset there, the seed refuses; with APP_ENV=production it always
    # refuses. Development and test always use the development password.
    SEED_USERS_PASSWORD: str | None = None

    # ── Sign in with Google and Microsoft (EPIC-02 §4.3; E2-08) ──
    # The API's public base URL, as the browser reaches it (NEXT_PUBLIC_API_URL): the providers
    # send the browser back to {API_PUBLIC_URL}/api/v2/auth/oidc/{provider}/callback, which must
    # be registered with them exactly. Outside development and test it must be https when a
    # provider is configured.
    API_PUBLIC_URL: str = "http://localhost:8000"
    # A provider is offered (GET /auth/providers) only when both its client id and secret are
    # set; one without the other is refused at start-up. Empty: the provider is hidden and its
    # endpoints answer 404. Secrets come from the environment only (spec §10).
    OIDC_GOOGLE_CLIENT_ID: str = ""
    OIDC_GOOGLE_CLIENT_SECRET: str = ""
    OIDC_MICROSOFT_CLIENT_ID: str = ""
    OIDC_MICROSOFT_CLIENT_SECRET: str = ""
    # Entra ID tenant: "organizations" (any work or school account, spec §15 Q5), or one
    # tenant's id or domain. "common" and "consumers" (personal accounts) are refused.
    OIDC_MICROSOFT_TENANT: str = "organizations"
    # Starts and callbacks of the OIDC flow per client IP per window, each (429 / an error page).
    OIDC_MAX_ATTEMPTS_PER_IP: int = 30
    OIDC_RATE_LIMIT_WINDOW: timedelta = timedelta(minutes=15)

    @model_validator(mode="after")
    def _check_cors_origins(self) -> Self:
        """Refuse a wildcard origin in every environment (spec §4.5, §10): the API answers CORS
        requests with credentials, and Starlette's CORS middleware echoes whichever origin asks
        when ``*`` is allowed with credentials, which would let any site read signed-in
        responses. ``null`` (sandboxed frames, ``file:`` pages) is refused for the same reason."""
        wildcards = [o for o in self.cors_origins_list if "*" in o or o.lower() == "null"]
        if wildcards:
            raise ValueError(
                "CORS_ORIGINS must list explicit origins (e.g. https://app.example.com), not "
                f"{', '.join(wildcards)}: the API allows credentials"
            )
        return self

    @model_validator(mode="after")
    def _check_limits_and_proxies(self) -> Self:
        """An upload request must hold one file of the largest size (with its multipart
        overhead), and uvicorn must not be told to trust any proxy (spec EPIC-05 §4.2)."""
        if self.MAX_UPLOAD_REQUEST_MB <= self.MAX_FILE_SIZE_MB:
            raise ValueError(
                f"MAX_UPLOAD_REQUEST_MB ({self.MAX_UPLOAD_REQUEST_MB}) must be larger than "
                f"MAX_FILE_SIZE_MB ({self.MAX_FILE_SIZE_MB}): one file of the largest size "
                "must fit in a request"
            )
        trusted = {ip.strip() for ip in (self.FORWARDED_ALLOW_IPS or "").split(",")}
        if "*" in trusted:
            raise ValueError(
                "FORWARDED_ALLOW_IPS=* makes uvicorn take the left-most X-Forwarded-For entry, "
                "which the client chooses: unset it, run uvicorn with --no-proxy-headers and set "
                "TRUSTED_PROXY_HOPS to the number of proxies in front of the API"
            )
        return self

    @model_validator(mode="after")
    def _check_oidc(self) -> Self:
        """Refuse a half-configured provider (an id without its secret, or the reverse: it would
        fail at the first sign-in), and a Microsoft tenant that lets personal accounts in or does
        not fit in a URL (spec §15 Q5)."""
        problems = []
        for name in ("GOOGLE", "MICROSOFT"):
            client_id = getattr(self, f"OIDC_{name}_CLIENT_ID").strip()
            secret = getattr(self, f"OIDC_{name}_CLIENT_SECRET").strip()
            if bool(client_id) != bool(secret):
                problems.append(
                    f"set both OIDC_{name}_CLIENT_ID and OIDC_{name}_CLIENT_SECRET, or neither"
                )
        tenant = self.OIDC_MICROSOFT_TENANT.strip().lower()
        if tenant in {"common", "consumers"} or not _TENANT.fullmatch(tenant):
            problems.append(
                "OIDC_MICROSOFT_TENANT must be 'organizations' (work and school accounts), a "
                "tenant id or a tenant domain; personal Microsoft accounts are not supported"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _check_checkpoint_key(self) -> Self:
        """The checkpoint key is 32 bytes as 64 hex characters, in every environment: a wrong
        one fails at start-up, not at the first agent run."""
        if not _HEX_KEY.fullmatch(self.CHECKPOINT_ENCRYPTION_KEY.strip()):
            raise ValueError(
                "CHECKPOINT_ENCRYPTION_KEY must be 64 hex characters (32 bytes): generate one "
                "with `openssl rand -hex 32`"
            )
        return self

    @model_validator(mode="after")
    def _require_gemini_key(self) -> Self:
        """Fail at start-up, not on the first resume, when Gemini is selected without a key."""
        if self.AI_PROVIDER == "gemini" and not (self.GEMINI_API_KEY or "").strip():
            raise ValueError(
                "GEMINI_API_KEY is required when AI_PROVIDER=gemini (the default). Set "
                "GEMINI_API_KEY to your Google Gemini API key, or set AI_PROVIDER=fake to run "
                "without Gemini."
            )
        return self

    @model_validator(mode="after")
    def _check_deployment_safety(self) -> Self:
        """Outside development and test, refuse the settings that are only safe on a laptop
        (EPIC-02 spec §10, EPIC-05 §4.2): a weak or template ``SECRET_KEY``,
        ``SESSION_COOKIE_SECURE=false``, ``EMAIL_BACKEND=console`` (it logs the emailed links,
        tokens included), ``DEBUG=true`` (it echoes SQL and logs for a console), a database
        password from ``.env.example`` and its mail catcher as the SMTP server."""
        if self.is_development:
            return self
        problems = []
        if self.DEBUG:
            problems.append(
                "DEBUG=true is allowed only in development and test (it echoes every SQL "
                "statement and writes console logs); set DEBUG=false"
            )
        template_urls = [
            name
            for name in ("DATABASE_URL", "SYNC_DATABASE_URL", "MIGRATION_DATABASE_URL")
            if _url_password(getattr(self, name)) in TEMPLATE_DATABASE_PASSWORDS
        ]
        if template_urls:
            problems.append(
                f"{', '.join(template_urls)} use a password from .env.example; give the "
                "database roles generated passwords"
            )
        if (
            self.EMAIL_BACKEND == "smtp"
            and self.SMTP_HOST.strip().lower() in TEMPLATE_SMTP_HOSTS
            and not self.SMTP_ALLOW_MAIL_CATCHER
        ):
            problems.append(
                f"SMTP_HOST={self.SMTP_HOST.strip()} is .env.example's mail catcher, which "
                "delivers nothing: set the SMTP_* settings of a real server, or "
                "SMTP_ALLOW_MAIL_CATCHER=true if every email is meant to stay in Mailpit"
            )
        key = self.SECRET_KEY.strip()
        if key.lower() in TEMPLATE_SECRET_KEYS or len(key.encode()) < MIN_SECRET_KEY_BYTES:
            problems.append(
                f"SECRET_KEY must be at least {MIN_SECRET_KEY_BYTES} bytes and not a template "
                "value (generate one with `openssl rand -hex 32`)"
            )
        if self.CHECKPOINT_ENCRYPTION_KEY.strip().lower() == DEV_CHECKPOINT_ENCRYPTION_KEY:
            problems.append(
                "CHECKPOINT_ENCRYPTION_KEY is the development key; generate one with "
                "`openssl rand -hex 32`"
            )
        if self.SESSION_COOKIE_SECURE is False:
            problems.append("SESSION_COOKIE_SECURE=false is allowed only in development and test")
        if self.EMAIL_BACKEND == "console":
            problems.append(
                "EMAIL_BACKEND=console is allowed only in development and test (it logs the "
                "links it would send); set EMAIL_BACKEND=smtp and the SMTP_* settings"
            )
        oidc_configured = (
            self.OIDC_GOOGLE_CLIENT_ID.strip() or self.OIDC_MICROSOFT_CLIENT_ID.strip()
        )
        if oidc_configured and not self.API_PUBLIC_URL.strip().lower().startswith("https://"):
            problems.append(
                "API_PUBLIC_URL must be an https:// URL when Google or Microsoft sign-in is "
                "configured (the providers redirect to it with an authorization code)"
            )
        if problems:
            raise ValueError(f"APP_ENV={self.APP_ENV}: " + "; ".join(problems))
        return self

    @property
    def is_development(self) -> bool:
        """``APP_ENV`` is ``development`` or ``test``."""
        return self.APP_ENV.strip().lower() in DEV_ENVIRONMENTS

    @property
    def session_cookie_secure(self) -> bool:
        """Whether the session and CSRF cookies are ``Secure`` (and ``__Host-`` prefixed)."""
        if self.SESSION_COOKIE_SECURE is None:
            return not self.is_development
        return self.SESSION_COOKIE_SECURE

    @property
    def migration_database_url(self) -> str:
        """``MIGRATION_DATABASE_URL``; raises with what to set when it is missing."""
        url = (self.MIGRATION_DATABASE_URL or "").strip()
        if not url:
            raise RuntimeError(
                "MIGRATION_DATABASE_URL is not set. Migrations and the operator commands connect "
                "as the owner role (hireflow_owner), e.g. "
                "postgresql://hireflow_owner:<password>@postgres:5432/<db>; docker-compose.yml "
                "sets it for the backend services (docs/runbooks/tenancy-rls.md)."
            )
        return url

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


def _url_password(url: str | None) -> str | None:
    """The password of a database URL (``None`` without one, or for a URL that does not
    parse: the driver reports that one)."""
    if not url:
        return None
    try:
        return make_url(url).password
    except ArgumentError:
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
