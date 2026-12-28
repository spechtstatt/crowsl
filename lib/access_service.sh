#!/usr/bin/env bash
# Per-instance access broker helpers. Sourcing this module is side-effect free.

access_service_name() { printf 'crowsl-access.service\n'; }
access_service_socket_dir() {
  printf '%s/crowsl-access/%s\n' "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "$1"
}

access_service_quote_arg() {
  local value=${1//\\/\\\\}
  value=${value//\"/\\\"}
  printf '"%s"' "$value"
}

access_service_enabled() {
  local name=$1
  [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || return 1
  [[ "${INSTANCE_NETWORK:-unrestricted}" != offline && "${INSTANCE_NETWORK:-unrestricted}" != unrestricted ]] || return 1
  python3 -B "$KIT_DIR/network/access_service.py" --root "$STATE_DIR/access" \
    --instance-dir "$INSTANCE_DIR" --runtime "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" \
    --instance "$name" --check-enabled >/dev/null 2>&1
}

access_service_remove_legacy_units() {
  local unit_dir=$1 unit base name changed=no nullglob_was=no
  local -a units=()
  shopt -q nullglob && nullglob_was=yes
  shopt -s nullglob
  units=("$unit_dir"/crowsl-access-*.service)
  [[ "$nullglob_was" == yes ]] || shopt -u nullglob
  for unit in "${units[@]}"; do
    [[ -f "$unit" && ! -L "$unit" ]] || continue
    base=${unit##*/}
    name=${base#crowsl-access-}
    name=${name%.service}
    [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || continue
    grep -Fqx "Description=CroWSL access broker for $name" "$unit" || continue
    grep -Fq -- "--instance-dir" "$unit" || continue
    grep -Fq "$KIT_DIR/network/access_service.py" "$unit" || continue
    systemctl --user stop "crowsl-access-$name.service" >/dev/null 2>&1 ||
      fail "Cannot stop the previous access service for $name; refusing to start the shared service."
    rm -f -- "$unit" || return
    changed=yes
  done
  [[ "$changed" != yes ]] || systemctl --user daemon-reload
}

access_service_unit() {
  local name=$1 unit_dir unit temporary runtime
  [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || fail "Invalid instance name: $name"
  unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  unit="$unit_dir/crowsl-access.service"
  runtime=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
  install -d -m 700 "$unit_dir" || return
  access_service_remove_legacy_units "$unit_dir" || return
  temporary=$(mktemp "$unit_dir/.crowsl-access.XXXXXX") || return
  local service_script service_root service_instances service_workspace_root service_runtime
  service_script=$(access_service_quote_arg "$KIT_DIR/network/access_service.py")
  service_root=$(access_service_quote_arg "$STATE_DIR/access")
  service_instances=$(access_service_quote_arg "$INSTANCE_DIR")
  service_workspace_root=$(access_service_quote_arg "$WORKSPACE_ROOT")
  service_runtime=$(access_service_quote_arg "$runtime")
  {
    printf '[Unit]\nDescription=CroWSL shared access service\n\n[Service]\nType=simple\n'
    printf 'ExecStart=/usr/bin/python3 -B %s --root %s --instance-dir %s --workspace-root %s --runtime %s --all-enabled\n' \
      "$service_script" "$service_root" "$service_instances" "$service_workspace_root" "$service_runtime"
    printf 'Restart=no\nNoNewPrivileges=true\n'
  } > "$temporary" || { rm -f -- "$temporary"; return 1; }
  if ! cmp -s "$temporary" "$unit"; then mv -f -- "$temporary" "$unit" || return; else rm -f -- "$temporary"; fi
}

access_service_wait() {
  local name=$1 socket deadline
  socket="$(access_service_socket_dir "$name")/access.sock"
  deadline=$((SECONDS + 5))
  while (( SECONDS < deadline )); do
    [[ -S "$socket" ]] && return 0
    systemctl --user is-active --quiet "$(access_service_name "$name")" || break
    sleep 0.05
  done
  fail "The access endpoint for $name did not become ready; the instance was not started."
}

access_service_remove() {
  local name=$1
  [[ "$name" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]] || fail "Invalid instance name: $name"
  # The shared service may be handling another instance. The deleted instance's
  # policy is already gone, so its socket rejects requests until service exit.
  return 0
}
