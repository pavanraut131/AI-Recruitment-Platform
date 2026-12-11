#!/usr/bin/env bash
# Build once, deploy anywhere (E5-02; EPIC-05 §4.2): the production web image, built without
# environment-specific arguments, serves any hostname. This serves one image on two hostnames
# (alpha.localhost and beta.localhost, which curl and Chromium resolve to this machine) behind the
# one-origin layout of every deployment (/api/* to the backend, the rest to Next), next to a
# running stack whose backend answers the API calls, and checks on each host:
#   - the pages: /login is Next's page, and a signed-out page redirects to /login on that same
#     host (a relative Location, or one naming the host it was asked for);
#   - an API call through the page's host (GET /api/v2/auth/csrf);
#   - in Chromium (Playwright, frontend/release-check/hosts.spec.ts): the login page renders, its
#     own API calls go to the page's origin and succeed, and no request leaves that origin;
# and once, in the image: its client bundle names no API origin (no localhost:8000).
#
# Usage, with a stack running:
#   scripts/web-image-check.sh                         the release stack (part of `make release-check`)
#   WEB_CHECK_PROJECT=hireflow-e2e scripts/web-image-check.sh     next to an E2E stack (CI)
#
# WEB_CHECK_PROJECT  the running stack's Compose project (default hireflow-release); the two
#                    services of docker/web-check/compose.yml join it for the check and are
#                    removed afterwards (the stack itself is not touched)
# WEB_CHECK_IMAGE    an image to check as it is (the release check passes the release stack's
#                    own); by default the image is built here, without build arguments
# WEB_CHECK_PORT     where the two hostnames are served on 127.0.0.1 (default 8098)
# WEB_CHECK_SKIP_BROWSER=1 (or RELEASE_CHECK_SKIP_BROWSER=1) skips the Chromium part.
set -euo pipefail

cd "$(dirname "$0")/.."
# Git Bash on Windows: don't rewrite container paths.
export MSYS_NO_PATHCONV=1
# The stack's own services are not in this file: don't warn about them as orphans.
export COMPOSE_IGNORE_ORPHANS=true

PROJECT="${WEB_CHECK_PROJECT:-hireflow-release}"
PORT="${WEB_CHECK_PORT:-8098}"
HOSTS=(alpha.localhost beta.localhost)
BUILD=0
if [[ -z "${WEB_CHECK_IMAGE:-}" ]]; then
  BUILD=1
  WEB_CHECK_IMAGE="hireflow-web:check"
fi
export WEB_CHECK_IMAGE WEB_CHECK_PORT="$PORT"

compose() {
  docker compose -p "$PROJECT" -f docker/web-check/compose.yml "$@"
}

if [[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.service=backend")" ]]; then
  echo "No backend is running in the Compose project $PROJECT: start the stack first (make release-up)." >&2
  exit 2
fi

work="$(mktemp -d)"
if command -v cygpath >/dev/null 2>&1; then work="$(cygpath -m "$work")"; fi
cleanup() {
  compose rm --force --stop --volumes web_check web_check_proxy >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

passed=0
failed=0
pass() { echo "    ✔ $1"; passed=$((passed + 1)); }
fail() { echo "    ✖ $1" >&2; failed=$((failed + 1)); }
check() { # check <description> <command…>
  local description="$1"
  shift
  if "$@"; then pass "$description"; else fail "$description"; fi
}

if ((BUILD)); then
  echo "  ▶ Building the production web image ($WEB_CHECK_IMAGE, frontend/Dockerfile.e2e, no build arguments)"
  compose build --quiet web_check
fi
echo "  ▶ Serving $WEB_CHECK_IMAGE on ${HOSTS[*]} (port $PORT, next to $PROJECT's backend)"
if ! compose up --detach --wait --no-build web_check web_check_proxy >"$work/up.log" 2>&1; then
  cat "$work/up.log" >&2
  echo "  ✖ the web image did not start" >&2
  exit 1
fi

# How many scripts the bundle has, then the ones naming the development API origin: a count of 0
# (or no answer) means the image could not be read, which fails rather than passes.
bundle="$(compose run --rm --no-deps --entrypoint sh web_check -c \
  'echo "scripts=$(find .next/static -name "*.js" | wc -l)"; grep -rlF "localhost:8000" .next/static || true' \
  2>/dev/null | tr -d '\r' || true)"
scripts="$(sed -n 's/^scripts=//p' <<<"$bundle")"
check "the client bundle names no API origin (${scripts:-no} scripts in .next/static, none with localhost:8000)" \
  bash -c '[[ "${1:-0}" -gt 0 && -z "$(grep -v "^scripts=" <<<"$2")" ]]' _ "$scripts" "$bundle"

# curl over one of the hostnames. Headers to $work/h, body to $work/b; prints the status.
request() { # request <host> <path>
  curl -sS --max-time 30 --resolve "$1:$PORT:127.0.0.1" -o "$work/b" -D "$work/h" -w '%{http_code}' \
    "http://$1:$PORT$2"
}
header() {
  grep -i "^$1:" "$work/h" | head -n 1 | cut -d: -f2- | tr -d '\r' | sed 's/^ *//'
}

for host in "${HOSTS[@]}"; do
  origin="http://$host:$PORT"
  status="$(request "$host" /login)"
  check "$host: GET /login is the Next.js page (200, text/html; got $status)" \
    test "$status" = 200 -a -n "$(header content-type | grep -i text/html)"
  status="$(request "$host" /campaigns)"
  location="$(header location)"
  check "$host: a signed-out page redirects to /login on the same host ($status → ${location:-none})" \
    bash -c '[[ "$1" =~ ^30[1278]$ && ( "$2" == /login* || "$2" == "$3"/login* ) ]]' _ "$status" "$location" "$origin"
  status="$(request "$host" /api/v2/auth/csrf)"
  check "$host: the API answers on the page's host (GET /api/v2/auth/csrf: $status)" \
    bash -c '[[ "$1" == 200 ]] && grep -q "csrf_token" "$2"' _ "$status" "$work/b"
done

if [[ "${WEB_CHECK_SKIP_BROWSER:-${RELEASE_CHECK_SKIP_BROWSER:-0}}" != "1" ]]; then
  origins=""
  for host in "${HOSTS[@]}"; do origins+="http://$host:$PORT "; done
  if (cd frontend && WEB_CHECK_ORIGINS="$origins" \
    npx playwright test --config playwright.release.config.ts hosts.spec.ts --reporter=list >"$work/playwright.log" 2>&1) &&
    # One test per host, run rather than skipped (Playwright exits 0 when all are skipped).
    grep -qE "^ *${#HOSTS[@]} passed" "$work/playwright.log"; then
    pass "in Chromium, on each host: the login page renders and its API calls stay on the page's origin"
  else
    cat "$work/playwright.log" >&2
    fail "in Chromium, on each host: the login page renders and its API calls stay on the page's origin"
  fi
fi

if ((failed)); then
  echo "  ✖ web image check: $failed failed, $passed passed" >&2
  exit 1
fi
echo "  ✔ web image check: all $passed passed"
