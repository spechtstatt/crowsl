#!/usr/bin/env bash
# Host-side proxy orchestration and explicit per-instance policy activation.
proxy_unit() { printf '%s/systemd/user/crowsl-proxy.service\n' "${XDG_CONFIG_HOME:-$HOME/.config}"; }
proxy_socket() { printf '%s/crowsl/proxy/%s/proxy.sock\n' "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "$1"; }
legacy_proxy_socket() { printf '%s/crowsl-proxy/%s/proxy.sock\n' "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "$1"; }
policy() { CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/policy.py" "$@"; }
profile_info() { CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/profile_info.py" "$@"; }
policy_names() { policy list | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)))'; }

proxy_policy_pending() {
  local name=$1
  ! cmp -s "$STATE_DIR/network/active/$name.json" \
    "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/crowsl/policies/$name.json"
}

proxy_setup() {
  local file temporary changed=no
  file=$(proxy_unit)
  install -d -m 700 "$(dirname "$file")" || return
  temporary=$(mktemp "$(dirname "$file")/.proxy.XXXXXX") || return
  cat > "$temporary" <<UNIT || return
[Unit]
Description=CroWSL domain-filtering Unix socket proxy
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $KIT_DIR/network/proxy.py
Environment=CROWSL_ROOT=$KIT_DIR
Restart=on-failure
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=default.target
UNIT
  if [[ -f "$file" ]] && ! grep -q 'CroWSL domain-filtering Unix socket proxy' "$file"; then
    rm -f "$temporary"
    fail "Unrecognized proxy unit $file; back up and review before replacing"
  fi
  if replace_generated "$temporary" "$file"; then
    changed=yes
    systemctl --user daemon-reload || return
  else
    local status=$?
    [[ "$status" == 1 ]] || return "$status"
  fi
  if ! systemctl --user is-enabled --quiet crowsl-proxy.service; then
    systemctl --user enable crowsl-proxy.service >/dev/null || return
  fi
  if [[ "$changed" == yes ]] && systemctl --user is-active --quiet crowsl-proxy.service; then
    systemctl --user restart crowsl-proxy.service || return
  else
    systemctl --user start crowsl-proxy.service || return
  fi
  systemctl --user is-active --quiet crowsl-proxy.service || fail 'Proxy service failed; inspect journalctl --user -u crowsl-proxy.service'
}

prepare_instance_policy() {
  local name=$1 approve=${2:-no} image args=()
  load_instance "$name"
  [[ "$INSTANCE_NETWORK" != unrestricted ]] || fail 'Unrestricted policy cannot be prepared'
  image=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
  [[ "$approve" != yes ]] || args+=(--approve)
  policy prepare --instance "$name" --image "$image" --preset "$INSTANCE_NETWORK" "${args[@]}"
}

proxy_require() {
  local name=$1 i socket
  load_instance "$name"
  if [[ "$INSTANCE_POLICY_VERSION" == 2 ]]; then
    [[ -f "$STATE_DIR/network/active/$name.json" ]] || prepare_instance_policy "$name" >/dev/null
    socket=$(proxy_socket "$name")
  else
    socket=$(legacy_proxy_socket "$INSTANCE_NETWORK")
  fi
  proxy_setup || return
  # A newly prepared instance needs a listener; do not restart on ordinary starts.
  if [[ ! -S "$socket" ]] || { [[ "$INSTANCE_POLICY_VERSION" == 2 ]] && proxy_policy_pending "$name"; }; then
    systemctl --user restart crowsl-proxy.service || return
  fi
  for i in {1..50}; do
    if [[ -S "$socket" ]]; then
      if [[ "$INSTANCE_POLICY_VERSION" != 2 ]] || ! proxy_policy_pending "$name"; then return 0; fi
    fi
    sleep 0.1
  done
  fail "Proxy socket missing: $socket"
}

network_catalog() {
  local profile=$1
  profile_info describe --preset "$profile" >&2 || return
  CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/inspection.py" profile --preset "$profile"
}
