#!/usr/bin/env bash
set -euo pipefail

environment=${1:?usage: deploy-remote.sh <prod|staging> <commit-sha> <archive>}
release_sha=${2:?usage: deploy-remote.sh <prod|staging> <commit-sha> <archive>}
archive=${3:?usage: deploy-remote.sh <prod|staging> <commit-sha> <archive>}
mode=${4-}
if [[ -n "$mode" && ( "$environment" != prod || "$mode" != --require-current-main ) ]]; then
  exit 64
fi

if [[ ! "$release_sha" =~ ^[0-9a-f]{40}$ ]]; then
  echo "release SHA must be a 40-character lowercase Git commit ID" >&2
  exit 64
fi

case "$environment" in
  prod)
    app_dir=/opt/ayla/prod
    data_dir=/opt/ayla/data/prod
    runtime_env=/opt/ayla/config/prod.env
    bot_port=8090
    site_api_port=3333
    ;;
  staging)
    app_dir=/opt/ayla/staging
    data_dir=/opt/ayla/data/staging
    runtime_env=/opt/ayla/config/staging.env
    bot_port=8091
    site_api_port=3334
    ;;
  *)
    echo "unsupported environment: $environment" >&2
    exit 64
    ;;
esac

runtime_env_dir=$(dirname -- "$runtime_env")
youtube_cookies_host_path="$runtime_env_dir/cookies.txt"

expected_archive="/tmp/ayla-$release_sha.tar.gz"
if test "$archive" != "$expected_archive"; then
  echo "unexpected archive path" >&2
  exit 64
fi

release_dir="$app_dir/releases/$release_sha"
current_link="$app_dir/current"
previous_release=
previous_sha=
rollback_overlay=

require_file() {
  test -f "$1" || { echo "required file missing: $1" >&2; exit 1; }
}

require_directory() {
  test -d "$1" || { echo "required directory missing: $1" >&2; exit 1; }
}

require_nonempty_env_assignment() {
  local name=$1
  local file=$2
  awk -v requested_name="$name" '
    /^[[:space:]]*(export[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=/ {
      assignment=$0
      key=assignment
      sub(/^[[:space:]]*(export[[:space:]]+)?/, "", key)
      sub(/[[:space:]]*=.*/, "", key)
      if (key != requested_name) next
      found=1
      value=assignment
      sub(/^[^=]*=[[:space:]]*/, "", value)
      sub(/[[:space:]]+$/, "", value)
      configured=(value != "" && value != "\"\"" && value != "\047\047")
    }
    END { exit !(found && configured) }
  ' "$file" || {
    echo "$name must be configured and non-empty in $file for production" >&2
    exit 1
  }
}

require_secure_production_env() {
  local file=$1
  local metadata
  metadata=$(stat -c '%U:%G:%a' "$file")
  test "$metadata" = root:ayla:640 || {
    echo "$file must be owned by root:ayla with mode 0640 for production" >&2
    exit 1
  }
}

capture_production_rollback_overlay() {
  local bot_files api_files base_files candidate
  bot_files=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' ayla-prod-bot)
  api_files=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' ayla-prod-site-api)
  if [[ -z "$bot_files" || "$bot_files" != "$api_files" ]]; then
    echo "production containers disagree on their Compose configuration; deployment stopped" >&2
    return 1
  fi
  base_files=${bot_files%%,*}
  if [[ "$base_files" != "$current_link/deploy/compose.yml" && "$base_files" != "$previous_release/deploy/compose.yml" ]]; then
    echo "production is not running from the previous release; deployment stopped" >&2
    return 1
  fi
  if [[ "$bot_files" == "$base_files" ]]; then
    return 0
  fi
  candidate="$app_dir/chat-disabled-${previous_sha:0:7}/compose.override.yml"
  if [[ "$bot_files" != "$base_files,$candidate" || ! -f "$candidate" || "$(realpath -e -- "$candidate")" != "$candidate" || "$(stat -c '%U:%a' -- "$candidate")" != root:644 ]]; then
    echo "unrecognized production Compose override; deployment stopped" >&2
    return 1
  fi
  rollback_overlay=$candidate
}

compose() {
  local directory=$1
  local sha=$2
  shift 2
  local -a files=(-f "$directory/deploy/compose.yml")
  if [[ "$directory" == "$previous_release" && -n "$rollback_overlay" ]]; then
    files+=(-f "$rollback_overlay")
  fi
  AYLA_ENV="$environment" \
  RELEASE_SHA="$sha" \
  DATA_DIR="$data_dir" \
  RUNTIME_ENV_FILE="$runtime_env" \
  YOUTUBE_COOKIES_HOST_PATH="$youtube_cookies_host_path" \
  BOT_HOST_PORT="$bot_port" \
  SITE_API_HOST_PORT="$site_api_port" \
  docker compose --project-name "ayla-$environment" "${files[@]}" "$@"
}

wait_for_health() {
  local container state status probe attempt attempts
  for container in "ayla-$environment-bot" "ayla-$environment-site-api" "ayla-$environment-lavalink"; do
    attempts=24
    # Poll at t=0, 5, ..., 300s for Lavalink; the bot and API keep their prior budget.
    if [[ "$container" == "ayla-$environment-lavalink" ]]; then attempts=61; fi
    for (( attempt=1; attempt<=attempts; attempt++ )); do
      probe=$(docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null || true)
      read -r state status <<< "$probe"
      if [[ "$state" == exited || "$state" == dead || "$status" == unhealthy ]]; then
        echo "$container failed readiness (${state:-unknown}/${status:-unknown})" >&2
        return 1
      fi
      if [[ "$state" == running && "$status" == healthy ]]; then break; fi
      if (( attempt < attempts )); then sleep 5; fi
    done
    if [[ "$state" != running || "$status" != healthy ]]; then
      echo "$container timed out waiting for readiness (${state:-unknown}/${status:-unknown})" >&2
      return 1
    fi
  done
}

restore_previous_release() {
  if test -n "$previous_release"; then
    if ! compose "$previous_release" "$previous_sha" up --detach --no-build --remove-orphans; then
      echo "failed to restore the previous release" >&2
      return 1
    fi
    if ! wait_for_health; then
      echo "previous release did not become healthy after rollback" >&2
      return 1
    fi
    return 0
  fi

  # First deploy: remove only this environment's attempted Compose project.
  compose "$release_dir" "$release_sha" down --remove-orphans || true
  return 0
}

handle_failed_activation() {
  local reason=$1
  echo "$reason; restoring the previous state" >&2
  restore_previous_release
}

prune_releases() {
  local current_release candidate
  local -a removable=()
  declare -A protected=()

  protected["$release_dir"]=1
  if test -n "$previous_release"; then
    protected["$previous_release"]=1
  fi
  if test -L "$current_link"; then
    current_release=$(readlink -f "$current_link")
    protected["$current_release"]=1
  fi

  for candidate in "$app_dir"/releases/*; do
    test -d "$candidate" || continue
    [[ "$candidate" == "$app_dir/releases/"* ]] || continue
    test -n "${protected[$candidate]+present}" && continue
    removable+=("$candidate")
  done

  ((${#removable[@]} > 3)) || return 0
  printf '%s\n' "${removable[@]}" | while IFS= read -r candidate; do
    printf '%s %s\n' "$(stat -c '%Y' "$candidate")" "$candidate"
  done | sort -nr | tail -n +4 | cut -d' ' -f2- | while IFS= read -r candidate; do
    [[ "$candidate" == "$app_dir/releases/"* ]] || continue
    rm -rf -- "$candidate"
  done
}

require_file "$archive"
require_directory "$data_dir"
require_file "$runtime_env"
require_file "$youtube_cookies_host_path"
require_directory /opt/ayla/scripts
docker info >/dev/null

if test "$environment" = prod; then
  require_secure_production_env "$runtime_env"
  require_nonempty_env_assignment SITE_API_KEY "$runtime_env"
fi

if tar -tzf "$archive" | grep -Eq '(^/|(^|/)\.\.(/|$)|(^|/)\.env(\.|$))'; then
  echo "release archive contains an unsafe path or environment file" >&2
  exit 1
fi

if test -e "$current_link" || test -L "$current_link"; then
  if ! test -L "$current_link"; then
    echo "current must be a symbolic link" >&2
    exit 1
  fi
  previous_release=$(readlink -f "$current_link")
  case "$previous_release" in
    "$app_dir"/releases/*) ;;
    *)
      echo "current points outside the release directory" >&2
      exit 1
      ;;
  esac
  previous_sha=$(basename -- "$previous_release")
  if [[ ! "$previous_sha" =~ ^[0-9a-f]{40}$ ]] || ! test -d "$previous_release"; then
    echo "current does not point to a valid release" >&2
    exit 1
  fi
  if [[ "$previous_sha" == "$release_sha" ]]; then
    echo "requested release is already active; redeployment stopped" >&2
    exit 64
  fi
  if [[ "$environment" == prod ]]; then
    capture_production_rollback_overlay
  fi
fi

mkdir -p "$app_dir/releases"
rm -rf -- "$release_dir"
mkdir -p "$release_dir"
tar -xzf "$archive" --no-same-owner --no-same-permissions -C "$release_dir"
require_file "$release_dir/deploy/compose.yml"
require_file "$release_dir/site-api/Dockerfile"
# The release engine uses umask 077. The checked-in Lavalink template
# contains only environment references, and the container runs as non-root.
lavalink_config="$release_dir/deploy/lavalink/application.yml"
require_file "$lavalink_config"
if [[ -L "$lavalink_config" || "$(realpath -e -- "$lavalink_config")" != "$lavalink_config" ]]; then
  echo "unexpected Lavalink configuration path; deployment stopped" >&2
  exit 1
fi
chmod 0644 -- "$lavalink_config"

# Build before replacing any existing containers.
if ! compose "$release_dir" "$release_sha" build; then
  echo "new release build failed; active release was not changed" >&2
  exit 1
fi

if [[ "$mode" == --require-current-main ]]; then
  # An auto release that was superseded during a lengthy build must not cut over.
  marker=/etc/ayla-release/auto-enabled
  if [[ ! -f "$marker" || -L "$marker" ]] ||
     [[ $(stat -c '%u:%a' "$marker") != 0:600 || $(<"$marker") != enabled ]]; then
    echo "automatic releases disabled before activation" >&2
    exit 77
  fi
  ref=$(timeout 12 env GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 \
    git -c http.followRedirects=false ls-remote --exit-code \
    https://github.com/MSN-Afterlife/ayla.git refs/heads/main) || exit 74
  [[ "$ref" =~ ^[a-f0-9]{40}$'\t'refs/heads/main$ ]] || exit 74
  if [[ "$ref" != "$release_sha"$'\t'refs/heads/main ]]; then
    echo "automatic release superseded before activation" >&2
    exit 78
  fi
fi

if ! compose "$release_dir" "$release_sha" up --detach --no-build --remove-orphans; then
  handle_failed_activation "container activation failed" || true
  exit 1
fi

if ! wait_for_health; then
  handle_failed_activation "new release failed health checks" || true
  exit 1
fi

ln -sfn "$release_dir" "$current_link"
prune_releases
