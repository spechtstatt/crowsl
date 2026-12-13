#!/usr/bin/env bash
# Whole-environment reconciliation. No state changes when sourced.
upgrade_state() {
  python3 -B "$KIT_DIR/lib/upgrade_state.py" "$@" --root "$KIT_DIR" --state "$STATE_DIR"
}

upgrade_image_id() {
  local value
  value=$(podman image inspect --format '{{.Id}}' "$1") || return
  value=${value#sha256:}
  [[ "$value" =~ ^[0-9a-f]{64}$ ]] || fail 'Podman returned an invalid image ID'
  printf 'sha256:%s\n' "$value"
}

crowsl_upgrade() (
  (($# == 0)) || fail 'Usage: crowsl upgrade (all instances)'
  ensure_state || return
  exec 8>"$STATE_DIR/.upgrade.lock"
  flock -n 8 || fail 'Another crowsl upgrade is running'
  upgrade_state verify || return
  local migration_plan
  migration_plan=$(upgrade_state migration-plan) || return
  if [[ -n "$migration_plan" ]]; then
    log 'Persisted-state migrations:'
    printf '%s\n' "$migration_plan"
  fi
  local name variant tag image status target present expected actual changes=no
  [[ -z "$migration_plan" ]] || changes=yes
  local names=() image_receipts=()
  local -A variants=() rebuild=() pinned_web=()
  while IFS= read -r name; do
    load_instance "$name" || return
    variant=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
    case "$variant" in
      pi|pi-web|paperclip) ;;
      *) fail "Instance $name uses a custom/unknown image; automatic upgrade is unsupported. No instances changed." ;;
    esac
    [[ "$INSTANCE_NETWORK" != unrestricted ]] || fail "Instance $name needs an explicit restricted/offline network selection before upgrade. No instances changed."
    [[ -z "$INSTANCE_PORTS" ]] || fail "Instance $name has legacy published ports; explicitly remove these settings before upgrade."
    if [[ "$variant" == pi-web ]] && ! pi_web_uses_agegr "$INSTANCE_IMAGE"; then
      log "Instance $name keeps its existing Pi WebUI image. Create a new Pi WebUI instance to use agegr."
      pinned_web[$name]=1
    fi
    names+=("$name"); variants[$variant]=1
  done < <(all_instances)
  # Discover managed older tags too, not just images required by instances.
  for variant in pi pi-web paperclip; do
    present=$(podman images --filter label=io.crowsl.managed=true \
      --filter "label=io.crowsl.variant=$variant" --format '{{.ID}}') || return
    tag=$(resolve_image "$variant")
    if [[ -n "$present" ]]; then variants[$variant]=1;
    elif podman image exists "$tag"; then variants[$variant]=1;
    else
      status=$?; [[ "$status" == 1 ]] || return "$status"
    fi
  done
  log 'Checking installed images and all instances against the installed release.'
  log 'Saved data, workspace files and network permissions are preserved.'
  for variant in pi pi-web paperclip; do
    [[ -n "${variants[$variant]:-}" ]] || continue
    expected=$(image_recipe "$variant" 2>/dev/null) || expected='unavailable'
    actual=$(podman image inspect --format '{{ index .Labels "io.crowsl.recipe" }}' \
      "$(resolve_image "$variant")" 2>/dev/null) || actual=''
    if [[ "$actual" != "$expected" ]]; then
      rebuild[$variant]=1; changes=yes
      printf '  %s image: update required (cache import or build)\n' "$variant"
    fi
  done
  for name in "${names[@]}"; do
    load_instance "$name" || return
    variant=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
    if [[ -z "${pinned_web[$name]:-}" ]]; then
      image=$(upgrade_image_id "$(resolve_image "$variant")" 2>/dev/null) || image='missing'
    else
      image=$INSTANCE_IMAGE
    fi
    if [[ "$INSTANCE_IMAGE" != "$image" || ( -z "${pinned_web[$name]:-}" && -n "${rebuild[$variant]:-}" ) ]]; then changes=yes;
    elif upgrade_state pending --instance "$name"; then changes=yes;
    else status=$?; [[ "$status" == 1 ]] || return "$status"; continue; fi
    printf '  %s instance: reconciliation required\n' "$name"
  done
  if [[ "$changes" == yes ]]; then
    notice 'The upgrade interrupts affected running instances and restarts them.'
    confirm_action 'Apply the environment upgrade?' || return
  fi
  upgrade_state migrate --scope environment || return
  target=$(upgrade_state target) || return
  # Recheck identities after each dependency build: no unnecessary base rebuilds.
  for variant in pi pi-web paperclip; do
    [[ -n "${variants[$variant]:-}" ]] || continue
    image_ensure "$variant" || return
    image=$(upgrade_image_id "$(resolve_image "$variant")") || return
    expected=$(image_recipe "$variant") || return
    actual=$(podman image inspect --format '{{ index .Labels "io.crowsl.recipe" }}' \
      "$(resolve_image "$variant")") || return
    [[ "$actual" == "$expected" ]] || fail "Image recipe verification failed: $variant"
    image_receipts+=(--image "$variant" "$image" "$expected")
    log "$variant image is up to date."
  done
  install -d -m 700 "$STATE_DIR/upgrades/running" || return
  for name in "${names[@]}"; do
    load_instance "$name" || return
    variant=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
    if [[ -n "${pinned_web[$name]:-}" ]]; then
      image=$INSTANCE_IMAGE
    else
      image=$(upgrade_image_id "$(resolve_image "$variant")") || return
    fi
    if upgrade_state pending --instance "$name"; then :; else
      status=$?; [[ "$status" == 1 ]] || return "$status"
      if [[ "$INSTANCE_IMAGE" == "$image" ]]; then
        log "Instance $name is up to date."
        continue
      fi
    fi
    # Persist restart intent before stopping; interruption/retry must not lose it.
    if systemctl --user is-active --quiet "$(service_name "$name")"; then
      touch "$STATE_DIR/upgrades/running/$name" || return
    fi
    if ! systemctl --user stop "$(service_name "$name")"; then
      [[ "$(systemctl --user show --property=LoadState --value "$(service_name "$name")")" == not-found ]] || return 1
    fi
    upgrade_state migrate --scope instance --instance "$name" || return
    podman rm --ignore -f "crowsl-$name" >/dev/null || return
    install -d -m 700 "$STATE_DIR/upgrades/backups/$target" || return
    if [[ ! -f "$STATE_DIR/upgrades/backups/$target/$name.conf" ]]; then
      cp -p -- "$(instance_file "$name")" "$STATE_DIR/upgrades/backups/$target/$name.conf" || return
    fi
    INSTANCE_IMAGE=$image
    INSTANCE_VARIANT=$variant
    save_instance || return
    # Do not call configure_instance: it authorizes policy expansion on image changes.
    write_quadlet "$name" || return
    systemctl --user daemon-reload || return
    if [[ -f "$STATE_DIR/upgrades/running/$name" ]]; then
      service_action start "$name" || return
      rm -f -- "$STATE_DIR/upgrades/running/$name" || return
    fi
    upgrade_state record --instance "$name" || return
    log "Upgraded instance $name (saved data preserved)"
  done
  if ((${#names[@]} == 0)); then log 'No instances to upgrade.'; fi
  [[ "$(upgrade_state target)" == "$target" ]] || fail 'Installed files changed during upgrade; rerun crowsl upgrade'
  upgrade_state complete "${image_receipts[@]}" || return
  printf 'Successfully upgraded to CroWSL %s.\n\n' "$(kit_version)"
  if (("${#names[@]}" > 0)); then
    log 'Instances'
    list_instances
  fi
)
