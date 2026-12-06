#!/usr/bin/env bash
# Contributor acceptance checks for a disposable, real Ubuntu WSL2 distribution.
set -Eeuo pipefail

usage() {
  cat <<'HELP'
Usage: bash acceptance.sh --allow-disposable COMMAND [arguments]
  provision USER
  runtime
  cache-image VARIANT
  first VARIANT INSTANCE WINDOWS_WORKSPACE [cold|cached]
  assert-workspace WINDOWS_WORKSPACE
  existing VARIANT INSTANCE [--keep-running]
  login INSTANCE
  live VARIANT INSTANCE
  upgrade-prepare VARIANT INSTANCE SNAPSHOT
  upgrade-files INSTANCE SNAPSHOT
  upgrade INSTANCE SNAPSHOT
HELP
}

fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS %s\n' "$*"; }
blocked() { printf 'BLOCKED %s\n' "$*" >&2; exit 2; }

if [[ ${1:-} == --help || ${1:-} == -h ]]; then usage; exit 0; fi
if [[ ${1:-} != --allow-disposable ]]; then usage >&2; exit 2; fi
shift
[[ -n ${WSL_DISTRO_NAME:-} ]] || fail 'Ubuntu WSL is required'
[[ $(id -u) != 0 ]] || fail 'Run as the normal distro user'

kit=/opt/crowsl
config_home=${XDG_CONFIG_HOME:-$HOME/.config}
state=$config_home/crowsl
workspace=/mnt/agent-workspace
marker=crowsl-acceptance.txt

cli() { crowsl --non-interactive "$@"; }
service_active() { systemctl --user is-active --quiet "crowsl-$1.service"; }
container() { podman exec "crowsl-$1" "${@:2}"; }
instance_file() { printf '%s/containers/%s.conf\n' "$state" "$1"; }
quadlet() { printf '%s/containers/systemd/crowsl-%s.container\n' "$config_home" "$1"; }

check_name() {
  [[ $1 =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || fail 'Invalid fixture instance name'
}

check_variant() {
  case "$1" in pi|pi-web|paperclip) ;; *) fail 'Select pi, pi-web or paperclip';; esac
}

check_provision() {
  [[ $(id -un) == "$1" ]] || fail 'Unexpected Linux user'
  [[ $(cat /proc/1/comm) == systemd ]] || fail 'systemd is not PID 1'
  python3 - "$1" "$kit" <<'PY'
import configparser
import hashlib
import json
from pathlib import Path
import sys

username, kit = sys.argv[1], Path(sys.argv[2])
config = configparser.ConfigParser(inline_comment_prefixes=('#', ';'))
config.read('/etc/wsl.conf')
expected = {
    'boot': {'systemd': 'true'},
    'interop': {'enabled': 'false', 'appendwindowspath': 'false'},
    'automount': {'enabled': 'false', 'mountfstab': 'true'},
}
for section, entries in expected.items():
    for key, value in entries.items():
        if config.get(section, key, fallback='').lower() != value:
            sys.exit(f'FAIL unexpected /etc/wsl.conf {section}.{key}')
if config.get('user', 'default', fallback=username) != username:
    sys.exit('FAIL unexpected /etc/wsl.conf default user')
record = json.loads((kit / '.crowsl-install.json').read_text())
if record['version'] != (kit / 'VERSION').read_text().strip():
    sys.exit('FAIL installed version differs from installation record')
manifest = set((kit / 'install-manifest.txt').read_text().splitlines())
for name, digest in record['files'].items():
    if hashlib.sha256((kit / name).read_bytes()).hexdigest() != digest:
        sys.exit(f'FAIL installed file differs from installation record: {name}')
    manifest.discard(name)
if any(line.strip() and not line.lstrip().startswith('#') for line in manifest):
    sys.exit('FAIL installation record omitted a manifest entry')
print('PASS WSL configuration and installed file ownership')
PY
  [[ $(readlink -f "$(command -v crowsl)") == "$kit/crowsl" ]] || fail 'Installed CLI link mismatch'
  [[ -s /etc/ssl/certs/ca-certificates.crt ]] || fail 'Ubuntu CA bundle missing'
  # Reuse the runtime verifier when supplied by the candidate. It probes the
  # WSL launch environment and distinguishes drvfs from other mounts.
  if [[ -f $kit/provisioning/wsl_config.py ]]; then
    python3 "$kit/provisioning/wsl_config.py" verify
  else
    [[ ! -v WSL_INTEROP ]] || fail 'Windows interop is still active'
    if findmnt -rn -o TARGET | grep -iE '^/mnt/[a-z]$' >/dev/null; then
      fail 'A broad Windows drive mount is present'
    fi
  fi
  pass 'Linux user, running systemd, normal CLI and CA bundle'
}

cache_image() {
  check_variant "$1"
  local reference
  reference=$(awk '$1 == "FROM" && $2 ~ /@sha256:[a-f0-9]+$/ {print $2}' "$kit/images/$1/Containerfile")
  [[ $reference =~ ^[^[:space:]]+@sha256:[a-f0-9]{64}$ ]] || blocked "No single pinned upstream image for $1"
  printf '%s\n' "$reference"
}

check_saved() {
  local variant=$1 name=$2 file unit pin
  file=$(instance_file "$name")
  unit=$(quadlet "$name")
  [[ -f $file && -f $unit ]] || fail 'Saved instance or generated Quadlet is missing'
  grep -Fxq "INSTANCE_VARIANT=$variant" "$file" || fail 'Saved image variant mismatch'
  grep -Fxq "INSTANCE_WORKSPACE=$workspace" "$file" || fail 'Saved workspace path mismatch'
  grep -Fxq 'INSTANCE_NETWORK=offline' "$file" || fail 'Expected an isolated offline fixture'
  pin=$(sed -n 's/^INSTANCE_IMAGE=//p' "$file")
  [[ $pin =~ ^sha256:[a-f0-9]{64}$ ]] && podman image exists "$pin" || fail 'Saved image does not pin an available image ID'
  local line
  for line in "Image=$pin" 'Network=none' 'NoNewPrivileges=true' 'DropCapability=all' \
    "Volume=$workspace:/workspace:rw" 'Volume=/var/lib/crowsl/ca:/run/crowsl-ca:ro'; do
    grep -Fxq -- "$line" "$unit" || fail "Missing Quadlet setting: $line"
  done
  if grep -Eq '^\[Install\]|^PublishPort=' "$unit"; then fail 'Unexpected boot or published-port configuration'; fi
  mountpoint -q "$workspace" || fail 'Workspace is not mounted'
  [[ $(podman info --format '{{.Host.Security.Rootless}}') == true ]] || fail 'Podman is not rootless'
  cmp -s /var/lib/crowsl/ca/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt || fail 'Managed CA bundle mismatch'
  pass 'Saved instance, image pin, explicit workspace, managed CA and Quadlet settings'
}

assert_workspace() {
  local expected_workspace output
  expected_workspace=${1//\\//}
  output=$(cli workspace list)
  grep -Fxq -- "Windows workspace root folder: ${expected_workspace%/}" <<< "$output" ||
    fail "Saved Windows workspace differs from the requested fixture. Expected: ${expected_workspace%/}. Workspace list: $output"
}

first_crow() {
  local variant=$1 name=$2 windows_workspace=$3 cache=${4:-cold}
  [[ ! -e $(instance_file "$name") ]] || fail "Fixture instance $name already exists"
  case "$cache" in
    cold) ;;
    cached)
      local reference
      reference=$(cache_image "$variant")
      podman image exists "$reference" || fail 'The exact upstream digest is absent from the rootless image store'
      ;;
    *) fail 'Select cold or cached';;
  esac
  cli --yes crow --instance "$name" --image "$variant" --profile offline --workspace "$windows_workspace" --project . --no-start
  check_saved "$variant" "$name"
  local before after
  assert_workspace "$windows_workspace"
  before=$(sha256sum "$(instance_file "$name")" "$(quadlet "$name")" "$state/crowsl.conf" /etc/fstab)
  cli --yes crow --instance "$name" --no-start
  after=$(sha256sum "$(instance_file "$name")" "$(quadlet "$name")" "$state/crowsl.conf" /etc/fstab)
  [[ $before == "$after" ]] || fail 'Repeated crow changed saved settings or generated files'
  if service_active "$name"; then fail 'Instance started without an explicit start'; fi
  pass 'First and repeated crow leave the configured instance stopped'
}

start_credential_free() {
  local name=$1 output result=0
  output=$(cli start "$name" 2>&1) || result=$?
  printf '%s\n' "$output"
  # Current releases start the container but withhold readiness for incomplete login.
  # An older source release may succeed without the agent setup gate.
  if [[ -f $kit/network/agent_setup.py ]]; then
    [[ $result == 3 && $output == *'No agent provider credentials found.'* && $output != *' is ready.'* ]] ||
      fail 'Expected an unauthenticated setup message without a readiness announcement'
    pass 'Start detects missing credentials without announcing readiness'
  else
    ((result == 0)) || fail 'The source release could not start the fixture'
    printf 'NOT RUN missing-login readiness gate unavailable in this release\n'
  fi
  service_active "$name" || fail 'The fixture service is not running after start'
}

state_mount() {
  if [[ $1 == paperclip ]]; then printf '/paperclip\n'; else printf '/home/node/.pi\n'; fi
}

check_browser() {
  local variant=$1 name=$2 port endpoint
  [[ $variant != pi ]] || return 0
  port=$(sed -n 's/^INSTANCE_UI_PORT=//p' "$(instance_file "$name")")
  [[ $port =~ ^[0-9]+$ ]] || fail 'Browser port is missing'
  endpoint="http://127.0.0.1:$port"
  # Use the installed readiness check when present to wait for the real API.
  if [[ -f $kit/network/readiness.py ]]; then
    python3 "$kit/network/readiness.py" --instance "$name" --variant "$variant" --port "$port" ||
      fail 'Browser application did not become locally reachable'
  fi
  curl -q --noproxy '*' --fail --silent --show-error --max-time 10 "$endpoint/" >/dev/null
  ss -H -ltn "sport = :$port" | awk -v port="$port" '
    $4 == "127.0.0.1:" port {found = 1; next}
    {bad = 1}
    END {exit !found || bad}
  ' || fail 'Browser listener is absent or exposed beyond loopback'
  printf 'BROWSER_URL=%s\n' "$endpoint"
}

check_existing() {
  local variant=$1 name=$2 keep=${3:-} data
  [[ -z $keep || $keep == --keep-running ]] || fail 'Expected --keep-running or no third argument'
  check_saved "$variant" "$name"
  if service_active "$name"; then fail 'Expected the restored fixture to remain stopped at WSL startup'; fi
  start_credential_free "$name"
  container "$name" sh -ec 'set -C; printf "%s\n" "$2" > "/workspace/$1"' sh "$marker" "$name"
  [[ $(cat "$workspace/$marker") == "$name" ]] || fail 'Container write is absent from the Linux workspace'
  data=$(state_mount "$variant")
  # Scope writes to the synthetic fixture, and refuse to replace anything pre-existing.
  container "$name" sh -ec 'set -C; printf "%s\n" "$2" > "$1/crowsl-acceptance-state.txt"' sh "$data" "$name"
  cli stop "$name"
  if service_active "$name"; then fail 'Fixture did not stop'; fi
  start_credential_free "$name"
  container "$name" sh -ec '
    [ "$(cat "$1/crowsl-acceptance-state.txt")" = "$2" ]
    rm -- "$1/crowsl-acceptance-state.txt"
  ' sh "$data" "$name"
  pass 'Container workspace write and persistent volume across stop/start'
  local help
  help=$(cli help)
  if [[ $help == *'doctor deep'* ]]; then
    cli doctor deep --image "$variant" --json
    pass 'Disposable application smoke check'
  else
    printf 'NOT RUN doctor deep unavailable in this release\n'
  fi
  check_browser "$variant" "$name"
  if [[ $help == *'doctor security'* ]]; then
    cli doctor security "$name"
  else
    printf 'NOT RUN doctor security unavailable in this release\n'
  fi
  if [[ -z $keep ]]; then cli stop "$name"; fi
}

check_login() {
  local name=$1 result=0
  [[ -f $kit/network/agent_setup.py ]] || blocked 'Installed release cannot inspect instance-local provider setup'
  cli start "$name" || result=$?
  case "$result" in
    0) pass 'Local provider and model configured; provider requests were not made';;
    3|4) blocked 'Login or model selection is incomplete; resume after completing both';;
    *) fail 'Could not verify local provider setup and application startup';;
  esac
}

check_live() {
  local variant=$1 name=$2
  [[ $variant == pi ]] || blocked 'Live browser checks require tester-observed streaming/cancellation or Paperclip Pi-local execution'
  check_login "$name"
  local output
  # No tools, extensions, session recording or project instructions for this request.
  if ! output=$(timeout 90s podman exec -w /tmp "crowsl-$name" pi --no-tools --no-extensions \
    --no-skills --no-prompt-templates --no-context-files --no-session -p \
    'Reply with this exact text on its own line: CROWSL_PROVIDER_OK' 2>&1); then
    fail 'The provider request did not succeed (output withheld to protect provider details)'
  fi
  grep -Fxq 'CROWSL_PROVIDER_OK' <<< "$output" || fail 'The provider response did not contain the acceptance marker'
  pass 'Live Pi Terminal provider response'
}

capture_upgrade() {
  local name=$1 stopped="$1-stopped" phase=$2
  local file item volume relative
  for file in /etc/fstab "$state/crowsl.conf" "$workspace/$marker" \
    "$state/network/instances/$name.domains" "$state/network/active/$name.json" \
    "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/crowsl/policies/$name.json"; do
    sha256sum "$file"
  done
  local suffix=pi agent_dir=agent
  if grep -Fxq INSTANCE_VARIANT=paperclip "$(instance_file "$name")"; then
    suffix=paperclip
    agent_dir=.pi/agent
  fi
  volume=$(podman volume inspect "crowsl-$name-$suffix" --format '{{.Mountpoint}}')
  for relative in crowsl-acceptance-session.txt "$agent_dir/auth.json" "$agent_dir/settings.json"; do
    podman unshare sha256sum "$volume/$relative"
  done
  if [[ $phase == files ]]; then
    systemctl --user show -p InvocationID "crowsl-$name.service"
  fi
  for item in "$name" "$stopped"; do
    file=$(instance_file "$item")
    if [[ $phase == files ]]; then
      sha256sum "$file" "$(quadlet "$item")"
    else
      # Image IDs and schema revisions may change during the explicit upgrade.
      grep -E '^INSTANCE_(WORKSPACE|NETWORK|UI_PORT|PORTS|VOLUMES)=' "$file"
    fi
    systemctl --user show --property=ActiveState --value "crowsl-$item.service"
    podman volume inspect "crowsl-$item-dev" --format '{{.Name}} {{.Mountpoint}}'
    podman unshare sha256sum "$(podman volume inspect "crowsl-$item-dev" --format '{{.Mountpoint}}')/crowsl-acceptance-upgrade.txt"
  done
}

seed_upgrade() {
  local variant=$1 name=$2 snapshot=$3 stopped="$2-stopped" directory result=0 data
  check_saved "$variant" "$name"
  [[ ! -e $(instance_file "$stopped") && ! -e $snapshot.files && ! -e $snapshot.runtime ]] ||
    fail 'Upgrade fixture state already exists; use a fresh template import'
  [[ ! -e $workspace/$marker ]] || fail 'Upgrade workspace already contains the acceptance fixture marker'
  printf 'upgrade fixture\n' > "$workspace/$marker"
  directory="$state/network/instances"
  install -d -m 700 "$directory"
  (set -C; printf 'acceptance.invalid\n' > "$directory/$name.domains")
  cli network set "$name" --profile common-agents
  local ui=()
  case "$variant" in pi-web) ui=(--ui-port 28732);; paperclip) ui=(--ui-port 23100);; esac
  cli create "$stopped" --image "$variant" --profile offline --workspace . "${ui[@]}"
  # A stopped fixture can have persistent data without starting its agent.
  podman volume create "crowsl-$stopped-dev" >/dev/null
  podman unshare sh -ec '
    set -C
    printf "stopped fixture\n" > "$1/crowsl-acceptance-upgrade.txt"
  ' sh "$(podman volume inspect "crowsl-$stopped-dev" --format '{{.Mountpoint}}')"
  cli start "$name" || result=$?
  service_active "$name" || fail 'Upgrade source instance did not start'
  if ((result != 0 && result != 3)); then fail 'Could not start the upgrade fixture'; fi
  if [[ $result == 3 || ! -f $kit/network/agent_setup.py ]]; then
    # Seed local-only synthetic auth for the readiness gate. No provider probe is run.
    container "$name" sh -ec '
      umask 077
      mkdir -p "$HOME/.pi/agent"
      set -C
      printf "%s\n" '\''{"openai":{"type":"api_key","key":"crowsl-test-fixture"}}'\'' > "$HOME/.pi/agent/auth.json"
      printf "%s\n" '\''{"defaultProvider":"openai","defaultModel":"gpt-4o-mini"}'\'' > "$HOME/.pi/agent/settings.json"
    '
    if [[ -f $kit/network/agent_setup.py ]]; then check_login "$name"; fi
  fi
  container "$name" sh -ec 'set -C; printf "running fixture\n" > /opt/crowsl-dev/crowsl-acceptance-upgrade.txt'
  data=$(state_mount "$variant")
  container "$name" sh -ec 'set -C; printf "session fixture\n" > "$1/crowsl-acceptance-session.txt"' sh "$data"
  if service_active "$stopped"; then fail 'The stopped upgrade fixture is running'; fi
  capture_upgrade "$name" files > "$snapshot.files"
  capture_upgrade "$name" runtime > "$snapshot.runtime"
  pass 'Captured running and stopped instances, policies, workspace and volume fixtures'
}

compare_upgrade() {
  local name=$1 snapshot=$2 phase=$3 current
  [[ -r $snapshot.$phase ]] || fail 'Upgrade baseline is missing'
  current=$(capture_upgrade "$name" "$phase")
  if ! diff -u "$snapshot.$phase" - <<< "$current"; then fail "Preservation check failed at $phase boundary"; fi
  pass "Upgrade preserved expected state at $phase boundary"
}

complete_upgrade() {
  local name=$1 snapshot=$2 before after
  compare_upgrade "$name" "$snapshot" files
  cli --yes upgrade
  compare_upgrade "$name" "$snapshot" runtime
  before=$(capture_upgrade "$name" files)
  cli --yes upgrade
  after=$(capture_upgrade "$name" files)
  [[ $before == "$after" ]] || fail 'Repeated upgrade changed configuration, policy, data or the running service invocation'
  pass 'Repeated upgrade preserved the reconciled state and running service'
}

command=${1:-}
[[ -n $command ]] || { usage >&2; exit 2; }
shift
case "$command" in
  provision) (($# == 1)) || fail 'Expected USER'; check_provision "$1";;
  runtime) (($# == 0)) || fail 'Unexpected runtime arguments'; cli --yes crow --runtime-only;;
  cache-image) (($# == 1)) || fail 'Expected VARIANT'; cache_image "$1";;
  assert-workspace) (($# == 1)) || fail 'Expected WINDOWS_WORKSPACE'; assert_workspace "$1";;
  first)
    (($# == 3 || $# == 4)) || fail 'Expected VARIANT INSTANCE WINDOWS_WORKSPACE [cold|cached]'
    check_variant "$1"; check_name "$2"; first_crow "$@";;
  existing)
    (($# == 2 || $# == 3)) || fail 'Expected VARIANT INSTANCE [--keep-running]'
    check_variant "$1"; check_name "$2"; check_existing "$@";;
  login) (($# == 1)) || fail 'Expected INSTANCE'; check_name "$1"; check_login "$1";;
  live) (($# == 2)) || fail 'Expected VARIANT INSTANCE'; check_variant "$1"; check_name "$2"; check_live "$@";;
  upgrade-prepare)
    (($# == 3)) || fail 'Expected VARIANT INSTANCE SNAPSHOT'
    check_variant "$1"; check_name "$2"; seed_upgrade "$@";;
  upgrade-files|upgrade)
    (($# == 2)) || fail 'Expected INSTANCE SNAPSHOT'
    check_name "$1"
    if [[ $command == upgrade-files ]]; then compare_upgrade "$@" files; else complete_upgrade "$@"; fi;;
  *) usage >&2; exit 2;;
esac
