#!/usr/bin/env bash
# Functions only: sourcing this module must not mutate runtime state.

instance_file() {
  local name=$1
  [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || fail "Invalid instance name: $name"
  printf '%s/%s.conf\n' "$INSTANCE_DIR" "$name"
}

load_instance() {
  local name=$1 file
  file=$(instance_file "$name")
  [[ -f "$file" ]] || fail "Instance '$name' was not found."$'\nList available instances:\n  crowsl list'
  INSTANCE_NAME=$name
  INSTANCE_IMAGE=''
  INSTANCE_WORKSPACE=''
  INSTANCE_PORTS=''
  INSTANCE_VOLUMES=''
  INSTANCE_AUTOSTART='no'
  INSTANCE_UI_PORT=''
  INSTANCE_PREVIEW_PORT=''
  INSTANCE_VARIANT=''
  INSTANCE_POLICY_VERSION=1
  INSTANCE_NETWORK='unrestricted' # legacy instances retain their previous networking
  # Generated configuration is trusted local data, not input from project directories.
  source "$file"
  # Startup is always manual. Ignore any old persisted autostart value.
  INSTANCE_AUTOSTART=no
  [[ -n "$INSTANCE_IMAGE" ]] || fail "Missing image in $file"
}

save_instance() {
  ensure_state || return
  local file temporary
  file=$(instance_file "$INSTANCE_NAME") || return
  if [[ -f "$file" ]] && ! grep -q '^INSTANCE_POLICY_VERSION=2$' "$file"; then
    local backup="$STATE_DIR/backups/unversioned/$INSTANCE_NAME.conf"
    install -d -m 700 "$(dirname "$backup")" || return
    if [[ ! -f "$backup" ]]; then cp -p -- "$file" "$backup" || return; fi
  fi
  temporary=$(mktemp "$INSTANCE_DIR/.instance.XXXXXX") || return
  {
    printf 'INSTANCE_UI_PORT=%q\n' "${INSTANCE_UI_PORT:-}"
    printf 'INSTANCE_PREVIEW_PORT=%q\n' "${INSTANCE_PREVIEW_PORT:-}"
    printf 'INSTANCE_VARIANT=%q\n' "${INSTANCE_VARIANT:-}"
    printf 'INSTANCE_POLICY_VERSION=%q\n' "${INSTANCE_POLICY_VERSION:-1}"
    printf 'INSTANCE_IMAGE=%q\n' "$INSTANCE_IMAGE"
    printf 'INSTANCE_WORKSPACE=%q\n' "$INSTANCE_WORKSPACE"
    printf 'INSTANCE_PORTS=%q\n' "$INSTANCE_PORTS"
    printf 'INSTANCE_VOLUMES=%q\n' "$INSTANCE_VOLUMES"
    printf 'INSTANCE_AUTOSTART=no\n'
    printf 'INSTANCE_NETWORK=%q\n' "$INSTANCE_NETWORK"
  } > "$temporary" || return
  merge_settings "$temporary" "$file"
}

# Initialize the dedicated, user-owned agent configuration directory once. Do not
# treat it as disposable runtime state: existing files (including empty files) win.
# Callers creating this directory must never mount a shared proxy/UI parent.
initialize_shared_agent_config() {
  local shared="$STATE_DIR/shared"
  [[ ! -L "$shared" ]] || fail "Shared configuration directory must not be a symlink: $shared"
  if [[ ! -d "$shared" ]]; then mkdir -m 700 -- "$shared" || return; fi
  [[ -e "$shared/AGENTS.md" || -L "$shared/AGENTS.md" ]] ||
    ( set -o noclobber; umask 077; printf '%s\n' '# Git workflow' '' '- Make focused autonomous commits after validation; exclude unrelated user changes.' '- Do not push unless explicitly asked. Follow repository branch and merge instructions.' '- Follow repository instructions and explicit user requests when they differ from these defaults.' '- If author identity is missing, ask instead of inventing one or changing Git configuration.' > "$shared/AGENTS.md" ) || return
}

write_quadlet() {
  local name=$1 file workspace line temporary socket agegr=no alias_path=''
  local ca_dir
  ca_dir=$(ca_directory)
  QUADLET_CHANGED=no
  load_instance "$name" || return
  if [[ "${INSTANCE_VARIANT:-}" == pi-web ]] && pi_web_uses_agegr "$INSTANCE_IMAGE"; then
    agegr=yes
  fi
  [[ -n "$INSTANCE_WORKSPACE" ]] || return 0
  [[ "$INSTANCE_NETWORK" != unrestricted ]] || fail "Legacy unrestricted instance $name: explicitly select offline/restricted networking before restarting"
  workspace=$(resolve_workspace "$INSTANCE_WORKSPACE") || return
  initialize_shared_agent_config || return
  if [[ -n "${WINDOWS_WORKSPACE:-}" ]] && image_supports_workspace_alias "$INSTANCE_IMAGE"; then
    workspace_root_id "$WINDOWS_WORKSPACE" no ensure >/dev/null || return
    alias_path=$(workspace_alias_path "$workspace") || return
  fi
  file="$QUADLET_DIR/crowsl-$name.container"

  temporary=$(mktemp "$QUADLET_DIR/.quadlet.XXXXXX") || return
  {
    # Agegr binds only to container loopback and uses the per-instance sockets.
    # WSL's system network-online target may never be activated.
    if [[ "$agegr" == yes ]]; then printf '[Quadlet]\nDefaultDependencies=false\n\n'; fi
    printf '[Unit]\nDescription=CroWSL - %s\n' "$name"
    if access_service_enabled "$name"; then
      printf 'Wants=%s\nAfter=%s\n' "$(access_service_name "$name")" "$(access_service_name "$name")"
    fi
    if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then printf 'Wants=crowsl-ui-%s.service\n' "$name"; fi
    [[ -z "${INSTANCE_PREVIEW_PORT:-}" ]] || printf 'Wants=crowsl-preview-%s.service\n' "$name"
    printf '\n'
    printf '[Container]\n'
    printf 'Image=%s\n' "$INSTANCE_IMAGE"
    if [[ "$INSTANCE_IMAGE" == localhost/* || "$INSTANCE_IMAGE" == sha256:* ]]; then
      printf 'Pull=never\n'
    fi
    printf 'ContainerName=crowsl-%s\n' "$name"
    printf 'UserNS=keep-id\n'
    printf 'User=%s:%s\n' "$(id -u)" "$(id -g)"
    printf 'NoNewPrivileges=true\nDropCapability=all\n'
    printf 'Volume=%s:/workspace:rw\n' "$workspace"
    printf 'Volume=%s:/run/crowsl-shared:ro\n' "$STATE_DIR/shared"
    if [[ -n "$alias_path" ]]; then
      printf 'Environment=CROWSL_WORKSPACE_ALIAS=%s\n' "$alias_path"
    fi
    if [[ "${INSTANCE_VARIANT:-pi}" == paperclip ]]; then
      printf 'Volume=crowsl-%s-paperclip:/paperclip:U\n' "$name"
      printf 'Environment=HOME=/paperclip\nEnvironment=PAPERCLIP_HOME=/paperclip\n'
    else
      printf 'Volume=crowsl-%s-pi:/home/node/.pi:U\n' "$name"
      printf 'Environment=HOME=/home/node\n'
    fi
    case "${INSTANCE_VARIANT:-pi}" in
      pi|pi-web|paperclip) printf 'Volume=crowsl-%s-dev:/opt/crowsl-dev:U\n' "$name" ;;
    esac
    [[ -s "$ca_dir/ca-certificates.crt" ]] || fail 'Managed CA bundle missing; run crowsl crow --runtime-only'
    printf 'Volume=%s:/run/crowsl-ca:ro\n' "$ca_dir"
    printf 'Environment=SSL_CERT_FILE=/run/crowsl-ca/ca-certificates.crt\n'
    printf 'Environment=CURL_CA_BUNDLE=/run/crowsl-ca/ca-certificates.crt\n'
    printf 'Environment=NODE_EXTRA_CA_CERTS=/run/crowsl-ca/ca-certificates.crt\n' 
    if access_service_enabled "$name"; then
      local access_dir
      access_dir=$(access_service_socket_dir "$name")
      printf 'Volume=%s:/run/crowsl-access:ro\n' "$access_dir"
    fi
    case "$INSTANCE_NETWORK" in
      offline)
        printf 'Network=none\n'
        if [[ -z "${INSTANCE_UI_PORT:-}" ]]; then
          printf 'Environment=CROWSL_PROXY_ENABLED=0\n'
          printf 'Exec=/usr/local/bin/crowsl-proxy-entrypoint %s -- sleep infinity\n' "$name"
        fi ;;
      unrestricted) fail 'Unrestricted networking is no longer supported for generated instances' ;;
      *)
        if [[ "$INSTANCE_POLICY_VERSION" == 2 ]]; then socket=$(proxy_socket "$name");
        else socket=$(legacy_proxy_socket "$INSTANCE_NETWORK"); fi
        printf 'Network=none\n'
        printf 'Volume=%s:/run/crowsl-proxy:ro\n' "$(dirname "$socket")"
        printf 'Environment=HTTP_PROXY=http://127.0.0.1:3128\n'
        printf 'Environment=HTTPS_PROXY=http://127.0.0.1:3128\n'
        printf 'Environment=http_proxy=http://127.0.0.1:3128\n'
        printf 'Environment=https_proxy=http://127.0.0.1:3128\n'
        # The JVM does not honor HTTP(S)_PROXY. Retain image trust options separately.
        printf 'Environment="JDK_JAVA_OPTIONS=-Dhttps.proxyHost=127.0.0.1 -Dhttps.proxyPort=3128 -Dhttp.proxyHost=127.0.0.1 -Dhttp.proxyPort=3128 -Dhttp.nonProxyHosts=localhost|127.*|[::1]"\n'
        printf 'Environment=NO_PROXY=localhost,127.0.0.1\n'
        if [[ -z "${INSTANCE_UI_PORT:-}" ]]; then
          printf 'Exec=/usr/local/bin/crowsl-proxy-entrypoint %s\n' "$name"
        fi
        ;;
    esac

    [[ -z "$INSTANCE_PORTS" ]] || fail 'Legacy PublishPort settings must be removed explicitly before regeneration; Network=none requires socket forwarding'
    if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then
      local ui_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/crowsl/ui/$name"
      local ui_dir_created=no
      [[ -d "$ui_dir" ]] || ui_dir_created=yes
      install -d -m 700 "$ui_dir" || return
      if [[ "$ui_dir_created" == yes ]]; then
        logger -t crowsl-runtime -- "Quadlet generation created UI socket directory for instance $name at $ui_dir" 2>/dev/null || :
      fi
      printf 'Volume=%s:/run/crowsl-ui:rw\n' "$ui_dir"
      [[ "$INSTANCE_NETWORK" != offline ]] || printf 'Environment=CROWSL_PROXY_ENABLED=0\n'
      case "$INSTANCE_VARIANT" in
        pi-web)
          printf 'Environment=CROWSL_UI_PORT=8732\n'
          if [[ "$agegr" == yes ]]; then
            printf 'Exec=/usr/local/bin/crowsl-proxy-entrypoint %s -- /usr/local/bin/pi-web --hostname 127.0.0.1 --port 8732 --no-open\n' "$name"
          else
            printf 'Exec=/usr/local/bin/crowsl-proxy-entrypoint %s -- pi-web --host 127.0.0.1 --port 8732\n' "$name"
          fi ;;
        paperclip)
          printf 'Environment=CROWSL_UI_PORT=3100\n'
          printf 'Exec=/usr/local/bin/crowsl-proxy-entrypoint %s -- node /app/server/dist-runtime/index.mjs\n' "$name" ;;
        *) fail 'UI forwarding is supported only for known browser images' ;;
      esac
    fi

    if [[ -n "${INSTANCE_PREVIEW_PORT:-}" ]]; then
      local preview_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/crowsl/preview/$name"
      install -d -m 700 "$preview_dir" || return
      printf 'Volume=%s:/run/crowsl-preview:rw\n' "$preview_dir"
      printf 'Environment=CROWSL_PREVIEW_ENABLED=1\n'
    fi

    while IFS= read -r line; do
      [[ -n "$line" ]] && printf 'Volume=%s\n' "$line"
    done <<< "$INSTANCE_VOLUMES"

    printf '\n[Service]\n'
    printf 'ExecStartPre=/usr/bin/mountpoint -q %s\n' "$WORKSPACE_ROOT"
    printf 'Restart=on-failure\n'
    if [[ "${INSTANCE_VARIANT:-pi}" == paperclip ]]; then
      # Podman may need several minutes to map the large upstream rootfs into
      # the keep-id namespace on the first container start.
      printf 'TimeoutStartSec=600\n'
    else
      printf 'TimeoutStartSec=180\n'
    fi
    # No [Install]/WantedBy: Quadlet must never start an agent on WSL boot.
  } > "$temporary" || return
  local status
  if replace_generated "$temporary" "$file"; then
    QUADLET_CHANGED=yes
  else
    status=$?
    [[ "$status" == 1 ]] || return "$status"
  fi
  if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then write_ui_unit "$name" "$INSTANCE_UI_PORT" || return; fi
  if [[ -n "${INSTANCE_PREVIEW_PORT:-}" ]]; then write_preview_unit "$name" "$INSTANCE_PREVIEW_PORT" || return; fi

}

service_name() { printf 'crowsl-%s.service\n' "$1"; }

instance_ui_url() {
  local name=$1 state=${2:-active} suffix='' workspace env line
  if [[ "${INSTANCE_VARIANT:-}" == pi-web ]] && pi_web_uses_agegr "$INSTANCE_IMAGE"; then
    workspace=/workspace
    if [[ "$state" == active ]]; then
      # An already-running container may still use the previous workspace or
      # image; use its applied environment rather than the saved configuration.
      if env=$(podman container inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "crowsl-$name" 2>/dev/null); then
        while IFS= read -r line; do
          if [[ "$line" == CROWSL_WORKSPACE_ALIAS=/pi/* || "$line" == CROWSL_WORKSPACE_ALIAS=/tmp/crowsl-workspaces/* ]]; then
            workspace=${line#CROWSL_WORKSPACE_ALIAS=}
            break
          fi
        done <<< "$env"
      fi
    elif [[ "$state" == inactive || "$state" == failed ]] && [[ -n "${WINDOWS_WORKSPACE:-}" ]] && image_supports_workspace_alias "$INSTANCE_IMAGE"; then
      if env=$(resolve_workspace "$INSTANCE_WORKSPACE" 2>/dev/null) && line=$(workspace_alias_path "$env" 2>/dev/null); then
        workspace=$line
      fi
    fi
    suffix=/?cwd=$(python3 -c 'import sys; from urllib.parse import quote; print(quote(sys.argv[1], safe=""))' "$workspace") || return
  fi
  printf 'http://127.0.0.1:%s%s' "$INSTANCE_UI_PORT" "$suffix"
}

instance_preview_url() { printf 'http://127.0.0.1:%s' "$INSTANCE_PREVIEW_PORT"; }

all_instances() {
  local file
  for file in "$INSTANCE_DIR"/*.conf; do
    [[ -f "$file" ]] && basename "$file" .conf
  done
  return 0
}

service_action() {
  local action=$1 name=$2
  load_instance "$name" || return
  if [[ "$action" == start ]] && systemctl --user is-active --quiet "$(service_name "$name")"; then
    [[ "$INSTANCE_NETWORK" != unrestricted ]] || warn "NONCOMPLIANT: Legacy instance $name is running with unrestricted networking."
    printf 'Instance %s is already running.\n' "$name"
    finish_instance_start "$name"
    return $?
  fi
  if [[ "$action" != stop ]]; then
    [[ "$INSTANCE_NETWORK" != unrestricted ]] || fail 'Select offline/restricted networking explicitly before starting or restarting this legacy instance'
    [[ -n "$INSTANCE_WORKSPACE" ]] || fail "No workspace selected for $name"
    ensure_podman_mount check "$INSTANCE_WORKSPACE" || return
    workspace_check_writable "$INSTANCE_WORKSPACE" || return
    if [[ "$INSTANCE_NETWORK" != offline ]]; then proxy_require "$name" || return; fi
    if access_service_enabled "$name"; then access_service_unit "$name" || return; fi
    write_quadlet "$name" || return
    systemctl --user daemon-reload || return
  fi
  if [[ "$action" != stop ]]; then
    notice "Starting instance $name. This may take some time..."
  fi
  case "$action" in
    restart)
      systemctl --user stop "$(service_name "$name")" || return
      podman rm --ignore -f "crowsl-$name" >/dev/null || return
      if access_service_enabled "$name"; then
        systemctl --user start "$(access_service_name "$name")" || return
        access_service_wait "$name" || return
      fi
      systemctl --user start "$(service_name "$name")" || return ;;
    *)
      if [[ "$action" == start ]] && access_service_enabled "$name"; then
        systemctl --user start "$(access_service_name "$name")" || return
        access_service_wait "$name" || return
      fi
      systemctl --user "$action" "$(service_name "$name")" || return ;;
  esac
  if [[ "$action" == stop ]]; then
    log "Instance $name is stopped."
  else
    finish_instance_start "$name"
  fi
}

# Probe only the selected project, with exclusive creation and immediate cleanup.
workspace_check_writable() {
  local workspace=$1 probe
  probe=$(mktemp -- "$workspace/.crowsl-write-check.XXXXXXXX") || {
    fail "Cannot write to instance workspace: $workspace"
  }
  rm -- "$probe" || fail "Cannot remove workspace check file: $probe"
}

manage_services() {
  local action=$1 target=${2:-$DEFAULT_INSTANCE} name
  if [[ "$target" == --all ]]; then
    while IFS= read -r name; do
      service_action "$action" "$name"
    done < <(all_instances)
  else
    service_action "$action" "$target"
  fi
}

# Prefer the image's usual port, skipping saved assignments (including stopped
# instances) and ports currently occupied on the host. This is a point-in-time
# probe; the forwarding service still owns the actual bind when started.
select_ui_port() {
  local name=$1 preferred=$2 other files=()
  while IFS= read -r other; do files+=("$(instance_file "$other")"); done < <(all_instances)
  python3 - "$preferred" "${files[@]}" <<'PYPORT'
import re
import socket
import sys
from pathlib import Path

reserved = set()
for filename in sys.argv[2:]:
    for value in re.findall(r'^INSTANCE_(?:UI|PREVIEW)_PORT=([0-9]+)$', Path(filename).read_text(), re.M):
        reserved.add(int(value))
preferred = int(sys.argv[1])
for port in range(preferred, 65536):
    if port in reserved:
        continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            continue
    print(port)
    break
else:
    sys.exit('Error: No available UI port; choose one with --ui-port')
PYPORT
}

select_preview_port() {
  local name=$1 preferred=$2 other files=()
  while IFS= read -r other; do files+=("$(instance_file "$other")"); done < <(all_instances)
  python3 - "$preferred" "${files[@]}" <<'PYPORT'
import re, socket, sys
from pathlib import Path
reserved=set()
for filename in sys.argv[2:]:
    text=Path(filename).read_text()
    reserved.update(map(int, re.findall(r'^INSTANCE_(?:UI|PREVIEW)_PORT=([0-9]+)$', text, re.M)))
for port in range(int(sys.argv[1]), 65536):
    if port in reserved: continue
    with socket.socket() as probe:
        try: probe.bind(('127.0.0.1', port))
        except OSError: continue
    print(port); break
else: sys.exit('Error: No available preview port; choose one with --preview-port')
PYPORT
}

# Resolve image variants to their concrete tags; custom tags are allowed.
configure_instance() {
  local mode=$1 name=$2 image='' workspace='' network='' interactive=no approve=no ui_port='' preview_port='' preview_explicit=no start=ask
  local current_image='' current_workspace='' current_network='offline' selected resolved
  shift 2
  [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || fail "Invalid instance name: $name"
  if [[ "$mode" == create ]]; then
    [[ ! -f "$(instance_file "$name")" ]] || fail "Instance already exists: $name"
    INSTANCE_PORTS=''; INSTANCE_VOLUMES=''; INSTANCE_VARIANT=''; INSTANCE_POLICY_VERSION=2; INSTANCE_UI_PORT=''; INSTANCE_PREVIEW_PORT=''
  else
    load_instance "$name" || return
    current_image=$INSTANCE_IMAGE
    current_workspace=$INSTANCE_WORKSPACE
    current_network=${INSTANCE_NETWORK:-unrestricted}
  fi
  if (($# == 0)) && [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 2 ]]; then interactive=yes; fi
  while (($#)); do
    case "$1" in
      --image) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --image'; image=$2; shift 2 ;;
      --workspace) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --workspace'; workspace=$2; shift 2 ;;
      --profile) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --profile'; network=$2; approve=yes; shift 2 ;;
      --ui-port) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing --ui-port value'; ui_port=$2; shift 2 ;;
      --preview-port) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing --preview-port value'; preview_port=$2; preview_explicit=yes; shift 2 ;;
      --start|--no-start)
        [[ "$mode" == create ]] || fail "$1 is only valid with create"
        [[ "$start" == ask ]] || fail 'Supply only one of --start / --no-start'
        [[ "$1" != --start ]] || start=yes
        [[ "$1" != --no-start ]] || start=no
        shift ;;
      *) fail "Unknown option: $1" ;;
    esac
  done
  if [[ "$mode" == create || "$interactive" == yes ]]; then
    if [[ -z "$image" ]]; then
      if [[ -n "$current_image" ]]; then
        image=$(ask_value 'Agent image' "$(image_variant "$current_image")" --image)
      else
        image=$(ask_image)
      fi
    fi
    # Validate the selected image before prompting for workspace or network.
    if [[ "$mode" == create ]]; then
      prepare_image "$image" || return
    else
      validate_image "$image" || return
    fi
    [[ -n "$workspace" ]] || workspace=$(ask_value "Project folder (relative to ${WINDOWS_WORKSPACE:-$WORKSPACE_ROOT})" "${current_workspace#"$WORKSPACE_ROOT"/}" --workspace)
  fi
  if [[ -z "$network" && "$mode" == create ]]; then
    network=$(choose_network)
  fi
  [[ -n "$network" ]] || network=$current_network
  [[ "$network" != unrestricted ]] || fail 'Select offline or a restricted network preset; unrestricted is not supported'
  if [[ "$network" != offline ]]; then
    policy_names | grep -Fx -- "$network" >/dev/null || fail "Unknown network preset: $network"
  fi
  profile_info describe --preset "$network" --instance "$name" >&2 || return
  [[ -n "$image" ]] || image=$current_image
  [[ -n "$workspace" ]] || workspace=$current_workspace
  [[ -n "$image" && -n "$workspace" ]] || fail 'Image and workspace required'
  resolved=$(resolve_workspace "$workspace") || return
  selected=$(resolve_image "$image")
  validate_image "$image" || return
  local variant args=()
  variant=$(image_variant "$selected")
  if [[ "$selected" == "$current_image" && -n "${INSTANCE_VARIANT:-}" ]]; then variant=$INSTANCE_VARIANT; fi
  if [[ "$preview_explicit" != yes ]]; then preview_port=${INSTANCE_PREVIEW_PORT:-}; fi
  if [[ "$mode" == create && -z "$preview_port" ]]; then preview_port=$(select_preview_port "$name" 4173) || return; fi
  if [[ -n "$preview_port" ]]; then
    [[ "$preview_port" =~ ^[0-9]{4,5}$ ]] && ((10#$preview_port >= 1024 && 10#$preview_port <= 65535)) || fail 'Preview port must be 1024..65535'
    preview_port=$((10#$preview_port))
  fi
  local other
  if [[ -n "$preview_port" ]]; then
    while IFS= read -r other; do
      [[ "$other" == "$name" ]] && continue
      grep -qx "INSTANCE_PREVIEW_PORT=$preview_port" "$(instance_file "$other")" && fail "Preview port already assigned to $other; use --preview-port"
      grep -qx "INSTANCE_UI_PORT=$preview_port" "$(instance_file "$other")" && fail "Port already assigned to $other; use --preview-port"
    done < <(all_instances)
  fi
  if [[ "$variant" == pi-web || "$variant" == paperclip ]]; then
    [[ -n "$ui_port" ]] || ui_port=${INSTANCE_UI_PORT:-}
    if [[ -z "$ui_port" ]]; then
      local preferred_port=8732
      [[ "$variant" != paperclip ]] || preferred_port=3100
      ui_port=$(select_ui_port "$name" "$preferred_port") || return
    fi
    [[ "$ui_port" =~ ^[0-9]{4,5}$ ]] && ((10#$ui_port >= 1024 && 10#$ui_port <= 65535)) || fail 'UI port must be 1024..65535'
    ui_port=$((10#$ui_port))
    local other
    while IFS= read -r other; do
      [[ "$other" == "$name" ]] && continue
      if grep -qx "INSTANCE_UI_PORT=$ui_port" "$(instance_file "$other")"; then fail "UI port already assigned to $other; use --ui-port"; fi
      if grep -qx "INSTANCE_PREVIEW_PORT=$ui_port" "$(instance_file "$other")"; then fail "UI port is assigned as a preview port for $other; use --ui-port"; fi
    done < <(all_instances)
  else
    [[ -z "$ui_port" ]] || fail '--ui-port requires a browser image'
  fi
  if [[ -n "$preview_port" ]]; then
    [[ -z "$ui_port" || "$ui_port" != "$preview_port" ]] || fail 'Preview port must differ from the bundled UI port'
    if [[ "$preview_explicit" == yes && ( "$mode" == create || "$preview_port" != "${INSTANCE_PREVIEW_PORT:-}" ) ]]; then
      python3 - "$preview_port" <<'PYPORT' || fail 'Preview port is currently in use; choose another --preview-port'
import socket, sys
with socket.socket() as probe:
    try: probe.bind(('127.0.0.1', int(sys.argv[1])))
    except OSError: raise SystemExit(1)
PYPORT
    fi
  fi
  if [[ ! "$variant" =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$ ]]; then
    variant="custom-$(printf '%s' "$selected" | sha256sum | cut -c 1-12)"
  fi
  [[ "$mode" != create && "$approve" != yes && "$selected" == "$current_image" ]] || args+=(--approve)
  if [[ "$mode" == create || "$selected" != "$current_image" ]]; then
    selected=$(podman image inspect --format '{{.Id}}' "$selected") || fail 'Cannot pin selected image'
    # Podman may report a bare ID; persist only a validated, prefixed SHA-256 ID.
    selected=${selected#sha256:}
    [[ "$selected" =~ ^[0-9a-f]{64}$ ]] || fail 'Podman returned an invalid image ID'
    selected="sha256:$selected"
  fi
  policy prepare --instance "$name" --image "$variant" --preset "$network" "${args[@]}" >/dev/null || return
  if [[ "$mode" == create ]]; then
    # A deleted name may still have state from an older install; a new instance
    # never inherits an applied grant, even when its network profile matches.
    access_invalidate_active "$name" || return
  else
    access_invalidate_profile_change "$name" "$current_network" "$network" || return
  fi
  INSTANCE_NAME=$name
  INSTANCE_UI_PORT=$ui_port
  INSTANCE_PREVIEW_PORT=$preview_port
  INSTANCE_VARIANT=$variant
  INSTANCE_POLICY_VERSION=2
  INSTANCE_IMAGE=$selected
  INSTANCE_WORKSPACE=$resolved
  INSTANCE_AUTOSTART=no
  INSTANCE_NETWORK=$network
  save_instance || return
  QUADLET_CHANGED=no
  write_quadlet "$name" || return
  if [[ "$QUADLET_CHANGED" == yes ]]; then systemctl --user daemon-reload || return; fi
  printf '%s instance: %s\n  Image: %s\n  Workspace: %s\n  Network: %s\n  Startup: manual\n' \
    "$([[ "$mode" == create ]] && printf Created || printf Updated)" "$name" "$selected" "$resolved" "$INSTANCE_NETWORK"
  [[ -z "$INSTANCE_PREVIEW_PORT" ]] || show_preview_endpoint "$name"
  if [[ "$mode" == create ]]; then
    INSTANCE_CREATE_START=$start
  fi
}

delete_instance() {
  local name=$1 volume runtime
  load_instance "$name" || return
  printf 'Deleting instance %s permanently removes its credentials, sessions, SDKs,\n' "$name" >&2
  notice 'and application data. Workspace files and images are kept.'
  confirm_action "Delete instance $name and its saved data?" || return
  runtime="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/crowsl"
  # A missing generated agent unit is normal for an instance never started.
  # Container removal must succeed before deleting any persistent data.
  if ! systemctl --user stop "$(service_name "$name")"; then
    if systemctl --user is-active --quiet "$(service_name "$name")"; then
      fail "Could not stop instance $name; no saved data deleted"
    fi
  fi
  systemctl --user disable "$(service_name "$name")" >/dev/null 2>&1 || :
  if [[ -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/crowsl-ui-$name.service" ]]; then
    systemctl --user disable --now "crowsl-ui-$name.service" || return
  fi
  if [[ -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/crowsl-preview-$name.service" ]]; then
    systemctl --user disable --now "crowsl-preview-$name.service" || return
  fi
  podman rm --ignore -f "crowsl-$name" >/dev/null || return
  # Exact owned names only, including volumes from previously selected variants.
  # Never force volume deletion: another container may still be using one.
  for volume in "crowsl-$name-pi" "crowsl-$name-paperclip" "crowsl-$name-dev"; do
    podman volume rm --ignore -- "$volume" || return
  done
  # Keep the instance definition until volume deletion succeeds so failures can be retried.
  rm -f -- "$QUADLET_DIR/crowsl-$name.container" \
    "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/crowsl-ui-$name.service" \
    "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/crowsl-preview-$name.service" \
    "$STATE_DIR/network/active/$name.json" "$STATE_DIR/network/instances/$name.domains" \
    "$STATE_DIR/access/configured/$name.json" "$STATE_DIR/access/active/$name.json" \
    "$STATE_DIR/backups/unversioned/$name.conf" "$runtime/policies/$name.json" \
    "$STATE_DIR/upgrades/instances/$name.json" "$STATE_DIR/upgrades/running/$name" || return
  # Credentials are target-scoped and may serve other instances; preserve them.
  access_service_remove "$name" || return
  local backup
  for backup in "$STATE_DIR"/upgrades/backups/*/"$name.conf"; do
    rm -f -- "$backup" || return
  done
  rm -rf -- "$runtime/ui/$name" "$runtime/preview/$name" "$runtime/proxy/$name" || return
  logger -t crowsl-runtime -- "crowsl delete cleared UI and proxy socket directories for instance $name under $runtime" 2>/dev/null || :
  rm -f -- "$(instance_file "$name")" || return
  systemctl --user daemon-reload || return
  log "Deleted instance $name and its saved data (workspace files and images kept)"
}

actual_workspace() {
  local name=$1
  podman inspect --format '{{range .Mounts}}{{if eq .Destination "/workspace"}}{{.Source}}{{end}}{{end}}' "crowsl-$name" 2>/dev/null || :
}

list_instances() {
  local current state relative url image width=0 stacked=no found=no
  local colors green='' yellow='' red='' reset='' shade=''
  if [[ -t 1 ]]; then
    read -r _ width < <(stty size 2>/dev/null </dev/tty) || width=80
    if ((width < 110)); then stacked=yes; fi
    if [[ -z "${NO_COLOR:-}" && -n "${TERM:-}" && "$TERM" != dumb ]] &&
      colors=$(tput colors 2>/dev/null) && [[ "$colors" =~ ^[0-9]+$ ]] && ((colors >= 8)); then
      { green=$(tput setaf 2) && yellow=$(tput setaf 3) && red=$(tput setaf 1) &&
        reset=$(tput sgr0); } 2>/dev/null || { green=''; yellow=''; red=''; reset=''; }
    fi
  fi
  if [[ "$stacked" == no ]]; then
    printf '%-14s %-24s %-10s %-12s %-20s %-32s %s\n' NAME IMAGE STATUS NETWORK WORKSPACE 'BUNDLED UI URL' 'PREVIEW URL'
  fi
  while IFS= read -r current; do
    found=yes
    load_instance "$current"
    if [[ "${CROWSL_FAST_OVERVIEW:-0}" == 1 ]]; then
      state='unchecked'
    else
      state=$(timeout 2s systemctl --user is-active "$(service_name "$current")" 2>/dev/null || :)
    fi
    relative=${INSTANCE_WORKSPACE#"$WORKSPACE_ROOT"/}
    [[ "$INSTANCE_WORKSPACE" == "$WORKSPACE_ROOT" ]] && relative='.'
    url='-'
    [[ -z "${INSTANCE_UI_PORT:-}" ]] || url=$(instance_ui_url "$current" "$state")
    [[ -z "${INSTANCE_PREVIEW_PORT:-}" ]] || url="${url:+$url; }Preview: $(instance_preview_url "$current")"
    image=$(instance_image_label)
    case "$state" in
      active) shade=$green ;;
      inactive|activating|deactivating|reloading) shade=$yellow ;;
      failed) shade=$red ;;
      *) shade='' ;;
    esac
    if [[ "$stacked" == yes ]]; then
      printf 'Instance %s\n  Agent image: %s\n  Service: %s%s%s\n  Network profile: %s\n  Project folder: %s\n' \
        "$current" "$image" "$shade" "${state:-unknown}" "${shade:+$reset}" "${INSTANCE_NETWORK:-offline}" "${relative:-not selected}"
      if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then printf '  Browser URL: %s\n' "$(instance_ui_url "$current" "$state")"; fi
      [[ -z "${INSTANCE_PREVIEW_PORT:-}" ]] || printf '  Preview URL: %s\n' "$(preview_endpoint_label "$current")"
      printf '\n'
    else
      local ui_url='-' preview_url='-'
      [[ -z "${INSTANCE_UI_PORT:-}" ]] || ui_url=$(instance_ui_url "$current" "$state")
      [[ -z "${INSTANCE_PREVIEW_PORT:-}" ]] || preview_url=$(preview_endpoint_label "$current")
      printf '%-14s %-24s %s%-10s%s %-12s %-20s %-32s %s\n' "$current" "$image" "$shade" "${state:-inactive}" "${shade:+$reset}" "${INSTANCE_NETWORK:-offline}" "${relative:-<none>}" "$ui_url" "$preview_url"
    fi
  done < <(all_instances)
  if [[ "$stacked" == no ]]; then printf '\n'
  elif [[ "$found" == no ]]; then log 'No instances are configured.'; fi
}

status() {
  local name=$1 verbose=${2:-} actual state
  load_instance "$name" || return
  state=$(systemctl --user is-active "$(service_name "$name")" 2>/dev/null || :)
  actual=$(actual_workspace "$name")
  printf 'Instance %s\n  Agent image: %s\n  Service: %s\n' "$name" "$INSTANCE_IMAGE" "${state:-unknown}"
  printf '  Project folder: %s\n  WSL path: %s\n  Container path: /workspace\n' \
    "${INSTANCE_WORKSPACE#"$WORKSPACE_ROOT"/}" "${INSTANCE_WORKSPACE:-<none>}"
  printf '  Mounted path: %s\n  Network profile: %s\n  Startup: manual\n' "${actual:-unavailable}" "${INSTANCE_NETWORK:-offline}"
  show_ui_endpoint "$name"
  [[ -z "${INSTANCE_PREVIEW_PORT:-}" ]] || show_preview_endpoint "$name"
  if [[ -n "$actual" && "$actual" != "$INSTANCE_WORKSPACE" ]]; then
    warn 'The configured project folder differs from the running container mount.'
    printf 'Apply the configured project folder:\n  crowsl restart %s\n' "$name" >&2
  fi
  if [[ "$verbose" == --verbose ]]; then
    printf '\n'
    systemctl --user --no-pager status "$(service_name "$name")" || :
  fi
}

run_pi() {
  local name=$DEFAULT_INSTANCE
  if [[ $# -gt 0 && "$1" != -- && -f "$(instance_file "$1")" ]]; then
    name=$1
    shift
  fi
  [[ "${1:-}" != -- ]] || shift
  [[ $# -gt 0 ]] || fail 'Prompt required'
  service_action start "$name"
  podman exec "crowsl-$name" pi -p "$*" </dev/null
}

