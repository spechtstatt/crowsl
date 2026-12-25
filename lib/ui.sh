#!/usr/bin/env bash
# Browser forwarding has one fixed upstream socket and a loopback-only host listener.
write_ui_unit() {
  local name=$1 port=$2 directory temporary file prepare=''
  if [[ "${INSTANCE_VARIANT:-}" == pi-web ]] && ! pi_web_uses_agegr "${INSTANCE_IMAGE:-}"; then
    prepare=' --prepare-pi-web'
  fi
  directory="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  install -d -m 700 "$directory"
  file="$directory/crowsl-ui-$name.service"
  temporary=$(mktemp "$directory/.ui.XXXXXX")
  cat > "$temporary" <<UNIT
[Unit]
Description=CroWSL local UI for $name
Requires=crowsl-$name.service
After=crowsl-$name.service
PartOf=crowsl-$name.service

[Service]
ExecStart=/usr/bin/python3 $KIT_DIR/network/ui.py --instance $name --port $port$prepare
Restart=on-failure
RestartSec=2
NoNewPrivileges=true
UNIT
  local status
  if replace_generated "$temporary" "$file"; then QUADLET_CHANGED=yes; return 0; else status=$?; fi
  [[ "$status" == 1 ]] || return "$status"
}

show_ui_endpoint() {
  local name=$1 availability=${2:-} state
  load_instance "$name"
  if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then
    state=$(timeout 2s systemctl --user is-active "$(service_name "$name")" 2>/dev/null || :)
    if [[ -z "$availability" ]]; then
      case "$state" in
        active) availability='available while running' ;;
        inactive) availability='inactive' ;;
        failed) availability='failed' ;;
        *) availability='availability unknown' ;;
      esac
    fi
    printf '%s URL: %s (%s)\n' "$(instance_app_label)" "$(instance_ui_url "$name" "$state")" "$availability"
  fi
}

show_preview_endpoint() {
  local name=$1
  load_instance "$name"
  [[ -n "${INSTANCE_PREVIEW_PORT:-}" ]] || return 0
  printf 'Preview URL: %s\n' "$(preview_endpoint_label "$name")"
}

preview_endpoint_label() {
  local name=$1 configured applied running_image
  configured=$(instance_preview_url "$name")
  if [[ "${CROWSL_FAST_OVERVIEW:-0}" == 1 ]]; then
    printf '%s (not checked)' "$configured"
    return
  fi
  if systemctl --user is-active --quiet "crowsl-preview-$name.service" 2>/dev/null; then
    applied=$(preview_service_port "$name" 2>/dev/null || :)
    if [[ ! "$applied" =~ ^[0-9]+$ ]]; then
      printf '%s (configured; current listener port unavailable)' "$configured"
      return
    fi
    running_image=$(podman inspect --format '{{.Image}}' "crowsl-$name" 2>/dev/null || :)
    if [[ -z "$running_image" ]]; then
      printf 'http://127.0.0.1:%s (current listener; running image unknown)' "$applied"
    elif ! image_supports_preview "$running_image"; then
      printf 'http://127.0.0.1:%s (current listener; running image lacks preview relay)' "$applied"
    elif [[ "$applied" == "$INSTANCE_PREVIEW_PORT" ]]; then
      printf '%s (available while the instance runs)' "$configured"
    else
      printf 'http://127.0.0.1:%s (current listener; configured %s pending restart)' "$applied" "$configured"
    fi
  else
    if systemctl --user is-active --quiet "crowsl-$name.service" 2>/dev/null; then
      printf '%s (preview listener is not active)' "$configured"
    elif image_supports_preview "$INSTANCE_IMAGE"; then
      printf '%s (available when the instance runs)' "$configured"
    else
      printf '%s (configured; selected image lacks preview relay)' "$configured"
    fi
  fi
}

# Read only the running service's exact argv. The unit file may already have
# changed after daemon-reload, while this process keeps listening on its old port.
preview_service_port() {
  local name=$1 pid
  pid=$(systemctl --user show --property=MainPID --value "crowsl-preview-$name.service" 2>/dev/null) || return 1
  [[ "$pid" =~ ^[1-9][0-9]*$ && -r "/proc/$pid/cmdline" ]] || return 1
  local -a argv=()
  mapfile -d '' -t argv < "/proc/$pid/cmdline"
  [[ ${#argv[@]} -ge 6 && "${argv[0]##*/}" == python3 &&
     "${argv[1]}" == "$KIT_DIR/network/ui.py" ]] || return 1
  local found_instance=no found_preview=no port=''
  local index
  for ((index=2; index<${#argv[@]}; index++)); do
    case "${argv[index]}" in
      --instance)
        ((index + 1 < ${#argv[@]})) || return 1
        [[ "${argv[index+1]}" == "$name" ]] || return 1
        found_instance=yes; ((index+=1)) ;;
      --preview) found_preview=yes ;;
      --port)
        ((index + 1 < ${#argv[@]})) || return 1
        port=${argv[index+1]}; ((index+=1)) ;;
    esac
  done
  [[ "$found_instance" == yes && "$found_preview" == yes && "$port" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "$port"
}

write_preview_unit() {
  local name=$1 port=$2 directory file temporary status
  directory="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  install -d -m 700 "$directory"
  file="$directory/crowsl-preview-$name.service"
  temporary=$(mktemp "$directory/.preview.XXXXXX")
  cat > "$temporary" <<UNIT
[Unit]
Description=CroWSL preview for $name
Requires=crowsl-$name.service
After=crowsl-$name.service
PartOf=crowsl-$name.service

[Service]
ExecStart=/usr/bin/python3 $KIT_DIR/network/ui.py --instance $name --port $port --preview
Restart=on-failure
RestartSec=2
NoNewPrivileges=true
UNIT
  if replace_generated "$temporary" "$file"; then QUADLET_CHANGED=yes; return 0; else status=$?; fi
  [[ "$status" == 1 ]] || return "$status"
}
