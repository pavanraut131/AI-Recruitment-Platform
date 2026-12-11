#!/usr/bin/env bash
# Deletes old HireFlow images from GitHub Container Registry (E5-05; EPIC-05 §6.4), keeping:
#   - the newest KEEP (30) versions tagged sha-<git sha>, the newest always among them;
#   - every version with a tag of another kind: stage2 (what the VM runs), v<date>-<n> releases;
#   - every untagged version a kept one refers to (the per-architecture images and attestations
#     a multi-architecture tag points at), and any untagged version younger than GRACE_HOURS (a
#     build in progress pushes its digests before the merge job tags them).
# Everything else is deleted: older sha- versions, and untagged versions nothing kept refers to.
#
#   OWNER=pavanraut131 scripts/ghcr-cleanup.sh hireflow-backend hireflow-web
#
# Environment: OWNER (the account the packages belong to), GH_TOKEN (packages: write; in Actions,
# the workflow's GITHUB_TOKEN), KEEP (default 30), GRACE_HOURS (default 48), DRY_RUN=true to list
# what would be deleted without deleting it. Needs gh, jq and `docker buildx imagetools` logged in
# to ghcr.io (to read a kept tag's manifest list).
set -euo pipefail

OWNER="${OWNER:?set OWNER, the account the packages belong to}"
KEEP="${KEEP:-30}"
GRACE_HOURS="${GRACE_HOURS:-48}"
DRY_RUN="${DRY_RUN:-false}"
REGISTRY="ghcr.io/${OWNER,,}"

((KEEP >= 1)) || { echo "KEEP must be at least 1 (the newest version is never deleted)" >&2; exit 2; }
(($# > 0)) || { echo "usage: $0 PACKAGE…" >&2; exit 2; }

# /users/… or /orgs/…, depending on the owner.
case "$(gh api "users/$OWNER" --jq .type)" in
  Organization) scope="orgs/$OWNER" ;;
  *) scope="users/$OWNER" ;;
esac

errors=0
now="$(date -u +%s)"

# Every digest an image index (or manifest) refers to, recursively: the platform images and their
# attestation manifests.
referenced_digests() {
  local ref="$1" raw
  raw="$(docker buildx imagetools inspect --raw "$ref")" || return 1
  jq -r '.manifests[]? | [.digest, .mediaType] | @tsv' <<<"$raw" | while IFS=$'\t' read -r child type; do
    [[ -n "$child" ]] || continue
    echo "$child"
    if [[ "$type" == *index* || "$type" == *manifest.list* ]]; then
      referenced_digests "${ref%@*}@$child" || return 1
    fi
  done
}

delete_version() {
  local package="$1" id="$2" what="$3"
  if [[ "$DRY_RUN" == "true" ]]; then
    echo "  would delete $what"
    return 0
  fi
  if gh api --method DELETE "$scope/packages/container/$package/versions/$id" >/dev/null; then
    echo "  deleted $what"
  else
    echo "::warning title=GHCR cleanup::$package: could not delete $what"
    errors=$((errors + 1))
  fi
}

for package in "$@"; do
  echo "▶ $REGISTRY/$package (keep the newest $KEEP sha- versions; dry run: $DRY_RUN)"
  if ! versions="$(gh api --paginate "$scope/packages/container/$package/versions?per_page=100" \
    --jq '.[] | [.id, .name, .created_at, ((.metadata.container.tags // []) | join(","))] | @tsv')"; then
    echo "::warning title=GHCR cleanup::$package: cannot list its versions (not published yet, or no access)"
    continue
  fi
  # Newest first.
  versions="$(sort -t $'\t' -k3,3r <<<"$versions")"

  kept_refs=()
  delete_tagged=()
  sha_seen=0
  while IFS=$'\t' read -r id digest created tags; do
    [[ -n "$id" && -n "$tags" ]] || continue
    other_tags="$(tr ',' '\n' <<<"$tags" | grep -v '^sha-' || true)"
    if [[ -n "$other_tags" ]]; then
      kept_refs+=("$REGISTRY/$package@$digest") # stage2, a release: always kept
      [[ ",$tags" == *",sha-"* ]] && sha_seen=$((sha_seen + 1))
    elif ((sha_seen < KEEP)); then
      sha_seen=$((sha_seen + 1))
      kept_refs+=("$REGISTRY/$package@$digest")
    else
      delete_tagged+=("$id"$'\t'"$tags ($digest, $created)")
    fi
  done <<<"$versions"
  echo "  kept: ${#kept_refs[@]} tagged versions; to delete: ${#delete_tagged[@]}"

  for entry in "${delete_tagged[@]}"; do
    delete_version "$package" "${entry%%$'\t'*}" "${entry#*$'\t'}"
  done

  # Untagged versions: only if every kept tag's manifest list could be read, so nothing a kept
  # tag needs is ever deleted.
  referenced=""
  readable=true
  for ref in "${kept_refs[@]}"; do
    if ! children="$(referenced_digests "$ref")"; then
      echo "::warning title=GHCR cleanup::$package: cannot read $ref; untagged versions left alone"
      readable=false
      break
    fi
    referenced+="${ref#*@}"$'\n'"$children"$'\n'
  done
  [[ "$readable" == "true" ]] || continue

  orphans=0
  while IFS=$'\t' read -r id digest created tags; do
    [[ -n "$id" && -z "$tags" ]] || continue
    grep -qxF "$digest" <<<"$referenced" && continue
    age_hours=$(((now - $(date -u -d "$created" +%s)) / 3600))
    ((age_hours >= GRACE_HOURS)) || continue
    orphans=$((orphans + 1))
    delete_version "$package" "$id" "untagged $digest ($created)"
  done <<<"$versions"
  echo "  untagged versions no kept tag refers to: $orphans"
done

if ((errors)); then
  echo "::error title=GHCR cleanup::$errors version(s) could not be deleted. Package settings → Manage Actions access: the repository needs the Admin role."
  exit 1
fi
