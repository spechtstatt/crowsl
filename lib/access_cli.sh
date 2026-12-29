#!/usr/bin/env bash
# Explicit, instance-scoped access policy and credential commands.

_access_python() {
  CROWSL_ROOT="$KIT_DIR" python3 "$KIT_DIR/network/access_cli.py" --root "$STATE_DIR/access" "$@"
}

_access_policy_file() {
  local destination=$1 instance=$2 target=$3 url=$4 tool=$5 fetch=$6 push=$7
  python3 - "$destination" "$instance" "$target" "$url" "$tool" "$fetch" "$push" <<'PY'
import json
import sys
path, instance, target, url, tool, fetch, push = sys.argv[1:]
operations = {}
if tool == "git":
    for operation, enabled in (("git.fetch", fetch), ("git.push", push)):
        if enabled == "yes":
            operations[operation] = [target]
else:
    operations["rest.request"] = [target]
document = {"version": 2, "instance": instance, "enabled": True,
            "targets": {target: url}, "operations": operations}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(document, stream, ensure_ascii=True, indent=2)
    stream.write("\n")
PY
}

_access_disabled_policy_file() {
  local destination=$1 instance=$2
  python3 - "$destination" "$instance" <<'PY'
import json
import sys
path, instance = sys.argv[1:]
document = {"version": 2, "instance": instance, "enabled": False,
            "targets": {}, "operations": {}}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(document, stream, ensure_ascii=True, indent=2)
    stream.write("\n")
PY
}

_access_configure() {
  local name=${1:-} target='' url='' tool=git fetch=no push=no temp='' option configured_file confirm_result
  (($#)) || fail 'Usage: crowsl access configure NAME [--tool git|rest] [--target NAME --url HTTPS_URL] [--fetch|--no-fetch] [--push|--no-push]'
  shift
  [[ -n "$name" && "$name" != -* ]] || fail 'Usage: crowsl access configure NAME [options]'
  while (($#)); do
    case "$1" in
      --target|--url|--tool)
        option=$1; (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail "Missing value for $option"
        case "$option" in --target) target=$2;; --url) url=$2;; --tool) tool=$2;; esac
        shift 2 ;;
      --fetch) fetch=yes; shift ;;
      --no-fetch) fetch=no; shift ;;
      --push) push=yes; shift ;;
      --no-push) push=no; shift ;;
      -*) fail "Unknown access configure option: $1" ;;
      *) fail 'Usage: crowsl access configure NAME [options]' ;;
    esac
  done
  load_instance "$name" || return
  [[ "$INSTANCE_NETWORK" != offline && "$INSTANCE_NETWORK" != unrestricted ]] ||
    fail "Access grants require an online restricted network profile; $name uses $INSTANCE_NETWORK. Run 'crowsl network set $name' first."
  if can_prompt; then
    [[ -n "$target" ]] || target=$(ask_value 'Target name' 'origin' --target)
    [[ -n "$url" ]] || url=$(ask_value 'Exact HTTPS target URL' '' --url)
    if [[ "$tool" == git && "$fetch" == no && "$push" == no ]]; then
      printf 'Grant operations for %s:\n  1) Fetch only\n  2) Fetch and push\n  3) Push only\n' "$target" >&2
      case "$(select_choice 'Git access' 'fetch' 'fetch-and-push' 'push')" in
        fetch) fetch=yes ;;
        fetch-and-push) fetch=yes; push=yes ;;
        push) push=yes ;;
      esac
    fi
  else
    [[ -n "$target" ]] || fail 'Missing target name. Supply --target.'
    [[ -n "$url" ]] || fail 'Missing HTTPS URL. Supply --url.'
  fi
  [[ "$tool" == git || "$tool" == rest ]] || fail 'Tool must be git or rest.'
  if [[ "$tool" == rest ]]; then
    [[ "$fetch" == no && "$push" == no ]] || fail 'REST access cannot be combined with Git operation flags.'
  else
    [[ "$fetch" == yes || "$push" == yes ]] || fail 'Grant at least one Git operation.'
  fi
  configured_file="$STATE_DIR/access/configured/$name.json"
  if [[ -e "$configured_file" || -L "$configured_file" ]]; then
    if confirm_action "Replace all saved access grants for $name with the target and operations shown above?" no; then
      :
    else
      confirm_result=$?
      ((confirm_result == 1)) || return "$confirm_result"
      notice "Kept the saved access grants for $name unchanged."
      return 0
    fi
  fi
  umask 077
  temp=$(mktemp "$STATE_DIR/.access-policy.XXXXXX") || fail 'Could not create temporary access policy file'
  _access_policy_file "$temp" "$name" "$target" "$url" "$tool" "$fetch" "$push" || { rm -f -- "$temp"; return 1; }
  local result=0
  _access_python configure "$name" --file "$temp" || result=$?
  rm -f -- "$temp"
  ((result == 0)) || return "$result"
  printf "Apply these saved grants explicitly with: crowsl access apply %s\n\n" "$name"
}

_access_grant() {
  local name=${1:-} target='' url='' tool=git fetch=no push=no option options=()
  (($#)) || fail 'Usage: crowsl access grant NAME [--tool git|rest] --target TARGET --url HTTPS_URL [--fetch] [--push]'
  shift
  [[ -n "$name" && "$name" != -* ]] || fail 'Usage: crowsl access grant NAME [--tool git|rest] --target TARGET --url HTTPS_URL [--fetch] [--push]'
  while (($#)); do
    case "$1" in
      --target|--url|--tool)
        option=$1; (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail "Missing value for $option"
        case "$option" in --target) target=$2;; --url) url=$2;; --tool) tool=$2;; esac
        shift 2 ;;
      --fetch) fetch=yes; shift ;;
      --push) push=yes; shift ;;
      -*) fail "Unknown access grant option: $1" ;;
      *) fail 'Usage: crowsl access grant NAME --target TARGET --url HTTPS_URL [--fetch] [--push]' ;;
    esac
  done
  [[ -n "$target" ]] || fail 'Missing target name. Supply --target.'
  [[ -n "$url" ]] || fail 'Missing HTTPS repository URL. Supply --url.'
  [[ "$tool" == git || "$tool" == rest ]] || fail 'Tool must be git or rest.'
  if [[ "$tool" == rest ]]; then
    [[ "$fetch" == no && "$push" == no ]] || fail 'REST access cannot be combined with Git operation flags.'
    options+=(--rest)
  else
    [[ "$fetch" == yes || "$push" == yes ]] || fail 'Grant at least one Git operation with --fetch or --push.'
    [[ "$fetch" != yes ]] || options+=(--fetch)
    [[ "$push" != yes ]] || options+=(--push)
  fi
  load_instance "$name" || return
  [[ "$INSTANCE_NETWORK" != offline && "$INSTANCE_NETWORK" != unrestricted ]] ||
    fail "Access grants require an online restricted network profile; $name uses $INSTANCE_NETWORK. Run 'crowsl network set $name' first."
  _access_python grant "$name" --target "$target" --url "$url" "${options[@]}" || return
  printf "Apply these saved grants explicitly with: crowsl access apply %s\n\n" "$name"
}

access_command() {
  local sub=${1:-} name='' target='' url='' username=''
  (($# == 0)) || shift
  case "$sub" in
    show)
      (($# <= 1)) || fail 'Usage: crowsl access show [NAME]'
      name=${1:-}; [[ -n "$name" ]] || name=$(choose_instance) || return
      load_instance "$name" || return
      CROWSL_TRUSTED_NETWORK_PROFILE=$INSTANCE_NETWORK _access_python show "$name" ;;
    configure) _access_configure "$@" ;;
    grant) _access_grant "$@" ;;
    disable)
      (($# == 1)) || fail 'Usage: crowsl access disable NAME'
      name=$1; load_instance "$name" || return
      [[ "$INSTANCE_NETWORK" != unrestricted ]] ||
        fail "Access grants cannot be disabled for unrestricted instances."
      umask 077
      local temp result=0
      temp=$(mktemp "${TMPDIR:-/tmp}/crowsl-access-policy.XXXXXX") || fail 'Could not create temporary access policy file'
      _access_disabled_policy_file "$temp" "$name" || { rm -f -- "$temp"; return 1; }
      _access_python configure "$name" --file "$temp" || result=$?
      rm -f -- "$temp"
      ((result == 0)) || return "$result"
      CROWSL_TRUSTED_NETWORK_PROFILE=$INSTANCE_NETWORK _access_python apply "$name" || return
      printf "Access grants for %s are disabled and applied.\n" "$name"
      printf 'Requests to its existing access endpoint are denied immediately.\n'
      printf 'If the instance is running, restart it to remove the endpoint mount:\n  crowsl restart %s\n\n' "$name"
      ;;
    apply)
      (($# == 1)) || fail 'Usage: crowsl access apply NAME'
      name=$1; load_instance "$name" || return
      [[ "$INSTANCE_NETWORK" != offline && "$INSTANCE_NETWORK" != unrestricted ]] ||
        fail "Access grants cannot be applied for $INSTANCE_NETWORK instances."
      CROWSL_TRUSTED_NETWORK_PROFILE=$INSTANCE_NETWORK _access_python apply "$name" || return
      if systemctl --user is-active --quiet "$(access_service_name "$name")" &&
         [[ ! -S "$(access_service_socket_dir "$name")/access.sock" ]]; then
        systemctl --user restart "$(access_service_name "$name")" ||
          fail 'Access grants were applied, but the shared access service could not be refreshed.'
      fi
      if systemctl --user is-active --quiet "$(service_name "$name")"; then
        if [[ "${ASSUME_YES:-no}" == yes ]] || can_prompt; then
          if confirm_action "Access grants are applied. Restart instance $name now to mount its dedicated access endpoint?" no; then
            service_action restart "$name"
          else
            printf 'Access grants are applied. Restart instance %s to make the applied endpoint available:\n  crowsl restart %s\n\n' "$name" "$name"
          fi
        else
          printf 'Access grants are applied. Restart instance %s to make the applied endpoint available:\n  crowsl restart %s\n\n' "$name" "$name"
        fi
      else
        printf 'The endpoint will be attached when instance %s next starts.\n\n' "$name"
      fi
      ;;
    credential)
      case "${1:-}" in
        list)
          (($# == 1)) || fail 'Usage: crowsl access credential list'
          _access_python credential list ;;
        set)
          (($# >= 2)) || fail 'Usage: crowsl access credential set TARGET [--url HTTPS_URL] [--username USERNAME]'
          target=$2; shift 2
          while (($#)); do
            case "$1" in
              --url) (($# >= 2)) && [[ -n "$2" ]] || fail 'Missing value for --url'; url=$2; shift 2 ;;
              --username) (($# >= 2)) && [[ -n "$2" ]] || fail 'Missing value for --username'; username=$2; shift 2 ;;
              -*) fail "Unknown credential option: $1" ;;
              *) fail 'Usage: crowsl access credential set TARGET [--url HTTPS_URL] [--username USERNAME]' ;;
            esac
          done
          [[ -n "$url" ]] || url=$(ask_value 'Exact HTTPS repository URL' '' --url)
          [[ -n "$username" ]] || username=$(ask_value 'Username' '' --username)
          _access_python credential set "$target" --url "$url" --username "$username" ;;
        remove)
          (($# == 2)) || fail 'Usage: crowsl access credential remove TARGET'
          _access_python credential remove "$2" ;;
        *) fail 'Usage: crowsl access credential list|set TARGET|remove TARGET' ;;
      esac ;;
    *) fail 'Usage: crowsl access configure|grant|show|apply|disable|credential' ;;
  esac
}
