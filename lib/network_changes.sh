#!/usr/bin/env bash
# Explicit network changes: prepare, activate, and reconcile actual container mounts.
access_invalidate_active() {
  (($# == 1)) || fail 'Usage: access_invalidate_active NAME'
  local name=$1 status
  python3 "$KIT_DIR/network/access_state.py" --root "$STATE_DIR/access" \
    invalidate-active "$name" || { status=$?; fail "Could not revoke active access for $name; instance settings were not changed."; return "$status"; }
}

access_invalidate_profile_change() {
  (($# == 3)) || fail 'Usage: access_invalidate_profile_change NAME OLD_PROFILE NEW_PROFILE'
  local name=$1 old_profile=$2 new_profile=$3
  [[ "$old_profile" == "$new_profile" ]] || access_invalidate_active "$name"
}

network_container_state() {
  local name=$1 preset=$2 status
  if podman container exists "crowsl-$name"; then
    podman inspect "crowsl-$name" | python3 "$KIT_DIR/network/container_state.py" \
      --preset "$preset" --socket-directory "$(dirname "$(proxy_socket "$name")")" || return
  else
    status=$?
    [[ "$status" == 1 ]] || fail 'Cannot determine whether the instance container exists'
    printf 'missing\n'
  fi
}

network_apply() {
  local name=$1 container_state=$2 summary
  summary=$(policy changes --instance "$name" --summary) || return
  proxy_require "$name" || return
  log "$summary"
  case "$container_state" in
    compatible|missing) ;;
    stopped)
      podman rm "crowsl-$name" >/dev/null || return
      log 'Stopped container removed; the next manual start uses the updated settings (volumes preserved).'
      ;;
    running)
      warn 'The running container needs different network and proxy settings.'
      notice 'Restarting replaces the container and interrupts the agent. Saved data is kept.'
      if [[ "${ASSUME_YES:-no}" == yes ]] || {
        [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 1 ]] &&
          confirm_action "Restart running instance $name now?"
      }; then
        service_action restart "$name" || return
      else
        notice 'Policy applied. The container still needs to be replaced.'
        printf '\nApply the container changes when ready:\n  crowsl restart %s\n' "$name" >&2
        return 1
      fi
      ;;
    *) fail "Unknown container network state: $container_state" ;;
  esac
  log "Network settings active for $name"
}

network_set() {
  local name=$1 preset=$2 container_state
  load_instance "$name"
  container_state=$(network_container_state "$name" "$preset") || return
  configure_instance configure "$name" --profile "$preset" || return
  network_apply "$name" "$container_state"
}

network_reload() {
  (($# <= 1)) || fail 'Usage: crowsl network reload [NAME]'
  local name=${1:-} container_state
  [[ -n "$name" ]] || name=$(choose_instance)
  load_instance "$name"
  [[ "$INSTANCE_POLICY_VERSION" == 2 ]] || fail "Legacy instance: select a profile explicitly with crowsl network set $name --profile PROFILE"
  container_state=$(network_container_state "$name" "$INSTANCE_NETWORK") || return
  prepare_instance_policy "$name" yes >/dev/null || return
  network_apply "$name" "$container_state"
}
