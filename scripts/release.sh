#!/usr/bin/env bash
# The release stack: HireFlow AI under production settings on https://hireflow.localhost
# (docker-compose.release.yml; README "Release check"; sprint 9, R1).
#
#   scripts/release.sh up      generate .env.release if needed, build (or pull: HIREFLOW_TAG below),
#                              start, migrate, seed the users
#   scripts/release.sh check   prove it behaves like production (scripts/release-check.sh)
#   scripts/release.sh demo [--if-empty|--reset]
#                              load the demo data through the API and the workers
#                              (python -m app.devtools.seed_demo; README "Demo data")
#   scripts/release.sh walkthrough [playwright args…]
#                              the release walkthrough in Chromium: every screen and role, with
#                              screenshots for review (docs/release/walkthrough.md; needs the demo)
#   scripts/release.sh lighthouse
#                              Lighthouse on Home, a campaign and the review panel, signed in
#   scripts/release.sh down    stop it; the data stays
#   scripts/release.sh reset   stop it and delete its data (database, Redis, files); keeps Caddy's
#                              CA (so a trusted root stays trusted) and .env.release
#   scripts/release.sh purge   delete everything of the project, Caddy's CA included
#   scripts/release.sh stats   memory and CPU of its containers (docker stats)
#   scripts/release.sh ca      write Caddy's root certificate to hireflow-release-root.crt, to trust
#                              it by hand (README "Release check"); installs nothing
#   scripts/release.sh logs [service…]
#   scripts/release.sh ps
#
# Isolation: its own Compose project (RELEASE_PROJECT, default hireflow-release) with its own
# containers, network and volumes; it never touches the dev stack or reads .env. Every value comes
# from .env.release (gitignored), written on the first `up` with generated secrets; a value
# missing from an older file is added, nothing is ever overwritten. Secrets are never printed.
#
# Optional: RELEASE_PROFILES=tools also starts Flower (127.0.0.1:15555, generated basic auth).
# Optional: HIREFLOW_TAG=stage2 (or sha-<git sha>), in the environment or .env.release, runs the
# images CI published to ghcr.io (docker-compose.images.yml) instead of building them here.
set -euo pipefail

cd "$(dirname "$0")/.."

# Git Bash on Windows: don't rewrite container paths (/docker-entrypoint-initdb.d/…).
export MSYS_NO_PATHCONV=1

PROJECT="${RELEASE_PROJECT:-hireflow-release}"
ENV_FILE=".env.release"
COMPOSE_FILE="docker-compose.release.yml"
IMAGES_FILE="docker-compose.images.yml"
# Started by default; Flower only with RELEASE_PROFILES=tools.
SERVICES=(postgres redis minio mailpit backend worker_extract worker_ai worker_default worker_agent celery_beat frontend caddy)
PROFILE_ARGS=()
for profile in ${RELEASE_PROFILES:-}; do PROFILE_ARGS+=(--profile "$profile"); done

# A value of .env.release (the last assignment), or the default.
env_value() {
  local value
  value="$(grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true)"
  printf '%s' "${value:-$2}"
}

https_port() { env_value RELEASE_HTTPS_PORT 443; }
mailpit_port() { env_value RELEASE_MAILPIT_PORT 8026; }
release_host() { env_value RELEASE_HOST hireflow.localhost; }

# The registry images' tag (stage2, sha-<git sha>): the environment first, then .env.release. Empty:
# build the images here (the default).
image_tag() { printf '%s' "${HIREFLOW_TAG:-$(env_value HIREFLOW_TAG '')}"; }

# The Compose files: the release stack, plus the registry images when a tag is set.
compose_files() {
  printf '%s\n' -f "$COMPOSE_FILE"
  if [[ -n "$(image_tag)" ]]; then printf '%s\n' -f "$IMAGES_FILE"; fi
}

# internal (Caddy's local CA), acme (Let's Encrypt) or off (a tunnel in front terminates TLS).
tls_mode() {
  local mode
  mode="$(env_value RELEASE_TLS internal)"
  case "$mode" in
    internal | acme | off) echo "$mode" ;;
    *)
      echo "RELEASE_TLS must be internal, acme or off (got '$mode')" >&2
      exit 2
      ;;
  esac
}

# The browser's origin. Always https: with RELEASE_TLS=off the tunnel in front serves https. A port
# only for internal TLS on a port other than 443 (browsers leave the default port out of Origin).
origin() {
  local port
  port="$(https_port)"
  if [[ "$(tls_mode)" == "internal" && "$port" != "443" ]]; then
    echo "https://$(release_host):$port"
  else
    echo "https://$(release_host)"
  fi
}

# Caddy's site address: the hostname (HTTPS), or any hostname over plain HTTP behind a tunnel.
site_address() {
  if [[ "$(tls_mode)" == "off" ]]; then echo "http://"; else release_host; fi
}

compose() {
  local files
  mapfile -t files < <(compose_files)
  RELEASE_ORIGIN="$(origin)" RELEASE_SITE_ADDRESS="$(site_address)" RELEASE_TLS="$(tls_mode)" \
    HIREFLOW_TAG="$(image_tag)" \
    docker compose -p "$PROJECT" --env-file "$ENV_FILE" "${files[@]}" "${PROFILE_ARGS[@]}" "$@"
}

# All profiles, so `down` also stops an optional service (Flower).
compose_all() {
  local files
  mapfile -t files < <(compose_files)
  RELEASE_ORIGIN="$(origin)" RELEASE_SITE_ADDRESS="$(site_address)" RELEASE_TLS="$(tls_mode)" \
    HIREFLOW_TAG="$(image_tag)" \
    docker compose -p "$PROJECT" --env-file "$ENV_FILE" "${files[@]}" --profile tools "$@"
}

# n random bytes as lowercase hex (safe in URLs and env files).
random_hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }

# Adds NAME=<generated value> to .env.release unless NAME is already set there.
ensure_secret() {
  local name="$1" value="$2"
  if ! grep -qE "^$name=." "$ENV_FILE"; then
    printf '%s=%s\n' "$name" "$value" >>"$ENV_FILE"
    generated+=("$name")
  fi
}

ensure_env() {
  generated=()
  if [[ ! -f "$ENV_FILE" ]]; then
    umask 077
    cat >"$ENV_FILE" <<EOF
# The release stack's configuration (scripts/release.sh, docker-compose.release.yml).
# Generated on $(date -u +%Y-%m-%dT%H:%M:%SZ). Local only: gitignored, never commit or share it.
# Delete a line and run \`make release-up\` to generate a new value (after \`make release-reset\`
# for the database passwords and MinIO's, which the existing volumes keep).
#
# Optional settings (uncomment to change; README "Release check"):
# RELEASE_HOST=hireflow.localhost   # the hostname the browser uses (CORS, email links, Caddy)
# RELEASE_TLS=internal          # internal: Caddy's local CA; acme: Let's Encrypt (a public
#                               # hostname); off: plain HTTP behind a tunnel that serves https
# CADDY_TRUSTED_PROXIES=127.0.0.1/32    # off: the tunnel's address(es), e.g. private_ranges
# CADDY_CLIENT_IP_HEADERS=X-Forwarded-For   # off behind Cloudflare: CF-Connecting-IP
# RELEASE_BIND=127.0.0.1        # the host address Caddy listens on (0.0.0.0 on a server)
# RELEASE_HTTPS_PORT=443        # internal: if 443 is taken, the origin gets this port
# RELEASE_HTTP_PORT=8080        # Caddy's port 80 (acme: 80, for Let's Encrypt)
# RELEASE_MAX_REQUEST_BODY=100MB    # like Cloudflare's free plan
# RELEASE_MAILPIT_PORT=8026     # Mailpit's web UI, http://localhost:<port>
# RELEASE_FLOWER_PORT=15555     # Flower (RELEASE_PROFILES=tools)
# SMTP_HOST=mailpit / SMTP_PORT=1025 / SMTP_USERNAME= / SMTP_PASSWORD= / SMTP_STARTTLS=false
# EMAIL_FROM=HireFlow AI <no-reply@hireflow.localhost>
# WORKER_EXTRACT_CONCURRENCY=2
# WORKER_AI_CONCURRENCY=2
# WORKER_DEFAULT_CONCURRENCY=1
# WORKER_AGENT_CONCURRENCY=1
# Registry images instead of building here (README "Release check"): what master published.
# HIREFLOW_TAG=stage2           # or sha-<full git sha> to pin one merge
# The real AI: put your own key here (the stack never reads .env).
# AI_PROVIDER=gemini
# GEMINI_API_KEY=
EOF
  fi
  ensure_secret SECRET_KEY "$(random_hex 32)"
  ensure_secret CHECKPOINT_ENCRYPTION_KEY "$(random_hex 32)"
  ensure_secret POSTGRES_PASSWORD "$(random_hex 24)"
  ensure_secret HIREFLOW_OWNER_PASSWORD "$(random_hex 24)"
  ensure_secret HIREFLOW_APP_PASSWORD "$(random_hex 24)"
  ensure_secret REDIS_PASSWORD "$(random_hex 24)"
  ensure_secret MINIO_ROOT_USER "hireflow-$(random_hex 6)"
  ensure_secret MINIO_ROOT_PASSWORD "$(random_hex 24)"
  ensure_secret FLOWER_USER "flower-$(random_hex 4)"
  ensure_secret FLOWER_PASSWORD "$(random_hex 24)"
  ensure_secret SEED_USERS_PASSWORD "$(random_hex 16)"
  if ((${#generated[@]})); then
    echo "▶ $ENV_FILE: generated ${generated[*]} (values not shown)"
  fi
}

up() {
  ensure_env
  local tag
  tag="$(image_tag)"
  if [[ -n "$tag" ]]; then
    echo "▶ Pulling the images ($tag; project $PROJECT)"
    compose pull backend frontend
  else
    echo "▶ Building the images (project $PROJECT)"
    compose build
  fi
  local started=$SECONDS
  echo "▶ Starting Postgres and (re)applying the database roles' passwords"
  compose up --detach --wait --wait-timeout 120 postgres
  compose exec -T postgres bash /docker-entrypoint-initdb.d/10-roles.sh
  echo "▶ Starting the stack"
  local services=("${SERVICES[@]}")
  if [[ " ${RELEASE_PROFILES:-} " == *" tools "* ]]; then services+=(flower); fi
  compose up --detach --wait --wait-timeout 600 "${services[@]}"
  local healthy=$((SECONDS - started))
  echo "▶ Migrating (as hireflow_owner)"
  compose exec -T backend alembic upgrade head
  echo "▶ Seeding the sign-in accounts"
  compose exec -T backend python -m app.devtools.seed_users
  echo ""
  echo "✅ The release stack is up (healthy ${healthy}s after the build)."
  echo "   App:      $(origin)   (sign in with an account above; the password is"
  echo "             SEED_USERS_PASSWORD in $ENV_FILE)"
  echo "   Mailpit:  http://localhost:$(mailpit_port)"
  if [[ " ${RELEASE_PROFILES:-} " == *" tools "* ]]; then
    echo "   Flower:   http://localhost:$(env_value RELEASE_FLOWER_PORT 15555)   (FLOWER_USER / FLOWER_PASSWORD in $ENV_FILE)"
  fi
  echo "   The certificate is from Caddy's local CA: trust it once (README \"Release check\") or accept the warning."
  echo "   Check it:  make release-check      Demo data:  make release-demo      Stop it:  make release-down"
}

down() {
  [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: nothing to stop."; return 0; }
  echo "▶ Stopping the release stack (the data stays; make release-reset deletes it)"
  compose_all down --remove-orphans
}

# The data volumes; Caddy's (its CA) are kept by `reset`.
DATA_VOLUMES=(postgres_data redis_data minio_data)

reset() {
  [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: nothing to reset."; return 0; }
  echo "▶ Removing the release stack and its data (keeping Caddy's CA and $ENV_FILE)"
  compose_all down --remove-orphans
  for volume in "${DATA_VOLUMES[@]}"; do
    docker volume rm --force "${PROJECT}_${volume}" >/dev/null
  done
  echo "  Removed: ${DATA_VOLUMES[*]}. Start again with: make release-up"
}

purge() {
  [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: nothing to purge."; return 0; }
  echo "▶ Removing the release stack, all its volumes (Caddy's CA too) and its images"
  compose_all down --volumes --remove-orphans --rmi local
  echo "  $ENV_FILE is kept: delete it to generate new secrets on the next make release-up."
  echo "  A root certificate you imported into Windows no longer matches: remove it (README)."
}

CA_FILE="hireflow-release-root.crt"

ca() {
  [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: run make release-up first." >&2; exit 1; }
  compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt >"$CA_FILE"
  echo "▶ Wrote $CA_FILE (Caddy's local root certificate; public, not a secret)."
  echo "  Nothing was installed. To trust it for your Windows user, see README \"Release check\"."
}

stats() {
  local ids
  ids="$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT")"
  [[ -n "$ids" ]] || { echo "The release stack is not running."; return 0; }
  # shellcheck disable=SC2086
  docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' $ids
}

command="${1:-}"
shift || true
case "$command" in
  up) up ;;
  check)
    [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: run make release-up first." >&2; exit 1; }
    RELEASE_PROJECT="$PROJECT" RELEASE_ORIGIN="$(origin)" RELEASE_MAILPIT_PORT="$(mailpit_port)" \
      bash scripts/release-check.sh "$@"
    ;;
  demo)
    [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: run make release-up first." >&2; exit 1; }
    compose exec -T backend python -m app.devtools.seed_demo "$@"
    ;;
  walkthrough)
    [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: run make release-up first." >&2; exit 1; }
    # Read before the cd (.env.release is here); the password reaches Playwright through the
    # environment, never the screen.
    password="$(env_value SEED_USERS_PASSWORD '')"
    release_origin="$(origin)"
    mailpit="http://127.0.0.1:$(mailpit_port)"
    status=0
    (cd frontend && RELEASE_ORIGIN="$release_origin" E2E_MAILPIT_URL="$mailpit" RELEASE_PASSWORD="$password" \
      npx playwright test --config playwright.walkthrough.config.ts "$@") || status=$?
    echo "▶ Screenshots: frontend/walkthrough-results/index.html (and screenshots/)"
    exit "$status"
    ;;
  lighthouse)
    [[ -f "$ENV_FILE" ]] || { echo "No $ENV_FILE: run make release-up first." >&2; exit 1; }
    password="$(env_value SEED_USERS_PASSWORD '')"
    release_origin="$(origin)"
    (cd frontend && RELEASE_ORIGIN="$release_origin" RELEASE_PASSWORD="$password" \
      node release-walkthrough/lighthouse.mjs "$@")
    ;;
  down) down ;;
  reset) reset ;;
  purge) purge ;;
  stats) stats ;;
  ca) ca ;;
  logs) compose logs --no-color "$@" ;;
  ps) compose ps "$@" ;;
  *)
    echo "usage: $0 up|check|demo [--if-empty|--reset]|walkthrough|lighthouse|down|reset|purge|stats|ca|logs [service…]|ps" >&2
    exit 2
    ;;
esac
