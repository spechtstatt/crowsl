#!/usr/bin/env bash
# Sourced through /etc/profile.d/crowsl.sh by interactive Bash login shells.
# A subshell keeps login-shell variables and options untouched. Never load user config.
(
  case $- in *i*) ;; *) exit 0 ;; esac
  [ -t 1 ] && [ -n "${BASH_VERSION:-}" ] || exit 0
  crowsl_root=$(dirname -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")")
  [ -r "$crowsl_root/VERSION" ] || exit 0
  IFS= read -r crowsl_version < "$crowsl_root/VERSION" || exit 0
  printf '\nCroWSL %s\n\n' "$crowsl_version"
  if command -v python3 >/dev/null 2>&1 && [ -r "$crowsl_root/lib/upgrade_state.py" ]; then
    if ! python3 -B "$crowsl_root/lib/upgrade_state.py" banner --root "$crowsl_root" \
      --state "${XDG_CONFIG_HOME:-$HOME/.config}/crowsl" 2>/dev/null; then
      printf '%s\n\n' 'Upgrade status unavailable; run crowsl upgrade to investigate.'
      printf '  %-21s %s\n\n' 'crowsl help' 'Show all commands'
    fi
  else
    printf '  %-21s %s\n\n' 'crowsl help' 'Show all commands'
  fi
  # Distribution adapters own OS-specific state; no user configuration or probes.
  if command -v python3 >/dev/null 2>&1; then
    python3 -B "$crowsl_root/provisioning/distributions/ubuntu.py" 2>/dev/null || :
  fi
)
