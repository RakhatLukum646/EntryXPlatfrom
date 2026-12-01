#!/usr/bin/env bash
# Installed root-owned at /usr/local/sbin/entryx-deploy. Never sources application .env.
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export GIT_TERMINAL_PROMPT=0
readonly ROOT=/srv/entryx
[[ $# == 1 && "$1" =~ ^[0-9a-f]{40}$ ]] || exit 64
readonly target=$1
[[ $EUID == 0 ]] || { echo 'Run through the installed sudo dispatcher.' >&2; exit 77; }
exec 9>/run/lock/entryx-deploy.lock
flock -n 9 || { echo 'Another deployment is running.' >&2; exit 75; }
gitrepo() { sudo -u ubuntu git -C "$ROOT" "$@"; }
compose() { (cd "$ROOT/bridge" && docker compose -f docker-compose.yml -f compose.server.yaml "$@"); }
[[ -z "$(gitrepo status --porcelain --untracked-files=normal)" ]] || {
  echo 'Deployment stopped: server checkout has local changes. Nothing was overwritten.' >&2; exit 65;
}
gitrepo fetch origin main --quiet
[[ "$target" == "$(gitrepo rev-parse origin/main)" ]] || {
  echo 'Deployment stopped: this is no longer the newest main revision. Run the workflow again.' >&2; exit 65;
}
previous=$(gitrepo rev-parse HEAD)
stamp=$(date -u +%Y%m%d-%H%M%S)
backup="$ROOT/.secrets/deployments/$stamp-$target"
release="$ROOT/.secrets/releases/$target"
mkdir -p "$backup" "$release"
printf '%s\n' "$previous" > "$backup/previous-commit"
old_image=$(docker inspect entryx-bridge-1 --format '{{.Image}}')
rollback_image="entryx-bridge:rollback-$stamp"
docker tag "$old_image" "$rollback_image"
printf 'services:\n  bridge:\n    image: %s\n' "$rollback_image" > "$backup/rollback.compose.yaml"
gitrepo archive "$previous" > "$backup/source.tar"
cp "$ROOT/bridge/.env" "$backup/bridge.env"
gitrepo archive "$target" | tar -xf - -C "$release"
log="$backup/deploy.log"
activated=0
stopped=0
success=0
health() { "$ROOT/.venv/bin/python" /usr/local/lib/entryx-deploy/verify.py; }
cleanup() {
  result=$?
  trap - EXIT
  if [[ $success == 0 ]]; then
    echo "Deployment failed. Private diagnostics: $backup" >&2
    if [[ $activated == 1 ]]; then
      echo 'Restoring the previous code and bridge image.' >&2
      if gitrepo checkout --detach --quiet "$previous" >> "$log" 2>&1 &&
         docker tag "$rollback_image" entryx-bridge:latest >> "$log" 2>&1 &&
         (cd "$ROOT/bridge" && docker compose -f docker-compose.yml -f compose.server.yaml \
           -f "$backup/rollback.compose.yaml" up -d --no-deps --no-build --pull never bridge) >> "$log" 2>&1; then
        # Keep a failed release's new business data; database backups are for deliberate recovery.
        sleep 3
        health >> "$log" 2>&1 || echo 'Previous container started; check its health manually.' >&2
      else
        echo 'Automatic rollback failed; use the saved revision and image in the private backup.' >&2
      fi
    elif [[ $stopped == 1 ]]; then
      compose up -d --no-deps --no-build --pull never bridge >> "$log" 2>&1 || true
    fi
    [[ $result != 0 ]] || result=1
  fi
  exit "$result"
}
trap cleanup EXIT
echo 'Building the tested revision; current application remains running.'
docker build --network host -t "entryx-bridge:release-$target" -f "$release/bridge/Dockerfile" "$release" > "$log" 2>&1
if ! gitrepo diff --quiet "$previous" "$target" -- process/stages.yaml bridge/setup_crm.py; then
  echo 'Backing up Twenty and updating CRM fields.'
  docker exec twenty-db-1 sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$backup/twenty.dump"
  docker run --rm --network twenty_default --env-file "$ROOT/bridge/.env" \
    -e TWENTY_URL=http://server:3000 "entryx-bridge:release-$target" python setup_crm.py >> "$log" 2>&1
fi
echo 'Saving bridge data and activating the release.'
compose stop -t 30 bridge >> "$log" 2>&1
stopped=1
python3 - "$ROOT" "$backup" <<'PY'
from pathlib import Path
import sqlite3,sys,shutil
root,backup=map(Path,sys.argv[1:])
for path in (root/'bridge/data').glob('*.db'):
    with sqlite3.connect(path) as source, sqlite3.connect(backup/path.name) as target:
        source.backup(target)
secret=root/'bridge/data/app_secret'
if secret.exists():shutil.copy2(secret,backup/'app_secret')
PY
if [[ -d "$ROOT/bridge/data/files" ]]; then tar -czf "$backup/files.tgz" -C "$ROOT/bridge/data" files; fi
activated=1
gitrepo checkout --detach --quiet "$target" >> "$log" 2>&1
docker tag "entryx-bridge:release-$target" entryx-bridge:latest
compose up -d --no-deps --no-build --pull never bridge >> "$log" 2>&1
if ! gitrepo diff --quiet "$previous" "$target" -- dify/ssrf_proxy dify/compose.server.yaml; then
  echo 'Updating changed Dify proxies.'
  (cd "$ROOT/dify" && docker compose up -d --no-deps --force-recreate ssrf_proxy agent_ssrf_proxy) >> "$log" 2>&1
fi
ready=0
for attempt in {1..18}; do
  if health >> "$log" 2>&1; then ready=1; break; fi
  sleep 3
done
[[ $ready == 1 ]] || { echo 'Release health checks failed.' >&2; exit 1; }
printf '%s\n' "$target" > "$ROOT/.secrets/deployed-commit"
success=1
echo "Deployment successful: $target"
