#!/usr/bin/env bash
# Tests restart-safe.sh on throwaway containers. Never points at a real install.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd); W=$(mktemp -d); P=rs-selftest-$$; IMG=${SELFTEST_IMAGE:-python:3.12-slim}
trap 'cd /; docker compose -p "$P" -f "$W/app/docker-compose.yaml" down -v >/dev/null 2>&1; docker rmi "$P:release" >/dev/null 2>&1; rm -rf "$W"' EXIT
export DOGRAH_DIR=$W/app DOGRAH_API=$P-api-1 DOGRAH_BACKUPS=$W/backups; mkdir -p "$W/app" "$W/rel" "$W/backups"; cd "$W/app"
cat > docker-compose.yaml <<Y
name: $P
services:
  api: {image: "$IMG", command: sleep 9999, stop_grace_period: 0s, environment: {A: "\${FOO:-x}"}}
  worker: {image: "$IMG", command: sleep 9999, stop_grace_period: 0s}
Y
printf 'FOO=hey\nCOMPOSE_FILE=docker-compose.yaml\n' > .env
docker tag "$IMG" "$P:release"
echo "{\"services\":{\"api\":{\"image\":\"$P:release\",\"environment\":{\"S\":\"a\$\$b\"}}}}" > "$W/rel/api.json"
want() { local code=$1 text=$2; shift 2; local out rc=0; out=$(bash "$HERE/restart-safe.sh" "$@" 2>&1) || rc=$?
  if [ "$rc" = "$code" ] && grep -q "$text" <<<"$out"; then echo "ok   $code $text"; else echo "FAIL wanted $code '$text', got $rc:"; echo "$out"; exit 1; fi; }
docker compose up -d >/dev/null 2>&1
want 0 "SAFE, a normal"
docker compose -f "$W/app/docker-compose.yaml" -f "$W/rel/api.json" up -d --no-deps api >/dev/null 2>&1
before=$(cat .env)
want 2 "NOT SAFE"
[ "$before" = "$(cat .env)" ] || { echo "FAIL the check changed .env"; exit 1; }
mv "$W/rel/api.json" "$W/rel/gone"; want 1 "files are missing" --fix; mv "$W/rel/gone" "$W/rel/api.json"
sed -i 's/hey/other/' .env; want 1 "does not match what is running" --fix; grep -q '^FOO=other$' .env; sed -i 's/other/hey/' .env
[ "$before" = "$(cat .env)" ] || { echo "FAIL a refused fix changed .env"; exit 1; }
id=$(docker inspect -f '{{.Id}}' "$DOGRAH_API")
want 0 "DONE" --fix
want 0 "SAFE, a normal"
docker compose up -d >/dev/null 2>&1
[ "$id" = "$(docker inspect -f '{{.Id}}' "$DOGRAH_API")" ] || { echo "FAIL a plain restart replaced the app"; exit 1; }
echo "PASS: a plain restart kept the running version"
