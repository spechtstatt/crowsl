#!/usr/bin/env bash
# Configuration/inspection commands only; request-log diagnostics live under doctor.
network_command() {
  local sub=${1:-} name='' profile=''
  (($# == 0)) || shift
  case "$sub" in
    '') log 'Usage: crowsl network show|set|reload|profiles show' ;;
    show)
      (($# <= 1)) || fail 'Usage: crowsl network show [NAME]'
      name=${1:-}; [[ -n "$name" ]] || name=$(choose_instance) || return
      load_instance "$name" || return
      profile_info describe --preset "$INSTANCE_NETWORK" --instance "$name" >&2 || return
      local active=no image=${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}
      if systemctl --user is-active --quiet crowsl-proxy.service; then active=yes; fi
      CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/inspection.py" instance \
        --instance "$name" --image "$image" --preset "$INSTANCE_NETWORK" --active "$active" ;;
    profiles)
      [[ "${1:-}" == show ]] || fail 'Usage: crowsl network profiles show [--profile PROFILE]'
      shift
      if (($#)); then
        [[ $# == 2 && "$1" == --profile && -n "$2" && "$2" != --* ]] || fail 'Usage: crowsl network profiles show [--profile PROFILE]'
        profile=$2
      fi
      [[ -n "$profile" ]] || profile=$(choose_network) || return
      network_catalog "$profile" ;;
    set)
      while (($#)); do
        case "$1" in
          --profile)
            (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --profile'
            [[ -z "$profile" ]] || fail 'Supply --profile once'
            profile=$2; shift 2 ;;
          -*) fail "Unknown network set option: $1" ;;
          *) [[ -z "$name" ]] || fail 'Supply one instance'; name=$1; shift ;;
        esac
      done
      [[ -n "$name" ]] || name=$(choose_instance) || return
      [[ -n "$profile" ]] || profile=$(choose_network) || return
      network_set "$name" "$profile" ;;
    reload) network_reload "$@" ;;
    *) fail 'Usage: crowsl network show|set|reload|profiles show (request logs: crowsl doctor network)' ;;
  esac
}
