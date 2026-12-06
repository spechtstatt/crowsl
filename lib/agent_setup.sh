#!/usr/bin/env bash
# Pi setup is separate from application readiness and never makes model requests.
check_agent_setup() {
  python3 "$KIT_DIR/network/agent_setup.py" check --instance "$1"
}

prepare_paperclip() {
  python3 "$KIT_DIR/network/agent_setup.py" prepare-paperclip --instance "$1"
}

offer_pi_shell() {
  local name=$1
  # --yes must not implicitly attach a terminal, nor override --non-interactive.
  [[ -t 1 && "${ASSUME_YES:-no}" != yes ]] && can_prompt || return 1
  printf '\n%s\n%s\n' \
    'In the Pi shell, use /login to sign in and /model to select a model.' \
    'Exit the Pi shell when finished.'
  read_confirmation 'Open the Pi shell now?' yes || return 1
  # Return here after Pi exits; do not recursively invoke crowsl shell/start.
  podman exec -it -w /workspace "crowsl-$name" pi || :
}

ensure_agent_setup() {
  local name=$1 result=0
  check_agent_setup "$name" || result=$?
  if ((result == 0)); then
    printf 'Agent credentials available (provider access not verified).\n'
    return 0
  fi
  printf '\n'
  case "$result" in
    3) printf 'No agent provider credentials found.\n' ;;
    4) printf 'Agent credentials available, but no Pi provider/model is selected.\n' ;;
    *) printf 'Could not inspect Pi provider configuration; authentication status is unknown.\n' ;;
  esac
  if [[ "$result" == 3 || "$result" == 4 ]] && offer_pi_shell "$name"; then
    printf 'Checking agent credentials and model...\n'
    result=0
    check_agent_setup "$name" || result=$?
    if ((result == 0)); then
      printf 'Agent credentials available (provider access not verified).\n'
      return 0
    fi
    case "$result" in
      3) printf 'No agent provider credentials found.\n' ;;
      4) printf 'No Pi provider/model is selected.\n' ;;
      *) printf 'Could not inspect Pi provider configuration; authentication status is unknown.\n' ;;
    esac
  fi
  printf 'The instance remains running, but agent setup is incomplete.\n\n'
  printf 'To open the Pi shell:\n  crowsl shell %s\n\n' "$name"
  printf 'For further investigation:\n  crowsl doctor %s\n' "$name"
  return "$result"
}
