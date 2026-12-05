#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
repo=https://github.com/MSN-Afterlife/ayla.git
state=/var/lib/contabo-ayla-staging-pull
# Keep BuildKit client metadata inside StateDirectory with ProtectHome enabled.
export DOCKER_CONFIG="$state/docker"
install -d -m 0700 "$DOCKER_CONFIG"
over=/opt/ayla/staging/contabo-bot.override.yml
helper=/usr/local/sbin/ayla-contabo-compose
lock=/opt/ayla/locks/staging.lock
case "${1:-}" in ""|--dry-run) ;; *) exit 64;; esac
test -x "$helper"
test -f "$over" && test ! -L "$over"
test -f "$lock" && test ! -L "$lock"
# Share the existing staging coordination lock. Never acquire the production lock.
exec 9<>"$lock"
flock -w 15 9 || { echo 'Staging lock busy; next scheduled check will retry'; exit 0; }
sha=$(timeout 20 git ls-remote --exit-code "$repo" refs/heads/develop | awk '$2=="refs/heads/develop"{print $1}')
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
[[ "$(cat "$state/applied" 2>/dev/null || true)" != "$sha" ]] || exit 0
[[ "$(cat "$state/failed-activation" 2>/dev/null || true)" != "$sha" ]] || { echo "Hold for previously failed activation $sha"; exit 0; }
scratch=$(mktemp -d "$state/run.XXXXXXXX")
dirty=0; safe=0
health() {
  local service phase
  for _ in $(seq 1 35); do
    safe=1
    for service in ayla-staging-bot ayla-staging-site-api; do
      phase=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$service" 2>/dev/null || true)
      [[ "$phase" != exited && "$phase" != dead && "$phase" != unhealthy ]] || return 1
      [[ "$phase" == healthy ]] || safe=0
    done
    [[ "$safe" == 0 ]] || return 0
    sleep 4
  done
  return 1
}
atomic() {
  install -m 600 "$1" "$over.next"
  mv -fT "$over.next" "$over"
}
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ "$dirty" == 1 ]]; then
    printf '%s\n' "$sha" > "$state/failed-activation"
    echo 'Activation failed; restoring original staging override'
    if ! atomic "$scratch/old.yml" || ! "$helper" staging up -d --no-deps --no-build --force-recreate bot site-api || ! health; then
      echo 'Staging rollback needs operator attention' >&2
      exit 2
    fi
  fi
  if [[ "$scratch" == "$state"/run.* ]]; then rm -rf -- "$scratch"; fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 143' TERM INT
api="https://api.github.com/repos/MSN-Afterlife/ayla/actions/workflows/deploy-staging.yml/runs?branch=develop&event=push&head_sha=$sha&per_page=10"
curl -fsS --max-time 15 --retry 1 --proto '=https' "$api" -o "$scratch/ci.json"
result=$(python3 - "$scratch/ci.json" "$sha" <<'PY'
import json,sys
raw=json.load(open(sys.argv[1]))
runs=[r for r in raw["workflow_runs"] if
      r.get("head_sha")==sys.argv[2] and r.get("head_branch")=="develop" and
      r.get("event")=="push" and r.get("path")==".github/workflows/deploy-staging.yml" and
      r.get("name")=="Staging CI (Contabo)" and
      r.get("repository",{}).get("id")==1348978388 and
      r.get("head_repository",{}).get("id")==1348978388]
print("pass" if runs and runs[0]["status"]=="completed" and runs[0]["conclusion"]=="success" else "wait")
PY
)
# Resolve the trusted, host-owned compose configuration before touching workloads.
"$helper" staging config --services | grep -Fxq bot
"$helper" staging config --services | grep -Fxq site-api
echo "Contabo staging: develop=$sha ci=$result"
[[ "$result" == pass && "${1:-}" != --dry-run ]] || exit 0
cp -p -- "$over" "$scratch/old.yml"
bot_before=$(docker inspect -f '{{.Config.Image}}' ayla-staging-bot)
site_before=$(docker inspect -f '{{.Config.Image}}' ayla-staging-site-api)
grep -Eq '^ayla-bot:staging-[a-z0-9-]+$' <<< "$bot_before"
grep -Eq '^ayla-site-api:staging-[a-z0-9-]+$' <<< "$site_before"
docker image inspect "$bot_before" "$site_before" >/dev/null
images=$("$helper" staging config --images)
grep -Fxq "$bot_before" <<< "$images"
grep -Fxq "$site_before" <<< "$images"
prod_before=$(docker inspect -f '{{.Id}} {{.Image}} {{.State.StartedAt}}' ayla-prod-bot ayla-prod-site-api)
git -C "$scratch" init -q source
git -C "$scratch/source" -c core.hooksPath=/dev/null fetch --depth=1 --no-tags "$repo" "$sha"
git -C "$scratch/source" -c core.hooksPath=/dev/null checkout -q --detach FETCH_HEAD
test "$(git -C "$scratch/source" rev-parse HEAD)" = "$sha"
bot_image="ayla-bot:staging-$sha"
site_image="ayla-site-api:staging-$sha"
docker build -t "$bot_image" "$scratch/source"
docker build -t "$site_image" "$scratch/source/site-api"
# A superseded commit never reaches the running staging instance.
latest=$(timeout 20 git ls-remote --exit-code "$repo" refs/heads/develop | awk '$2=="refs/heads/develop"{print $1}')
[[ "$latest" == "$sha" ]] || exit 0
# Preserve any local staging-only controls, changing image lines only.
python3 - "$scratch/old.yml" "$scratch/new.yml" "$bot_image" "$site_image" <<'PY'
import pathlib,re,sys
old,new,bot,api=sys.argv[1:]
src=pathlib.Path(old).read_text()
for name,image in (("bot",bot),("site-api",api)):
    pattern=rf"(?m)^(  {name}:\s*\n)((?:    [^\n]+\n)*?)(    image: [^\n]+\n)"
    updated,n=re.subn(pattern,lambda m:m[1]+m[2]+f"    image: {image}\n",src)
    if n:
        src=updated
    elif not re.search(rf"(?m)^  {name}:",src):
        src=src.rstrip()+f"\n  {name}:\n    image: {image}\n"
    else:
        raise ValueError("Cannot safely update image for "+name)
pathlib.Path(new).write_text(src)
PY
dirty=1
atomic "$scratch/new.yml"
"$helper" staging up -d --no-deps --no-build --force-recreate bot site-api
health
test "$(docker inspect -f '{{.Config.Image}}' ayla-staging-bot)" = "$bot_image"
test "$(docker inspect -f '{{.Config.Image}}' ayla-staging-site-api)" = "$site_image"
test "$(docker inspect -f '{{.Id}} {{.Image}} {{.State.StartedAt}}' ayla-prod-bot ayla-prod-site-api)" = "$prod_before"
printf '%s\n' "$sha" > "$state/applied.next"
mv -fT "$state/applied.next" "$state/applied"
dirty=0
echo "Contabo staging: activated $sha"
