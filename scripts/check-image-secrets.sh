#!/usr/bin/env bash
# Fails if a built image carries a secret (E5-05; EPIC-05 §6.4: the images are public and every
# secret comes from the environment at run time, .env.release on a host).
#
#   scripts/check-image-secrets.sh IMAGE
#
# IMAGE must be in the local Docker image store (built with --load, or pulled). Checks, in order:
#   1. the image's environment (ENV): no variable named like a secret, no URL with a password,
#      no value that looks like a key or token;
#   2. its build history (ARG and ENV values, RUN lines): the same;
#   3. its filesystem (`docker export`):
#      - no file that holds credentials by convention (.env, .env.*, .netrc, .npmrc, .pypirc,
#        .git-credentials, SSH keys, .p12/.pfx/.jks keystores, credentials.json, a .git or .ssh
#        directory);
#      - no private key block and no token of a known format (Google API keys, which Gemini uses;
#        GitHub, AWS, Slack, Stripe, OpenAI and Anthropic keys) in any text file;
#      - no HireFlow secret (SECRET_KEY, GEMINI_API_KEY, the passwords in .env.release, the OIDC
#        client secrets) assigned a value in an env, shell or configuration file.
#
# Third-party package trees (site-packages, node_modules, /usr/lib, /usr/share) are left out of the
# filesystem checks: they come byte for byte from PyPI, npm and Debian or Alpine, so a key in them
# (tornado's test certificate, for example) is public already and not one of ours. Source code is
# left out of the third check (the settings' defaults, the tests' fake values); the first two catch
# any value that reaches the running process.
#
# Linux only (CI); on Windows, run it from WSL or a Linux container.
set -euo pipefail

image="${1:?usage: $0 IMAGE}"
found=0

fail() {
  found=1
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
    echo "::error title=Secret in the image::$image: $*"
  else
    echo "✗ $image: $*" >&2
  fi
}

# Variable names that hold secrets, here or in a dependency (an underscore-separated word).
SECRET_NAME_RE='(^|_)(SECRET|SECRETS|PASSWORD|PASSWD|PASS|TOKEN|APIKEY|API_KEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIALS)(_|$)'
# Values of a known format: private keys, Google API keys (Gemini), GitHub, AWS, Slack, Stripe,
# OpenAI and Anthropic keys.
TOKEN_RE='-----BEGIN ((RSA|DSA|EC|OPENSSH|ENCRYPTED|PGP) )?PRIVATE KEY( BLOCK)?-----|AIza[0-9A-Za-z_-]{35}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,}|(AKIA|ASIA)[0-9A-Z]{16}|xox[abprs]-[0-9A-Za-z-]{10,}|sk_live_[0-9A-Za-z]{20,}|sk-(proj|ant)-[0-9A-Za-z_-]{20,}'
# A URL with a password: scheme://user:password@host.
URL_PASSWORD_RE='[a-z][a-z0-9+.-]*://[^/:@[:space:]]+:[^/@[:space:]]+@'
# HireFlow's secrets (.env.example, docker-compose.release.yml) assigned a value, as in an env file.
HIREFLOW_SECRET_RE='^[[:space:]]*(export[[:space:]]+)?(SECRET_KEY|CHECKPOINT_ENCRYPTION_KEY|GEMINI_API_KEY|[A-Z_]*PASSWORD|MINIO_ROOT_USER|MINIO_ACCESS_KEY|MINIO_SECRET_KEY|[A-Z_]*CLIENT_SECRET|FLOWER_USER|DATABASE_URL|SYNC_DATABASE_URL|MIGRATION_DATABASE_URL|REDIS_URL|CELERY_BROKER_URL|CELERY_RESULT_BACKEND)[[:space:]]*[=:][[:space:]]*[^[:space:]]'

echo "▶ $image"

# ── 1. The environment ─────────────────────────────────────────────────────────────────────────
env_lines="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$image")"
while IFS= read -r line; do
  [[ -n "$line" ]] || continue
  name="${line%%=*}"
  value="${line#*=}"
  if [[ "$name" =~ $SECRET_NAME_RE ]]; then
    fail "ENV $name: a variable named like a secret (pass it at run time instead)"
  fi
  if grep -qE -- "$TOKEN_RE" <<<"$value" || grep -qE -- "$URL_PASSWORD_RE" <<<"$value"; then
    fail "ENV $name: the value looks like a key, a token or a URL with a password"
  fi
done <<<"$env_lines"
echo "  environment: $(grep -c . <<<"$env_lines" || true) variables checked"

# ── 2. The build history (ARG/ENV values and RUN lines end up here) ────────────────────────────
history="$(docker history --no-trunc --format '{{.CreatedBy}}' "$image")"
if grep -nE -- "$TOKEN_RE|$URL_PASSWORD_RE" <<<"$history" >/dev/null; then
  fail "the build history holds a key, a token or a URL with a password"
fi
# NAME=value with a secret's name, in ENV/ARG lines ("ENV NAME=value", "|1 NAME=value /bin/sh …").
while IFS= read -r assignment; do
  name="${assignment%%=*}"
  if [[ "$name" =~ $SECRET_NAME_RE ]]; then
    fail "the build history sets $name (a build argument or ENV named like a secret)"
  fi
done < <(grep -oE '(^|[[:space:]])[A-Z][A-Z0-9_]*=' <<<"$history" | tr -d ' \t' | sort -u)
echo "  history: $(grep -c . <<<"$history" || true) layers checked"

# ── 3. The filesystem ─────────────────────────────────────────────────────────────────────────
root="$(mktemp -d)"
cid="$(docker create "$image")"
cleanup() {
  docker rm --force "$cid" >/dev/null 2>&1 || true
  chmod -R u+rwX "$root" 2>/dev/null || true
  rm -rf "$root"
}
trap cleanup EXIT

docker export "$cid" | tar -x -C "$root" --no-same-owner --no-same-permissions \
  --exclude='dev/*' --exclude='proc/*' --exclude='sys/*' 2>/dev/null || true
chmod -R u+rX "$root" 2>/dev/null || true

# Every path below is printed relative to the image's root (/app/.env, not $root/app/.env).
prune=(
  \( -path "$root/proc" -o -path "$root/sys" -o -path "$root/dev"
  -o -path "$root/usr/lib" -o -path "$root/usr/share" -o -path "$root/usr/include"
  -o -path "$root/var/lib/dpkg" -o -path "$root/var/lib/apt" -o -path "$root/var/cache"
  -o -name site-packages -o -name dist-packages -o -name node_modules \) -prune
)

credential_files="$(
  find "$root" "${prune[@]}" -o \( \
    \( -type d \( -name .git -o -name .ssh \) \) -o \
    \( -name '.env' -o -name '.env.*' -o -name '.envrc' -o -name '*.env' \
    -o -name '.netrc' -o -name '.npmrc' -o -name '.pypirc' -o -name '.git-credentials' \
    -o -name '.dockercfg' -o -name 'id_rsa*' -o -name 'id_dsa*' -o -name 'id_ecdsa*' \
    -o -name 'id_ed25519*' -o -name '*.p12' -o -name '*.pfx' -o -name '*.jks' \
    -o -name '*.keystore' -o -name 'credentials.json' -o -name 'client_secret*.json' \
    -o -name 'service-account*.json' \) \
    \) ! -name '.env.example' ! -name '.env.sample' ! -name '.env.template' -print
)"
while IFS= read -r path; do
  [[ -n "$path" ]] && fail "${path#"$root"}: a file or directory that holds credentials"
done <<<"$credential_files"

# Text files only (-I skips binaries); file names with any character (-print0).
token_files="$(find "$root" "${prune[@]}" -o -type f -print0 | xargs -0 -r grep -lIE -- "$TOKEN_RE" || true)"
while IFS= read -r path; do
  [[ -n "$path" ]] && fail "${path#"$root"}: a private key or a token of a known format"
done <<<"$token_files"

config_files="$(
  find "$root" "${prune[@]}" -o -type f \( -name '*.env' -o -name '.env*' -o -name '*.ini' \
    -o -name '*.cfg' -o -name '*.conf' -o -name '*.properties' -o -name '*.sh' \
    -o -name '*.yml' -o -name '*.yaml' -o -name '*.toml' -o -name '*.txt' \) -print0 |
    xargs -0 -r grep -lIE -- "$HIREFLOW_SECRET_RE" || true
)"
while IFS= read -r path; do
  [[ -n "$path" ]] && fail "${path#"$root"}: assigns a value to one of HireFlow's secrets"
done <<<"$config_files"

files_checked="$(find "$root" "${prune[@]}" -o -type f -print | wc -l)"
echo "  filesystem: $files_checked files checked (third-party package trees left out)"

if ((found)); then
  echo "✗ $image carries a secret: see above. Remove it from the build context or the Dockerfile." >&2
  exit 1
fi
echo "✓ no secrets found in $image"
