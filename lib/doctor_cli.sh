#!/usr/bin/env bash
# Doctor routes read-only health/log diagnostics separately from explicit repair.
doctor_command() {
  local name=''
  case "${1:-}" in
    deep)
      shift
      python3 "$KIT_DIR/diagnostics/deep.py" --root "$KIT_DIR" \
        --workspace-root "$WORKSPACE_ROOT" --pi-image "$DEFAULT_IMAGE" "$@" ;;
    security)
      shift; (($# <= 1)) || fail 'Usage: crowsl doctor security [NAME]'
      name=${1:-}; [[ -n "$name" ]] || name=$(choose_instance) || return
      security_check "$name" ;;
    network) shift; doctor_network "$@" ;;
    repair)
      shift
      [[ "$*" == podman-namespace ]] || fail 'Usage: crowsl doctor repair podman-namespace'
      require_rootless
      ensure_podman_mount repair ;;
    *)
      (($# <= 1)) || fail 'Usage: crowsl doctor [NAME]'
      name=${1:-}
      [[ "$name" != -* ]] || fail "Unknown doctor option: $name"
      if [[ -z "$name" && -n "$(all_instances)" ]]; then name=$(choose_instance) || return; fi
      [[ -z "$name" ]] || load_instance "$name" || return
      doctor_health "$name" ;;
  esac
}

doctor_network() {
  local name='' decision='' args=()
  while (($#)); do
    case "$1" in
      --blocked|--allowed)
        [[ -z "$decision" ]] || fail 'Choose only one of --blocked / --allowed'
        if [[ "$1" == --blocked ]]; then decision=DENY; else decision=ALLOW; fi
        args+=(--decision "$decision"); shift ;;
      --json) args+=(--json); shift ;;
      -f|--follow) args+=(--follow); shift ;;
      --limit)
        (($# >= 2)) && [[ "$2" =~ ^[0-9]+$ ]] && ((10#$2 >= 1 && 10#$2 <= 10000)) || fail '--limit must be between 1 and 10000'
        args+=(--limit "$2"); shift 2 ;;
      -*) fail "Unknown doctor network option: $1" ;;
      *) [[ -z "$name" ]] || fail 'Supply one instance'; name=$1; shift ;;
    esac
  done
  [[ -n "$name" ]] || name=$(choose_instance) || return
  load_instance "$name" || return
  python3 "$KIT_DIR/network/logs.py" --instance "$name" "${args[@]}"
}
