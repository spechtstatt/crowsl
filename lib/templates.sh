#!/usr/bin/env bash
# Safely prepare an installed CroWSL host for image/template capture.
template_ca_directory() { printf '%s\n' /usr/local/share/ca-certificates/crowsl; }

crowsl_template_clean() (
  local dry_run=no yes=${ASSUME_YES:-no} remove_trust=no container cert_dir cert path active='' configs=no volumes=no
  local certs=()
  while (($#)); do
    case "$1" in
      --dry-run) dry_run=yes ;;
      --remove-corporate-trust) remove_trust=yes ;;
      *) fail "Unknown template clean option: $1" ;;
    esac
    shift
  done

  command -v podman >/dev/null || fail 'Podman is required to check active CroWSL containers'
  active=$(podman ps --format '{{.Names}}') || fail 'Cannot determine active containers; refusing template cleanup'
  if [[ -n "$active" ]]; then
    log 'Running containers'
    while IFS= read -r container; do printf '  %s\n' "$container"; done <<< "$active"
    printf '\n'
    [[ "$dry_run" == yes ]] || fail 'Stop all containers before template cleanup'
  fi

  for cert in "$INSTANCE_DIR"/*.conf; do
    [[ -e "$cert" || -L "$cert" ]] && { configs=yes; break; }
  done
  local volume_list
  volume_list=$(podman volume ls --format '{{.Name}}') || fail 'Cannot determine persistent volumes; refusing template cleanup'
  [[ "$volume_list" != *crowsl-* ]] || volumes=yes

  log 'Template cleanup'
  log '  Preserves instances, volumes, configuration, caches, shell history,'
  log '  machine ID, and the system journal.'
  if [[ "$configs" == yes || "$volumes" == yes ]]; then
    warn 'The template contains CroWSL instance settings or persistent volumes.'
    notice 'Review their contents and remove private data before sharing the template.'
  else
    log '  No CroWSL instance settings or persistent volumes were found.'
    log '  Credentials may still be present elsewhere.'
  fi
  log '  No CroWSL-owned temporary template artifacts to remove.'

  [[ "$remove_trust" == yes ]] || return 0
  cert_dir=$(template_ca_directory)
  [[ ! -L "$cert_dir" ]] || fail "Refusing symlinked CroWSL certificate directory: $cert_dir"
  if [[ -d "$cert_dir" ]]; then
    for cert in "$cert_dir"/*.crt; do
      [[ -e "$cert" || -L "$cert" ]] || continue
      path=${cert##*/}
      [[ "$path" =~ ^[[:xdigit:]]{64}\.crt$ && -f "$cert" && ! -L "$cert" ]] || continue
      certs+=("$cert")
    done
  fi
  if ((${#certs[@]} == 0)); then
    log "No fingerprint-named CroWSL CA certificates found in $cert_dir"
    # Reconcile even with no source files: a prior interrupted removal may have
    # left stale roots in Ubuntu's generated bundle.
    if [[ "$dry_run" != yes && "$yes" == yes ]]; then
      sudo update-ca-certificates || fail 'Trust activation failed; rerun the same explicit cleanup command'
      ca_refresh
    fi
    return 0
  fi
  printf '\nCroWSL corporate CA certificates to remove\n'
  printf '  %s\n' "${certs[@]}"
  if [[ "$dry_run" == yes ]]; then
    printf '\nDry run complete. The trust store is unchanged.\n'
    return 0
  fi
  confirm_action 'Remove the listed CroWSL corporate CA certificates?' || return
  [[ -z "$active" ]] || fail 'Cannot remove trust while CroWSL containers are active'
  sudo rm -- "${certs[@]}" || fail 'Could not remove selected corporate certificates'
  sudo update-ca-certificates || fail 'Trust activation failed; rerun the same explicit cleanup command'
  ca_refresh
  log 'Removed only fingerprint-named certificates from the CroWSL-owned certificate directory.'
)
