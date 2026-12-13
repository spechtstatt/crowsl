#!/usr/bin/env bash
# Repeatable runtime setup; no Windows provisioning or certificate discovery.
init_packages() {
  local package missing=()
  local packages=(podman uidmap slirp4netns passt fuse-overlayfs dbus-user-session ca-certificates curl git openssl python3)
  for package in "${packages[@]}"; do
    [[ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || :)" == 'install ok installed' ]] || missing+=("$package")
  done
  if ((${#missing[@]})); then
    log "Missing packages: ${missing[*]}"
    confirm_action 'Install missing Ubuntu packages?' yes || return
    sudo apt-get update
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
  fi
}

init_rootless() {
  local user mapping
  user=$(id -un)
  for mapping in subuid subgid; do
    awk -F: -v u="$user" '$1 == u && $3 >= 65536 { found=1 } END { exit !found }' "/etc/$mapping" ||
      fail "Missing usable /etc/$mapping range for $user; allocate a non-overlapping range, then rerun crow"
  done
  if [[ "$(loginctl show-user "$user" -p Linger --value 2>/dev/null || :)" != yes ]]; then
    sudo loginctl enable-linger "$user"
  fi
  systemctl --user show-environment >/dev/null || fail 'systemd user manager unavailable; restart the selected WSL distribution'
  [[ "$(podman info --format '{{.Host.Security.Rootless}}')" == true ]] || fail 'Rootless Podman unavailable'
}

crowsl_crow() (
  local name='' image='' network='' workspace='' project='' runtime_only=no build=yes start=ask
  local first_setup=no status
  [[ "$(id -u)" != 0 ]] || fail 'Run crowsl crow as the normal Linux user, not root'
  while (($#)); do
    case "$1" in
      --instance|--image|--profile|--workspace|--project)
        (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail "Missing value for $1"
        case "$1" in
          --instance) name=$2 ;; --image) image=$2 ;; --profile) network=$2 ;;
          --workspace) workspace=$2 ;; --project) project=$2 ;;
        esac; shift 2 ;;
      --runtime-only) runtime_only=yes; shift ;;
      --no-image-build) build=no; shift ;;
      --start|--no-start)
        [[ "$start" == ask ]] || fail 'Supply only one of --start / --no-start'
        if [[ "$1" == --start ]]; then start=yes; else start=no; fi
        shift ;;
      *) fail "Unknown crow option: $1" ;;
    esac
  done
  [[ "$runtime_only" != yes || "$start" != yes ]] || fail '--start requires instance setup, not --runtime-only'
  . /etc/os-release
  [[ "$ID" == ubuntu ]] || fail 'Runtime initialization currently supports Ubuntu only'
  [[ "$(ps -p 1 -o comm= | xargs)" == systemd ]] || fail 'systemd is not active; run Windows provisioning and restart WSL'
  ensure_state
  exec 8>"$STATE_DIR/.init.lock"
  flock -n 8 || fail 'Another initialization is running'
  policy initialize || return
  [[ -r "$KIT_DIR/install-manifest.txt" ]] || fail 'Incomplete application installation: missing manifest'
  init_packages
  init_rootless
  ca_refresh
  proxy_setup
  if [[ "$runtime_only" == yes ]]; then
    log 'Runtime ready; instances and images were not changed'
    return
  fi
  if [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 1 ]]; then
    printf '\nCroWSL v%s | Instance setup\n\n' "$(kit_version)" >&2
    name=$(init_choose_name "$name") || return
  fi
  if [[ -z "$name" ]]; then
    if [[ -n "$(all_instances)" ]]; then name=$(choose_instance); else name=$(ask_value 'Instance name' '' --instance); fi
  fi
  instance_file "$name" >/dev/null
  if [[ -f "$(instance_file "$name")" ]]; then
    load_instance "$name"
    if [[ "$INSTANCE_NETWORK" == unrestricted ]]; then
      fail "Legacy instance $name has unrestricted networking; explicitly set offline or a restricted preset first"
    fi
    [[ -z "$image$network$workspace$project" ]] || fail 'Existing instance preserved; use configure/workspace commands for changes'
    [[ -n "$INSTANCE_WORKSPACE" ]] || fail "No workspace selected for $name"
    ensure_podman_mount check "$INSTANCE_WORKSPACE"
    write_quadlet "$name"
    if [[ "$QUADLET_CHANGED" == yes ]]; then systemctl --user daemon-reload; fi
    log "Existing instance $name preserved"
    # Repeated setup does not prompt/start unless explicitly requested.
    [[ "$start" != ask ]] || start=no
    init_finish "$name" "$start"
    return
  fi
  if upgrade_state fresh; then
    first_setup=yes
    upgrade_state verify || return
  else
    status=$?
    [[ "$status" == 1 ]] || return "$status"
  fi
  [[ -n "$image" ]] || image=$(choose_image)
  [[ -n "$network" ]] || network=$(choose_network)
  [[ "$network" != unrestricted ]] || fail 'New instances cannot use unrestricted networking'
  init_workspace "$workspace"
  project=$(init_project "$project") || return
  if [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 1 ]]; then
    local identity_project
    identity_project=$(resolve_workspace "$project") || return
    shared_identity_onboard "$identity_project" || return
  fi
  if ! podman image exists "$(resolve_image "$image")"; then
    [[ "$build" == yes ]] || fail "Image missing: $image"
    image_build "$image"
  fi
  configure_instance create "$name" --image "$image" --profile "$network" --workspace "$project"
  if [[ "$first_setup" == yes ]]; then
    upgrade_state initialize --instance "$name" || return
  fi
  init_finish "$name" "$start"
)
