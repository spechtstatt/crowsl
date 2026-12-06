#!/usr/bin/env bash
# Interactive setup choices; source without changing host or runtime state.

init_choose_name() {
  local name=${1:-} choice file
  while :; do
    if [[ -z "$name" ]]; then
      name=$(ask_value "Instance name (e.g. 'dev' or 'myproject')" '' --instance) || return
    fi
    if ! file=$(instance_file "$name"); then
      name=''
      continue
    fi
    if [[ ! -f "$file" ]]; then
      printf '%s\n' "$name"
      return
    fi
    notice "Instance '$name' already exists. Continue preserves its settings and data."
    printf '\n' >&2
    IFS= read -r -e -p '(C)ontinue / (N)ew name / (E)xit [c/n/E]: ' choice </dev/tty || return
    printf '\n' >&2
    case "${choice,,}" in
      c|continue) printf '%s\n' "$name"; return ;;
      n|new) name='' ;;
      ''|e|exit) notice 'Setup cancelled. Existing instance preserved.'; return 130 ;;
      *) notice 'Please enter c, n or e' ;;
    esac
  done
}

init_workspace() {
  local value=${1:-${WINDOWS_WORKSPACE:-}} selected prompted=no path_option=--workspace
  local keep_aliases=${3:-no} root_id previous_root=${WINDOWS_WORKSPACE:-}
  if [[ "${2:-no}" == yes ]]; then value=''; path_option=--path; fi
  [[ -n "$value" ]] || prompted=yes
  while :; do
    if [[ -z "$value" ]]; then
      value=$(ask_value "Windows workspace root folder (e.g. 'D:\Projects')" "${WINDOWS_WORKSPACE:-}" "$path_option") || return
    fi
    if selected=$(windows_source "$value") && {
      [[ "$selected" == "${WINDOWS_WORKSPACE:-}" ]] && mountpoint -q "$WORKSPACE_ROOT" ||
        windows_workspace_check "$selected"
    }; then
      break
    fi
    [[ "$prompted" == yes ]] || fail "Cannot use Windows workspace: $value"
    warn 'Cannot access that workspace folder. Check the path and permissions, then try again.'
    value=''
  done
  if [[ "${WINDOWS_WORKSPACE:-}" != "$selected" ]]; then
    if [[ -n "${WINDOWS_WORKSPACE:-}" ]]; then workspace_require_instances_stopped || return; fi
    if [[ "$keep_aliases" != yes ]]; then
      if [[ -n "${WINDOWS_WORKSPACE:-}" ]]; then
        warn 'Changing the Windows workspace root folder uses its registered alias identity.'
        notice 'For a move of the same projects, use crowsl workspace set --keep-aliases.'
      fi
    fi
    # Upgrade legacy settings safely: give the existing root its first ID
    # before assigning a changed root, so a requested move can inherit it.
    if [[ -n "$previous_root" ]]; then
      workspace_root_id "$previous_root" no ensure "$previous_root" >/dev/null || return
    fi
    workspace_root_id "$selected" "$keep_aliases" validate "$previous_root" >/dev/null || return
    WINDOWS_WORKSPACE=$selected
    if ! mounts_setup; then
      WINDOWS_WORKSPACE=$previous_root
      return 1
    fi
    root_id=$(workspace_root_id "$selected" "$keep_aliases" ensure "$previous_root") || return
    WORKSPACE_ALIAS_NAMESPACE=$root_id
    save_global || return
  elif ! mountpoint -q "$WORKSPACE_ROOT"; then
    mounts_setup || return
    root_id=$(workspace_root_id "$selected" no ensure "$previous_root") || return
    WORKSPACE_ALIAS_NAMESPACE=$root_id
    save_global || return
  else
    mounts_check
    root_id=$(workspace_root_id "$selected" no ensure "$previous_root") || return
  fi
}

init_project() {
  local value=${1:-} resolved prompted=no
  [[ -n "$value" ]] || prompted=yes
  while :; do
    if [[ -z "$value" ]]; then
      printf "\nEnter a project folder inside '%s', or . to share the whole folder.\n" "$WINDOWS_WORKSPACE" >&2
      value=$(ask_value "Project folder (e.g. 'Project A')" '.' --project) || return
    fi
    if resolved=$(resolve_workspace "$value"); then
      printf '%s\n' "$resolved"
      return
    fi
    [[ "$prompted" == yes ]] || return 1
    notice 'Choose an existing project folder inside the workspace root.'
    value=''
  done
}

# Keep onboarding output useful for terminal and browser images alike.
init_finish() {
  local name=$1 start=${2:-ask} result
  printf '\nSetup complete for instance %s.\n\n' "$name"
  printf '  Start instance:    crowsl start %s\n' "$name"
  printf '  Stop instance:     crowsl stop %s\n' "$name"
  printf '  Open the Pi shell: crowsl shell %s\n' "$name"
  if [[ "$start" == ask ]]; then
    if [[ ! -t 1 ]] || ! can_prompt; then return 0; fi
    if read_confirmation "Start instance $name now?" yes; then start=yes
    else
      result=$?
      [[ "$result" == 1 ]] || return "$result"
    fi
  fi
  if [[ "$start" == yes ]]; then service_action start "$name"; fi
}
