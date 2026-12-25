#!/usr/bin/env bash
# Functions only: sourcing this module must not mutate runtime state.

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

log() { printf '%s\n' "$*"; }

notice() { printf '%s\n' "$*" >&2; }

warn() { notice "Warning: $*"; }

# Podman volume rm has no --ignore flag. Distinguish an already-removed owned
# volume from a real cleanup failure while preserving fail-closed behavior.
podman_remove_volume() {
  local name=$1 volumes
  podman volume rm -- "$name" >/dev/null 2>&1 && return 0
  volumes=$(podman volume ls --format '{{.Name}}') || {
    warn "Could not inspect Podman volumes while removing $name."
    return 1
  }
  if grep -Fxq -- "$name" <<< "$volumes"; then
    warn "Could not remove Podman volume $name."
    return 1
  fi
  return 0
}

usage() {
  printf 'CroWSL %s\n\n' "$(kit_version)"
  cat <<'HELP'
Usage: crowsl [global options] <command> [options]

Onboarding:
  crow                       Guided first-time sandbox setup (safe to rerun)
    [--instance NAME] [--image VARIANT] [--profile PROFILE]
    [--workspace WINDOWS_PATH] [--project PATH]
    [--runtime-only] [--no-image-build] [--start|--no-start]

  upgrade                    Upgrade images and all instances

Workspace:
  workspace list             Show the configured Windows workspace root folder
  workspace set [--path WINDOWS_PATH] [--keep-aliases]
                             Configure and mount the Windows workspace root folder
    --keep-aliases           Preserve aliases only when moving the same projects

Instances:
  list                       List configured instances
  create [NAME]              Create an instance
    [--image VARIANT] [--profile PROFILE] [--workspace PATH] [--ui-port PORT]
    [--preview-port PORT] [--start|--no-start]
                             Set a Windows-host preview port (default: automatic)
  configure [NAME]           Change instance settings
  start [NAME|--all]         Start one or all instances
  stop [NAME|--all]          Stop one or all instances
  restart [NAME|--all]       Replace container and start (keeps saved data)
  delete [NAME]              Delete an instance and its saved data
  status [NAME]              Show instance status
  shell [NAME] [-t|--terminal]
                             Open the Pi shell (Bash shell with --terminal)

Images:
  image list                 Show available image variants and build status
  image build [--image VARIANT]
                             Build a selected image (Paperclip is experimental)
  image prune [--dry-run]    Remove only obsolete, owned, unreferenced images

Network configuration:
  network show [NAME]        Show profile, domains, rule files and pending changes
  network set [NAME] [--profile PROFILE]
                             Select and apply an instance's network profile
  network reload [NAME]       Apply updated network profiles and instance rules

Advanced network profiles:
  network profiles show [--profile PROFILE]
                             Inspect network profiles and their rule files

External access (opt-in):
  access setup               Build and verify the isolated Git worker image
  access configure NAME [--target NAME --url HTTPS_URL --branch BRANCH]
      [--fetch|--no-fetch] [--push|--no-push]
                             Save exact Git grants; does not activate them
  access grant NAME --target TARGET --url HTTPS_URL --branch BRANCH [--fetch] [--push]
                             Add branch grants without replacing saved grants
  access apply NAME          Apply saved grants for the instance's current network profile
  access disable NAME        Immediately revoke grants; restart to remove the endpoint mount
  access show [NAME]         Show configured and active grants
  access credential list|set|remove
                             Manage target credentials on the WSL side

Diagnostics:
  doctor [NAME]              Check setup and selected instance health
  doctor deep [--image VARIANT] [--json]
                             Run disposable offline application smoke checks
  doctor security [NAME]     Run deeper isolation checks (temporary test resources)
  doctor network [NAME] [--blocked|--allowed]
      [--limit N] [--follow] [--json]
                             Inspect request logs; does not test connectivity
  doctor repair podman-namespace
                             Explicitly repair the mount namespace

Advanced:
  install --source DIR       Install/upgrade application files from a local directory
  template clean [--dry-run] [--remove-corporate-trust]
                             Review/clean a template; preserve instance data

Other:
  version                    Print installed CroWSL version
  -h, --help                 Show help

Global options (accepted before or after the command):
  --yes                      Answer Yes to command confirmations
  --non-interactive          Never prompt; supply required values explicitly

If you omit an existing NAME: select the only instance, or choose among several
interactively. Required choices prompt in a terminal if not passed as parameters;
scripts must supply the missing values.

HELP
}

ensure_state() {
  install -d -m 700 "$STATE_DIR" "$INSTANCE_DIR" "$QUADLET_DIR"
}

save_global() {
  ensure_state
  local temporary
  temporary=$(mktemp "$STATE_DIR/.global.XXXXXX")
  {
    printf 'WINDOWS_WORKSPACE=%q\n' "${WINDOWS_WORKSPACE:-}"
    printf 'WORKSPACE_ALIAS_NAMESPACE=%q\n' "${WORKSPACE_ALIAS_NAMESPACE:-}"
  } > "$temporary"
  merge_settings "$temporary" "$STATE_DIR/crowsl.conf"
}

ask_value() {
  local label=$1 default=${2:-} option=${3:-} answer
  require_tty "$label" "$option"
  local prompt="$label: "
  [[ -z "$default" ]] || prompt="$label [$default]: "
  bind 'set enable-bracketed-paste off' 2>/dev/null || true
  IFS= read -r -e -p "$prompt" answer </dev/tty || return 130
  printf '\n' >&2
  answer=${answer:-$default}
  [[ -n "$answer" ]] || fail "$label cannot be empty"
  printf '%s\n' "$answer"
}

ask_image() {
  choose_image
}

# Create or update instance. For updates with no options, prompt for both main fields.

can_prompt() {
  [[ -t 0 && -t 2 && -r /dev/tty && "${NON_INTERACTIVE:-no}" != yes ]]
}

require_tty() {
  local label=$1 option=${2:-}
  if ! can_prompt; then
    if [[ -n "$option" ]]; then
      fail "Missing $label. Supply it explicitly with $option."
    fi
    fail "Cannot prompt for $label. Supply it explicitly."
  fi
}

select_existing() {
  local kind=$1; shift
  local options=("$@") i
  ((${#options[@]})) || fail "No $kind available."
  if ((${#options[@]} == 1)); then
    printf 'Selected %s: %s\n' "$kind" "${options[0]}" >&2
    printf '%s\n' "${options[0]}"
    return
  fi
  require_tty "$kind"
  printf '\nSelect %s\n' "$kind" >&2
  for i in "${!options[@]}"; do printf '  %d) %s\n' "$((i+1))" "${options[i]}" >&2; done
  select_choice "$kind" "${options[@]}"
}

# Shared input handling keeps decorated menu labels separate from canonical values.
select_choice() {
  local kind=$1; shift
  local options=("$@") choice i
  printf '  0) Exit\n\n' >&2
  while :; do
    bind 'set enable-bracketed-paste off' 2>/dev/null || true
    IFS= read -r -e -p "Choose $kind [1]: " choice </dev/tty || return 130
    printf '\n' >&2
    case "$choice" in 0|q|Q) return 130 ;; '') choice=1 ;; esac
    if [[ "$choice" =~ ^[0-9]{1,9}$ ]] && ((10#$choice >= 1 && 10#$choice <= ${#options[@]})); then
      printf '%s\n' "${options[10#$choice-1]}"
      return
    fi
    for i in "${options[@]}"; do
      if [[ "$i" == "$choice" ]]; then printf '%s\n' "$i"; return; fi
    done
    notice "Choose a number from 1 to ${#options[@]}, or enter 0 to exit."
  done
}

choose_instance() {
  local names=() name action=${1:-}
  while IFS= read -r name; do [[ -n "$name" ]] && names+=("$name"); done < <(all_instances)
  ((${#names[@]})) || fail "No instances configured. Run 'crowsl crow' for first-time setup."
  select_existing 'instance' "${names[@]}"
}

choose_network() {
  local names=(offline) f
  while IFS= read -r f; do [[ -z "$f" || "$f" == offline ]] || names+=("$f"); done < <(policy_names)
  require_tty 'network profile' --profile
  printf '\nSelect network profile\n' >&2
  profile_info menu >&2 || return
  select_choice 'network profile' "${names[@]}"
}

choose_image() {
  require_tty 'agent image' --image
  printf '\nSelect agent image\n' >&2
  printf '  %s\n' '1) Pi Terminal (pi, terminal only)' '2) Pi WebUI (pi-web)' \
    '3) Paperclip (paperclip, experimental)' >&2
  select_choice 'agent image' pi pi-web paperclip
}
# Run commands without prompting when complete arguments are supplied.
# Noninteractive mode must never silently choose defaults for required inputs.

kit_version() { cat "$KIT_DIR/VERSION" 2>/dev/null || printf 'unknown\n'; }

version_lt() {
  [[ "$(printf '%s\n' "$1" "$2" | sort -V | head -n 1)" == "$1" && "$1" != "$2" ]]
}

confirm_action() {
  [[ "${ASSUME_YES:-no}" != yes ]] || return 0
  can_prompt || fail 'Confirmation requires a terminal. Supply --yes to confirm in a script.'
  read_confirmation "$@"
}

# Optional starts and shell handoffs always need their own interactive answer.
read_confirmation() {
  local prompt=$1 default=${2:-no} answer hint='y/N' spacing=${3:-yes}
  [[ "$default" != yes ]] || hint='Y/n'
  [[ "$spacing" == no ]] || printf '\n' >&2
  while :; do
    IFS= read -r -p "$prompt [$hint]: " answer </dev/tty || return 130
    printf '\n' >&2
    answer=${answer:-$default}
    case "${answer,,}" in
      y|yes) return 0 ;;
      n|no) return 1 ;;
      *) notice 'Enter y or n, or press Enter for the default.' ;;
    esac
  done
}

# Generated files only: 0 changed, 1 unchanged, 2 failed. Do not hide write failures.
replace_generated() {
  local temporary=$1 destination=$2 mode=${3:-600}
  if [[ -f "$destination" ]] && cmp -s "$temporary" "$destination"; then
    rm -f -- "$temporary"
    return 1
  fi
  chmod "$mode" "$temporary" || return 2
  mv -f -- "$temporary" "$destination" || return 2
}

# Replace only canonical assignments; keep unrelated local settings and comments.
merge_settings() {
  local temporary=$1 destination=$2
  python3 - "$temporary" "$destination" <<'PYSETTINGS' || return
from pathlib import Path
import re
import sys
new, target = map(Path, sys.argv[1:])
assignments = new.read_text().splitlines(keepends=True)
keys = {line.split('=', 1)[0] for line in assignments}
previous = target.read_text().splitlines(keepends=True) if target.exists() else []
kept = [line for line in previous if not (re.match(r'^[A-Z_]+=', line) and line.split('=', 1)[0] in keys)]
text = ''.join(kept)
if text and not text.endswith('\n'):
    text += '\n'
new.write_text(text + ''.join(assignments))
PYSETTINGS
  local status
  if replace_generated "$temporary" "$destination"; then return 0; else status=$?; fi
  [[ "$status" == 1 ]] || return "$status"
}

require_rootless() {
  [[ "$(id -u)" != 0 ]] || fail 'Run container operations as the normal Linux user, not root'
  [[ "$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null)" == true ]] ||
    fail 'Rootless Podman unavailable; run crowsl crow as the normal Linux user'
}
