#!/usr/bin/env bash
# Proves the release stack behaves like production (sprint 9, R1). Run it with `make release-check`
# (scripts/release.sh check), against a stack started by `make release-up`.
#
# Over HTTPS with curl (the certificate is Caddy's local CA, so -k):
#   - the pages and the API on one origin; a signed-out page redirects to https://…/login;
#   - the API's and the pages' security headers; no Server, Via or X-Powered-By header;
#   - Server-Sent Events arrive through the proxy at once (compressed or not);
#   - the CSRF and session cookies: __Host-hf_csrf and __Host-hf_session, Secure, host-only, /;
#   - a request body over MAX_UPLOAD_REQUEST_MB (25 MB) is the API's 413 problem, through Caddy;
#   - a foreign origin is refused (a sign-in, a signed-in write, the CORS preflight), and so is
#     http:// for the API's own host (which proves the API reads X-Forwarded-Proto from Caddy);
# Inside the stack:
#   - the API records the client's address, not Caddy's, and ignores a made-up X-Forwarded-For;
#   - the API, the workers and beat run as an unprivileged user; the API's lines are JSON with
#     severity;
#   - APP_ENV=staging; check_rls OK; the API and the three workers log
#     database_role_checked role=hireflow_app;
# Build once, deploy anywhere (scripts/web-image-check.sh): the stack's own web image, built without
# arguments, on two more hostnames (alpha.localhost, beta.localhost; 127.0.0.1:8098): its pages,
# the signed-out redirect and an API call on each, in curl and Chromium;
# In Chromium (Playwright, frontend/release-check/), as a user does it:
#   - signing in through the login page keeps the __Host- cookies (an untrusted certificate,
#     ignoreHTTPSErrors); a campaign, an uploaded PDF processed by the workers to a scored
#     candidate (live updates over SSE); an invitation email in Mailpit with an https link that
#     opens the invitation; screenshots in light and dark (frontend/release-check-results/).
#
# RELEASE_CHECK_SKIP_BROWSER=1 skips the Chromium part. Secrets (the seeded accounts' password,
# cookies, tokens) are never printed.
set -euo pipefail

cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1

PROJECT="${RELEASE_PROJECT:-hireflow-release}"
ENV_FILE=".env.release"
ORIGIN="${RELEASE_ORIGIN:-https://hireflow.localhost}"
MAILPIT_URL="http://127.0.0.1:${RELEASE_MAILPIT_PORT:-8026}"
FOREIGN="https://evil.example"
USER_EMAIL="owner@default.example"

compose() {
  docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.release.yml "$@"
}

work="$(mktemp -d)"
# Git Bash: curl is a Windows program, and MSYS_NO_PATHCONV keeps /tmp/… from being translated.
if command -v cygpath >/dev/null 2>&1; then work="$(cygpath -m "$work")"; fi
trap 'rm -rf "$work"' EXIT

passed=0
failed=0
pass() { echo "  ✔ $1"; passed=$((passed + 1)); }
fail() { echo "  ✖ $1" >&2; failed=$((failed + 1)); }
check() { # check <description> <command…>
  local description="$1"
  shift
  if "$@"; then pass "$description"; else fail "$description"; fi
}

# curl over the one origin; -k: Caddy's local CA. Headers to $work/h, body to $work/b; prints the status.
request() {
  curl -sS -k --max-time 30 -o "$work/b" -D "$work/h" -w '%{http_code}' "$@"
}
header() { # header <name>: the value of a response header in $work/h (first one), lowercase name match
  grep -i "^$1:" "$work/h" | head -n 1 | cut -d: -f2- | tr -d '\r' | sed 's/^ *//'
}
set_cookie() { # set_cookie <name>: the Set-Cookie line for that cookie, value removed
  grep -i "^set-cookie: $1=" "$work/h" | head -n 1 | tr -d '\r' | sed -E 's/=[^;]*;/=<value>;/'
}
json_field() { # json_field <name>: a top-level string field of $work/b (no jq needed)
  sed -nE "s/.*\"$1\": *\"([^\"]*)\".*/\1/p" "$work/b" | head -n 1
}

password="$(grep -E '^SEED_USERS_PASSWORD=' "$ENV_FILE" | tail -n 1 | cut -d= -f2-)"
[[ -n "$password" ]] || { echo "SEED_USERS_PASSWORD is missing from $ENV_FILE (make release-up)" >&2; exit 1; }

echo "▶ One origin over HTTPS: $ORIGIN"
status="$(request "$ORIGIN/login")"
check "GET /login is the Next.js page (200, text/html)" \
  test "$status" = 200 -a -n "$(header content-type | grep -i text/html)"
check "the pages' security headers (nosniff, Referrer-Policy, X-Frame-Options, HSTS; no X-Powered-By)" \
  test "$(header x-content-type-options)" = nosniff -a "$(header referrer-policy)" = strict-origin-when-cross-origin \
  -a "$(header x-frame-options)" = DENY -a -n "$(header strict-transport-security)" -a -z "$(header x-powered-by)"
check "no Server or Via header from the proxy, no HTTP/3 advertised" \
  test -z "$(header server)" -a -z "$(header via)" -a -z "$(header alt-svc)"
status="$(request "$ORIGIN/campaigns")"
location="$(header location)"
check "a signed-out page redirects to the login page over https ($status → ${location:-none})" \
  bash -c '[[ "$1" =~ ^30[1278]$ && ( "$2" == /login* || "$2" == "$3"/login* ) ]]' _ "$status" "$location" "$ORIGIN"
static="$(grep -oE '/_next/static/[^"]+\.js' "$work/b" | head -n 1 || true)"
if [[ -z "$static" ]]; then
  request "$ORIGIN/login" >/dev/null
  static="$(grep -oE '/_next/static/[^"]+\.js' "$work/b" | head -n 1 || true)"
fi
status="$(request "$ORIGIN$static")"
check "Next's static files are served (${static:-no script found}: $status)" test -n "$static" -a "$status" = 200

echo "▶ The API's security headers"
status="$(request "$ORIGIN/api/v2/me")"
check "GET /api/v2/me without a session is 401 (got $status)" test "$status" = 401
check "X-Content-Type-Options: nosniff" test "$(header x-content-type-options)" = nosniff
check "Referrer-Policy: no-referrer" test "$(header referrer-policy)" = no-referrer
check "Cache-Control: no-store" test "$(header cache-control)" = no-store
check "no Server header (Caddy's and uvicorn's are off)" test -z "$(header server)"

echo "▶ Cookies: __Host- prefix, Secure, host-only"
status="$(request -c "$work/jar" "$ORIGIN/api/v2/auth/csrf")"
anonymous_token="$(json_field csrf_token)"
csrf_cookie="$(set_cookie __Host-hf_csrf)"
check "GET /auth/csrf sets __Host-hf_csrf ($csrf_cookie)" \
  bash -c '[[ "$1" == *"; Secure"* && "$1" == *"Path=/"* && "$1" != *"Domain="* && "$1" =~ [Ss]ame[Ss]ite=[Ss]trict ]]' _ "$csrf_cookie"
login_body="$(printf '{"email":"%s","password":"%s"}' "$USER_EMAIL" "$password")"
# A made-up X-Forwarded-For: Caddy replaces it, so the session records the real client address.
spoofed="203.0.113.77"
status="$(printf '%s' "$login_body" | request -b "$work/jar" -c "$work/jar" -X POST \
  -H "Origin: $ORIGIN" -H "X-CSRF-Token: $anonymous_token" -H 'Content-Type: application/json' \
  -H "X-Forwarded-For: $spoofed" --data-binary @- "$ORIGIN/api/v2/auth/login")"
session_cookie="$(set_cookie __Host-hf_session)"
session_token="$(json_field csrf_token)"
check "signing in as $USER_EMAIL works (got $status)" test "$status" = 200
check "the session cookie is __Host-hf_session ($session_cookie)" \
  bash -c '[[ "$1" == *"; Secure"* && "$1" == *"HttpOnly"* && "$1" == *"Path=/"* && "$1" != *"Domain="* && "$1" =~ [Ss]ame[Ss]ite=[Ll]ax ]]' _ "$session_cookie"
check "no cookie without the __Host- prefix" bash -c '! grep -qiE "^set-cookie: hf_" "$1"' _ "$work/h"
status="$(request -b "$work/jar" "$ORIGIN/api/v2/me")"
check "GET /api/v2/me with the session is 200 (got $status)" test "$status" = 200

echo "▶ Server-Sent Events through the proxy"
status="$(request -b "$work/jar" -X POST -H "Origin: $ORIGIN" -H "X-CSRF-Token: $session_token" \
  -H 'Content-Type: application/json' --data '{"title":"Release check: event stream","role":"Engineer"}' \
  "$ORIGIN/api/v2/campaigns")"
campaign_id="$(grep -oE '"id": *"[0-9a-f-]{36}"' "$work/b" | head -n 1 | grep -oE '[0-9a-f-]{36}' || true)"
check "a campaign created through the API (got $status)" test "$status" = 201 -a -n "$campaign_id"
# A browser asks for compression; the stream must still arrive at once. curl stops after 5 s.
curl -sS -k -N --compressed --max-time 5 -b "$work/jar" -D "$work/h" -o "$work/b" \
  "$ORIGIN/api/v2/campaigns/$campaign_id/events" 2>/dev/null || true
check "GET /campaigns/{id}/events streams (text/event-stream, 'connected' within 5 s)" \
  bash -c '[[ "$1" == text/event-stream* ]] && grep -q "connected" "$2"' _ "$(header content-type)" "$work/b"

echo "▶ A request body over the API's limit"
# 26 MB, over MAX_UPLOAD_REQUEST_MB (25) and under Caddy's 100 MB: the API's own 413 problem,
# sent before it reads the body.
head -c $((26 * 1024 * 1024)) /dev/zero >"$work/large"
status="$(request -b "$work/jar" -X POST -H "Origin: $ORIGIN" -H "X-CSRF-Token: $session_token" \
  -H 'Content-Type: multipart/form-data; boundary=release-check' --data-binary @"$work/large" \
  "$ORIGIN/api/v2/campaigns/$campaign_id/uploads")"
rm -f "$work/large"
check "a 26 MB upload is 413 application/problem+json from the API (got $status)" \
  test "$status" = 413 -a "$(header content-type)" = application/problem+json

echo "▶ Foreign origins are refused"
status="$(printf '%s' "$login_body" | request -b "$work/jar" -X POST -H "Origin: $FOREIGN" \
  -H "X-CSRF-Token: $anonymous_token" -H 'Content-Type: application/json' --data-binary @- \
  "$ORIGIN/api/v2/auth/login")"
check "a sign-in from $FOREIGN is 403 (got $status)" test "$status" = 403
status="$(request -b "$work/jar" -X POST -H "Origin: $FOREIGN" -H "X-CSRF-Token: $session_token" \
  "$ORIGIN/api/v2/auth/logout")"
check "a signed-in write (sign-out) from $FOREIGN is 403 (got $status)" test "$status" = 403
status="$(request -b "$work/jar" -X POST -H "Origin: http://${ORIGIN#https://}" \
  -H "X-CSRF-Token: $session_token" "$ORIGIN/api/v2/auth/logout")"
check "the same host over http:// is foreign too, so the API sees https (got $status)" test "$status" = 403
status="$(request -X OPTIONS -H "Origin: $FOREIGN" -H 'Access-Control-Request-Method: POST' \
  -H 'Access-Control-Request-Headers: content-type,x-csrf-token' "$ORIGIN/api/v2/campaigns")"
check "the CORS preflight from $FOREIGN gets no Access-Control-Allow-Origin (got $status)" \
  test -z "$(header access-control-allow-origin)"
status="$(request -b "$work/jar" "$ORIGIN/api/v2/me")"
check "the session survived those attempts (GET /me: $status)" test "$status" = 200

echo "▶ Inside the stack"
health="$(compose exec -T backend curl -fsS http://localhost:8000/health || true)"
check "the API runs with APP_ENV=staging" bash -c '[[ "$1" == *"\"env\":\"staging\""* ]]' _ "$health"
# The newest session is the sign-in above: its address is the client's as Caddy saw it (Docker's
# gateway for a request from this machine), not Caddy's own and not the made-up one.
session_ip="$(compose exec -T postgres psql -U hireflow -d hireflow -Atc \
  "SELECT host(ip) FROM user_sessions ORDER BY created_at DESC LIMIT 1" 2>/dev/null | tr -d '\r' || true)"
caddy_ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' \
  "$(compose ps -q caddy)" 2>/dev/null | tr -d ' ' || true)"
check "the API sees the client's address through Caddy (session ip $session_ip; not Caddy's $caddy_ip, not the spoofed $spoofed)" \
  bash -c '[[ -n "$1" && "$1" != "$2" && "$1" != "$3" ]]' _ "$session_ip" "$caddy_ip" "$spoofed"
rls="$(compose exec -T backend python -m app.devtools.check_rls 2>&1 || true)"
check "$(tail -n 1 <<<"$rls")" bash -c '[[ "$(tail -n 1 <<<"$1")" == "check_rls: OK" ]]' _ "$rls"
for service in backend worker_extract worker_ai worker_default worker_agent; do
  line="$(compose logs --no-color "$service" 2>/dev/null | grep database_role_checked | tail -n 1 || true)"
  check "$service logs database_role_checked role=hireflow_app" \
    bash -c '[[ "$1" =~ role[\"=:\ ]+hireflow_app ]]' _ "$line"
done
users=""
for service in backend worker_extract worker_ai worker_default worker_agent celery_beat; do
  users+="$service=$(compose exec -T "$service" id -un 2>/dev/null | tr -d '\r' || true) "
done
check "the API, the workers and beat run as an unprivileged user (${users% })" \
  bash -c '[[ "$1" != *"=root"* && "$1" != *"= "* && "$1" != *"=" ]]' _ "${users% }"
line="$(compose logs --no-color backend 2>/dev/null | grep database_role_checked | tail -n 1 || true)"
check "the API's log lines are JSON with severity" \
  bash -c '[[ "$1" == *"\"severity\": \"INFO\""* ]]' _ "$line"

echo "▶ The same web image on two more hostnames (build once, deploy anywhere)"
if WEB_CHECK_PROJECT="$PROJECT" WEB_CHECK_IMAGE="hireflow-release/frontend:local" bash scripts/web-image-check.sh; then
  pass "the frontend image serves alpha.localhost and beta.localhost too, unchanged"
else
  fail "the frontend image on two more hostnames (scripts/web-image-check.sh)"
fi

if [[ "${RELEASE_CHECK_SKIP_BROWSER:-0}" != "1" ]]; then
  echo "▶ In Chromium: sign-in, an upload to a scored candidate, an invitation email (Playwright)"
  if (cd frontend && RELEASE_ORIGIN="$ORIGIN" E2E_MAILPIT_URL="$MAILPIT_URL" \
    RELEASE_USER_EMAIL="$USER_EMAIL" RELEASE_PASSWORD="$password" \
    npx playwright test --config playwright.release.config.ts); then
    pass "the browser journey (screenshots: frontend/release-check-results/screenshots/)"
  else
    fail "the browser journey (report: cd frontend && npx playwright show-report release-check-results/report)"
  fi
fi

echo ""
if ((failed)); then
  echo "✖ release check: $failed failed, $passed passed" >&2
  exit 1
fi
echo "✅ release check: all $passed passed"
