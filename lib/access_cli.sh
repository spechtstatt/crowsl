#!/usr/bin/env bash
# Configuration/inspection only; this experimental CLI starts no service.
access_command() {
  local sub=${1:-} name='' profile='' file=''
  (($# == 0)) || shift
  case "$sub" in
    show)
      (($# <= 1)) || fail 'Usage: crowsl access show [NAME]'
      name=${1:-}; [[ -n "$name" ]] || name=$(choose_instance) || return
      load_instance "$name" || return
      CROWSL_TRUSTED_NETWORK_PROFILE=$INSTANCE_NETWORK CROWSL_ROOT="$KIT_DIR" \
        python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" show "$name" ;;
    configure)
      (($#)) || fail 'Usage: crowsl access configure NAME --file POLICY.json'
      name=$1; shift
      while (($#)); do
        case "$1" in
          --file) (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --file'; file=$2; shift 2 ;;
          -*) fail "Unknown access configure option: $1" ;;
          *) fail 'Usage: crowsl access configure NAME --file POLICY.json' ;;
        esac
      done
      [[ -n "$file" ]] || fail 'Supply --file POLICY.json'
      load_instance "$name" || return
      CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" configure "$name" --file "$file" ;;
    apply)
      (($# == 1)) || fail 'Usage: crowsl access apply NAME'
      name=$1; load_instance "$name" || return
      CROWSL_TRUSTED_NETWORK_PROFILE=$INSTANCE_NETWORK CROWSL_ROOT="$KIT_DIR" \
        python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" apply "$name" ;;
    credential)
      case "${1:-}" in
        list) (($# == 1)) || fail 'Usage: crowsl access credential list'
          CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" credential list ;;
        set) (($# == 2)) || fail 'Usage: crowsl access credential set TARGET'
          CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" credential set "$2" --username "$(ask_value 'Username' '' --username)" --url "$(ask_value 'Exact HTTPS target URL' '' --url)" ;;
        remove) (($# == 2)) || fail 'Usage: crowsl access credential remove TARGET'
          CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" credential remove "$2" ;;
        *) fail 'Usage: crowsl access credential list|set TARGET|remove TARGET' ;;
      esac ;;
    *) fail 'Usage: crowsl access show|configure|apply|credential' ;;
  esac
}
