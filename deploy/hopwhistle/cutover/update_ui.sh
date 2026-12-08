#!/usr/bin/env bash
# Production white-label UI deployer. Never deploy main or a mutable upstream UI tag.
# sudo bash update_ui.sh --pin-running  # one-time adoption of the verified recovery build
# sudo bash update_ui.sh                # approved customization branch tip
# sudo bash update_ui.sh <full-sha>      # approved customization branch commit
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/common.sh"

BASELINE=5404533de6beeaad493a4aa2b7acaa334905cff1
APPROVED_BRANCH=hopwhistle/customizations
UI_SRC=/opt/dograh-ui-src
UI_REMOTE=https://github.com/bbarnes4318/dograh.git
BUILDER_NAME=hopwhistle-ui-limited-$$
REQUESTED="${1:-}"
[[ $# -le 1 ]] || die "usage: update_ui.sh [--pin-running|full-sha]"
[[ -z "${UI_BRANCH:-}" && -z "${UI_IMAGE:-}" ]] \
    || die "UI_BRANCH/UI_IMAGE overrides are disabled; use the approved branch or a full SHA"
[[ -z "$REQUESTED" || "$REQUESTED" == --pin-running || "$REQUESTED" =~ ^[0-9a-f]{40}$ ]] \
    || die "only a full approved commit SHA is accepted"
require_root
mkdir -p "$BACKUP_ROOT"
exec 9>"$LOCK_FILE"
flock -n 9 || die "another production switch is running"
[[ ! -e "$IN_PROGRESS_LINK" ]] || die "unfinished API switch; resolve it first"

configured_image() {
    compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["ui"]["image"])'
}
image_id() { docker image inspect -f '{{.Id}}' "$1"; }
verify_image() {
    # Offline check of actual compiled routes and assets, not just source names.
    docker run --rm --network none --entrypoint node "$1" -e '
const fs = require("fs");
const routes = require("/app/.next/server/app-paths-manifest.json");
for (const route of ["/workflow/page", "/live-results/page", "/voice-studio/page", "/inbound-routing/page", "/api/fish/[...path]/route"]) {
  if (!routes[route]) throw Error("Missing customized route: " + route);
}
for (const brand of ["netenroll", "life-leads-plus", "home-payouts", "holiday-voices"]) {
  for (const asset of ["wordmark.png", "favicon-32.png"]) {
    if (!fs.statSync("/app/public/brands/" + brand + "/" + asset).size) throw Error("Empty brand asset");
  }
}
'
}
set_pin() {
    python3 "$HERE/pin_ui_image.py" "$COMPOSE_DIR" "$1" "$2"
}
CURRENT="$(configured_image)"
CID="$(compose ps -q ui)"
[[ -n "$CID" ]] || die "production UI is not running"
CURRENT_ID="$(docker inspect -f '{{.Image}}' "$CID")"
[[ "$(image_id "$CURRENT")" == "$CURRENT_ID" ]] || die "configured UI tag differs from running image; investigate first"

if [[ "$REQUESTED" == --pin-running ]]; then
    [[ "$CURRENT" == dograh-ui:voicestudio ]] || die "legacy UI alias is not configured; no pin needed"
    [[ "$(image_id dograh-ui:build-5404533d)" == "$CURRENT_ID" ]] \
        || die "running UI does not match the recovered baseline"
    verify_image "$CURRENT_ID"
    PIN="dograh-ui:netenroll-$BASELINE"
    if docker image inspect "$PIN" >/dev/null 2>&1; then
        [[ "$(image_id "$PIN")" == "$CURRENT_ID" ]] || die "pin already exists with different content"
    else
        docker tag "$CURRENT_ID" "$PIN"
    fi
    set_pin "$CURRENT" "$PIN"
    log "PINNED $PIN; no containers recreated"
    exit 0
fi

[[ "$CURRENT" =~ ^dograh-ui:netenroll-[0-9a-f]{40}(-[0-9]+)?$ ]] \
    || die "run --pin-running first; refusing to deploy into a mutable or stock image configuration"
verify_image "$CURRENT_ID"

free_gb=$(( $(df -Pk /var/lib/docker | awk 'NR==2 {print $4}') / 1024 / 1024 ))
(( free_gb >= ${MIN_FREE_GB:-10} )) || die "insufficient Docker disk space"

# This checkout is never used by update_api.sh.
[[ ! -L "$UI_SRC" ]] || die "UI source directory must not be a symlink"
[[ -d "$UI_SRC/.git" ]] || git clone --quiet "$UI_REMOTE" "$UI_SRC"
[[ -z "$(git -C "$UI_SRC" status --porcelain)" ]] || die "UI source checkout has local changes"
git -C "$UI_SRC" fetch --quiet "$UI_REMOTE" "refs/heads/$APPROVED_BRANCH"
TIP="$(git -C "$UI_SRC" rev-parse FETCH_HEAD)"
SHA="${REQUESTED:-$TIP}"
git -C "$UI_SRC" merge-base --is-ancestor "$SHA" "$TIP" \
    || die "requested commit is not on the approved UI branch"
git -C "$UI_SRC" merge-base --is-ancestor "$BASELINE" "$SHA" \
    || die "requested commit predates or diverges from the restored UI baseline"
git -C "$UI_SRC" checkout --quiet --detach "$SHA"
[[ "$(git -C "$UI_SRC" rev-parse HEAD)" == "$SHA" ]] || die "source SHA mismatch"
grep -Eq 'DEFAULT_BRAND: BrandKey = "netenroll"' "$UI_SRC/ui/src/lib/brand.ts" \
    || die "NetEnroll default branding missing"
grep -q 'send_sms' "$UI_SRC/ui/src/app/tools/config.tsx" || die "Send SMS tool missing"
for feature in live-results voice-studio inbound-routing; do
    [[ -s "$UI_SRC/ui/src/app/$feature/page.tsx" ]] || die "Missing $feature"
done

cores="$(nproc)"; half=$(( cores / 2 )); (( half >= 1 )) || half=1
NEW_TAG="dograh-ui:netenroll-$SHA-$(date +%s)"
if docker image inspect "$NEW_TAG" >/dev/null 2>&1; then die "release tag already exists"; fi
docker buildx create --name "$BUILDER_NAME" --driver docker-container \
    --driver-opt "cpuset-cpus=0-$((half - 1))" --bootstrap >/dev/null
trap 'docker buildx rm "$BUILDER_NAME" >/dev/null 2>&1 || true' EXIT
nice -n 10 docker buildx build --builder "$BUILDER_NAME" \
    --file "$UI_SRC/ui/Dockerfile" --tag "$NEW_TAG" \
    --label "org.opencontainers.image.revision=$SHA" \
    --label "com.netenroll.ui.branch=$APPROVED_BRANCH" --load "$UI_SRC"
verify_image "$NEW_TAG"
[[ "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$NEW_TAG")" == "$SHA" ]] \
    || die "built image revision mismatch"

wait_ui_healthy() {
    local cid deadline status
    cid="$(compose ps -a -q ui)"
    [[ -n "$cid" ]] || return 1
    deadline=$(( $(date +%s) + 180 ))
    while (( $(date +%s) < deadline )); do
        status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid")" || return 1
        [[ "$status" == healthy ]] && return 0
        [[ "$status" == exited || "$status" == dead ]] && return 1
        sleep 5
    done
    return 1
}

# Preserve the prior immutable tag and record the API identity. Never retag
# voicestudio or recreate any dependency.
API_BEFORE="$(compose ps -q api)"
[[ "$(configured_image)" == "$CURRENT" && "$(docker inspect -f '{{.Image}}' "$(compose ps -q ui)")" == "$CURRENT_ID" ]] \
    || die "production UI changed during build"
set_pin "$CURRENT" "$NEW_TAG"
if compose up -d --no-deps --force-recreate --pull never ui &&
    wait_ui_healthy &&
    [[ "$(docker inspect -f '{{.Image}}' "$(compose ps -q ui)")" == "$(image_id "$NEW_TAG")" ]]; then
    [[ "$(compose ps -q api)" == "$API_BEFORE" ]] || die "API changed externally during deployment"
    log "UI UPDATE DONE ($SHA); previous image retained at $CURRENT"
else
    log "UI update failed; restoring previous image pin"
    set_pin "$NEW_TAG" "$CURRENT"
    compose up -d --no-deps --force-recreate --pull never ui
    wait_ui_healthy || die "previous UI did not recover; inspect UI logs"
    die "UI update failed and was rolled back"
fi
