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
  if replace_generated "$temporary" "$file"; then return 0; else status=$?; fi
  [[ "$status" == 1 ]] || return "$status"
}

show_ui_endpoint() {
  local name=$1 availability=${2:-'available while running'}
  load_instance "$name"
  if [[ -n "${INSTANCE_UI_PORT:-}" ]]; then
    printf '%s URL: %s (%s)\n' "$(instance_app_label)" "$(instance_ui_url "$name")" "$availability"
  fi
}
