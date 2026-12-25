#!/usr/bin/env bash
# Read-only health and deeper security checks; no automatic repairs or starts.

# Read-only, bounded health snapshot; review/redact output before sharing.

doctor_health() {
  local name=${1:-} job_count fs root_fs proxy_state svc errors=0 rootless pid workspace actual variant applied running_image
  printf 'CroWSL %s diagnostics\n\n' "$(kit_version)"
  printf 'Installation and WSL\n'
  if [[ -r "$KIT_DIR/install-manifest.txt" && -r "$KIT_DIR/VERSION" && -r "$KIT_DIR/crowsl" ]]; then
    log 'PASS application entry point and installation manifest are readable'
  else
    log 'FAIL incomplete application installation; rerun the Windows installer'; errors=1
  fi
  if timeout 3s python3 "$KIT_DIR/provisioning/wsl_config.py" verify; then
    log 'PASS WSL configuration and runtime signals'
  else
    log 'FAIL WSL configuration or runtime signals'; errors=1
  fi
  printf 'WSL distribution: %s\nKernel: %s\n' "${WSL_DISTRO_NAME:-unknown}" "$(uname -r)"
  pid=$(ps -p 1 -o comm= 2>/dev/null | xargs)
  printf 'systemd PID 1: %s\n' "$pid"
  [[ "$pid" == systemd ]] || { log 'FAIL systemd is not PID 1'; errors=1; }
  if timeout 3s systemctl --user show-environment >/dev/null 2>&1; then
    log 'PASS systemd user manager is available'
  else
    log 'FAIL systemd user manager is unavailable'; errors=1
  fi
  job_count=$(timeout 3s systemctl --user list-jobs --no-legend --no-pager 2>/dev/null | wc -l) || job_count='timeout'
  printf 'User jobs: %s\n' "$job_count"
  printf '\nWindows workspace root folder: %s\n' "${WINDOWS_WORKSPACE:-not configured}"
  if [[ -z "${WINDOWS_WORKSPACE:-}" ]]; then
    log 'SKIP WSL and Podman workspace mounts (Windows workspace root folder is not configured)'
  elif mountpoint -q "$WORKSPACE_ROOT"; then
    fs=$(findmnt -n -o FSTYPE --mountpoint "$WORKSPACE_ROOT" 2>/dev/null || echo unknown)
    printf 'PASS Windows workspace root folder is mounted (filesystem: %s)\n' "$fs"
    if timeout 5s podman unshare stat "$WORKSPACE_ROOT" >/dev/null 2>&1; then
      root_fs=$(timeout 5s podman unshare findmnt -n -o FSTYPE --mountpoint "$WORKSPACE_ROOT" 2>/dev/null || echo missing)
      if [[ "$root_fs" == unknown || "$root_fs" == missing || "$fs" == unknown ]]; then
        log 'UNKNOWN workspace filesystem in the Podman mount namespace'; errors=1
      elif [[ "$root_fs" == "$fs" ]]; then
        log 'PASS Podman sees the workspace filesystem'
      else
        log "FAIL Podman sees a different workspace filesystem ($root_fs)"; errors=1
      fi
    else
      log 'FAIL Podman could not access the workspace mount'; errors=1
    fi
  else
    log 'FAIL Windows workspace root folder is not mounted'; errors=1
  fi
  if ! command -v podman >/dev/null; then
    log 'FAIL Podman is missing. Run crowsl crow to set up CroWSL.'; errors=1
  elif rootless=$(timeout 5s podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null) && [[ "$rootless" == true ]]; then
    log 'PASS Podman reports rootless mode'
  else
    log 'FAIL rootless Podman is unavailable'; errors=1
  fi
  proxy_state=$(timeout 3s systemctl --user is-active crowsl-proxy.service 2>/dev/null || :)
  printf 'Proxy: %s\n' "${proxy_state:-absent}"
  if [[ -n "$name" ]]; then
    load_instance "$name" || return
    svc=$(timeout 3s systemctl --user is-active "$(service_name "$name")" 2>/dev/null || :)
    printf '\nInstance %s\n  Service: %s\n  Network profile: %s\n' "$name" "${svc:-unknown}" "$INSTANCE_NETWORK"
    show_ui_endpoint "$name"
    if [[ -n "${INSTANCE_PREVIEW_PORT:-}" ]]; then
      if [[ "$svc" == active ]]; then
        if ! image_supports_preview "$INSTANCE_IMAGE"; then
          log 'INFO configured image lacks preview support; checking the running container image'
        fi
        running_image=$(podman inspect --format '{{.Image}}' "crowsl-$name" 2>/dev/null || :)
        if [[ -z "$running_image" ]]; then
          log 'UNKNOWN running container image; preview relay support cannot be verified'
          errors=1
        elif ! image_supports_preview "$running_image"; then
          log 'FAIL running container image lacks the preview relay'
          errors=1
        else
          applied=$(preview_service_port "$name" 2>/dev/null || :)
          if [[ "$applied" =~ ^[0-9]+$ ]]; then
            if [[ "$applied" != "$INSTANCE_PREVIEW_PORT" ]]; then
              log "WARN preview listener is on port $applied; configured port $INSTANCE_PREVIEW_PORT applies after restart"
            fi
            if ! timeout 8s python3 "$KIT_DIR/network/ui.py" --instance "$name" \
              --port "$applied" --check-preview; then
              log "FAIL preview listener or instance socket check; inspect crowsl-preview-$name.service"
              errors=1
            fi
          else
            log 'UNKNOWN preview listener port; its service process could not be verified'
            errors=1
          fi
        fi
      else
        log 'SKIP preview listener and upstream socket checks (instance is not active)'
      fi
    fi
    if workspace=$(resolve_workspace "$INSTANCE_WORKSPACE"); then
      if podman_mount_visible "$workspace"; then log 'PASS selected instance workspace is visible to Podman';
      else log 'FAIL selected instance workspace is not visible to Podman'; errors=1; fi
    else
      log 'FAIL selected instance workspace is missing or outside the configured root'; errors=1
    fi
    case "$svc" in
      active)
        if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then
          variant=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
          if ! timeout 12s python3 "$KIT_DIR/network/ui.py" --instance "$name" \
            --port "$INSTANCE_UI_PORT" --check "$variant"; then
            log "WebUI journal: journalctl --user -u crowsl-ui-$name.service"
            errors=1
          fi
        fi
        if [[ "$INSTANCE_NETWORK" == unrestricted || "$INSTANCE_POLICY_VERSION" != 2 ]]; then
          log "FAIL legacy network configuration; select explicitly with crowsl network set $name --profile PROFILE"
          errors=1
        elif actual=$(network_container_state "$name" "$INSTANCE_NETWORK") && [[ "$actual" == compatible ]]; then
          log 'PASS container network/proxy configuration matches the selected profile'
        else
          log "FAIL container network/proxy configuration differs; use crowsl network reload $name"
          errors=1
        fi
        if [[ "$INSTANCE_NETWORK" != offline && "$proxy_state" != active ]]; then
          log 'FAIL selected instance proxy is not active'; errors=1
        elif [[ "$INSTANCE_NETWORK" != offline && "$INSTANCE_POLICY_VERSION" == 2 ]] && proxy_policy_pending "$name"; then
          log "FAIL prepared policy is not loaded; apply with crowsl network reload $name"; errors=1
        fi ;;
      inactive|deactivating) log "SKIP running container checks (instance $name is not active)" ;;
      *) log 'FAIL instance service is failed or unavailable'; errors=1 ;;
    esac
  else
    printf '\nNo instances are configured.\nSet up CroWSL:\n  crowsl crow\n'
  fi
  printf '\nRecent service failures (current boot)\n'
  local journal
  if journal=$(timeout 3s journalctl --user -b -p err --no-pager -o cat -n 3 2>/dev/null); then
    if [[ -n "$journal" ]]; then printf '%s\n' "$journal"; else log '  None reported.'; fi
  else
    log '  Journal unavailable.'
  fi
  printf 'For details: systemctl --user status <unit> --no-pager -l\n'
  doctor_guidance "$name"
  ((errors == 0))
}

security_check() {
  local name=$1 workspace
  load_instance "$name"
  workspace=$(resolve_workspace "$INSTANCE_WORKSPACE") || return
  python3 "$KIT_DIR/diagnostics/security.py" --instance "$name" --workspace "$workspace" \
    --network "$INSTANCE_NETWORK" --policy-version "${INSTANCE_POLICY_VERSION:-1}" \
    --variant "${INSTANCE_VARIANT:-pi}" --ui-port "${INSTANCE_UI_PORT:-0}"
}

# Extra guidance belongs with diagnostics, not the first-run command summary.
doctor_guidance() {
  local name=${1:-<NAME>} distro=${WSL_DISTRO_NAME:-<Distro>}
  printf '\nTroubleshooting\n'
  printf '  %-19s %s\n' 'Open a Bash shell:' "crowsl shell $name --terminal"
  printf '  %-19s %s\n' 'Live checks:' "crowsl doctor security $name"
  distro=${distro//\'/\'\'}
  printf '\nWindows PowerShell\n'
  printf '  %-19s %s\n' 'Open the WSL shell:' "wsl -d '$distro'"
  printf '  %-19s %s\n' 'Terminate WSL:' "wsl --terminate '$distro'"
  printf '  Stop instances with crowsl stop --all before terminating WSL. Termination does not pause them.\n'
}
