#!/usr/bin/env bash
# Shared, credential-free Git identity onboarding helpers.
# Source after common.sh; definitions only, no state changes while sourcing.

shared_identity_latest_author() {
  local project=${1:-} name email
  [[ -n "$project" && -d "$project/.git" || -f "$project/.git" ]] || return 1
  name=$(git -C "$project" log -1 --format=%an 2>/dev/null) || return 1
  email=$(git -C "$project" log -1 --format=%ae 2>/dev/null) || return 1
  [[ -n "$name" && -n "$email" ]] || return 1
  printf '%s\n%s\n' "$name" "$email"
}

shared_identity_write() {
  local directory=${STATE_DIR:?}/shared target=${STATE_DIR:?}/shared/.gitconfig tmp name=$1 email=$2
  [[ -n "$name" && -n "$email" ]] || return 1
  [[ "$name" != *$'\n'* && "$name" != *$'\r'* && "$email" != *$'\n'* && "$email" != *$'\r'* ]] || return 1
  # Do not let a shared-directory symlink expose unrelated host files.
  [[ ! -L "$directory" ]] || return 1
  mkdir -p -m 700 -- "$directory" || return
  [[ ! -e "$target" && ! -L "$target" ]] || return 1
  tmp=$(mktemp "$directory/.gitconfig.XXXXXX") || return
  chmod 600 "$tmp" || { rm -f -- "$tmp"; return 1; }
  # Git performs value quoting; never interpolate arbitrary identity into config syntax.
  if ! git config --file "$tmp" user.name "$name" || ! git config --file "$tmp" user.email "$email"; then
    rm -f -- "$tmp"; return 1
  fi
  # Linking is atomic and never replaces an existing file or symlink.
  if ! ln -- "$tmp" "$target"; then rm -f -- "$tmp"; return 1; fi
  rm -f -- "$tmp"
}

shared_identity_onboard() {
  local project=${1:-} suggestion='' suggested_name='' suggested_email='' status name email
  local target=${STATE_DIR:?}/shared/.gitconfig
  [[ ! -e "$target" && ! -L "$target" ]] || return 0
  can_prompt && [[ -t 1 ]] || return 0

  if suggestion=$(shared_identity_latest_author "$project"); then
    suggested_name=${suggestion%%$'\n'*}
    suggested_email=${suggestion#*$'\n'}
    notice 'Git identity is shared with every CroWSL instance. No credentials are shared.'
    printf '\nLatest commit author suggestion (not applied unless you confirm):\n  Name: %s\n  Email: %s\n\n' "$suggested_name" "$suggested_email" >&2
    if read_confirmation 'Use this Git identity?' no; then
      shared_identity_write "$suggested_name" "$suggested_email" && log "Saved shared Git identity to $target"
      return
    else
      status=$?
      [[ "$status" == 1 ]] || return "$status"
    fi
  else
    notice 'Git identity can be shared with every CroWSL instance. No credentials are shared.'
  fi

  printf '\n' >&2
  if read_confirmation 'Set a custom shared Git identity?' no; then :
  else
    status=$?
    [[ "$status" == 1 ]] && return 0
    return "$status"
  fi
  name=$(ask_value 'Git author name' '' 'Git identity') || return
  email=$(ask_value 'Git author email' '' 'Git identity') || return
  [[ -n "$name" && -n "$email" ]] || { warn 'Git identity was not saved; name and email are required.'; return 0; }
  if shared_identity_write "$name" "$email"; then
    log "Saved shared Git identity to $target"
  else
    warn "Could not save shared Git identity; existing files were preserved."
    return 1
  fi
}
