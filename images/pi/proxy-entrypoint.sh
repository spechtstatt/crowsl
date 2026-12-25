#!/usr/bin/env bash
# One supervisor owns the restricted egress relay, optional UI relay and app.
set -euo pipefail
name=${1:?Missing instance/profile identifier}
[[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] || exit 2
shift
[[ ${1:-} != -- ]] || shift
# Pi's standard XDG Git configuration directory lives in its persistent volume.
if [[ ${HOME:-} == /home/node && -d /home/node/.pi ]]; then
  mkdir -p -- /home/node/.pi/git
fi
# Register the image-bundled Pi extension without replacing existing agent state.
# HOME may be customized by applications such as Paperclip.
if [[ -d /run/crowsl-shared && -n ${HOME:-} ]]; then
  extension_dir=$HOME/.pi/agent/extensions
  extension_target=/usr/local/lib/crowsl/crowsl-shared-instructions.mjs
  extension_link=$extension_dir/crowsl-shared-instructions.js
  if [[ -f "$extension_target" && ! -e "$extension_link" && ! -L "$extension_link" ]]; then
    if ! mkdir -p -- "$extension_dir" || ! ln -s -- "$extension_target" "$extension_link"; then
      echo 'Warning: could not register shared Pi instructions; existing agent state was preserved.' >&2
    fi
  elif [[ -e "$extension_link" || -L "$extension_link" ]] && [[ $(readlink -- "$extension_link" 2>/dev/null || :) != "$extension_target" ]]; then
    echo 'Warning: existing Pi extension blocks shared instruction registration; it was preserved.' >&2
  fi
fi
# The canonical mount stays /workspace. Only images receiving the optional
# /pi/<numeric>/<encoded> alias from CroWSL create it before launching an app.
if [[ -n ${CROWSL_WORKSPACE_ALIAS:-} ]]; then
  encoded_component='([a-zA-Z0-9_.-]|\+[0-9A-F]{2})+'
  if [[ ! "$CROWSL_WORKSPACE_ALIAS" =~ ^/pi/[0-9]+/(\+root|\+long-[0-9a-f]{64}|${encoded_component}(~${encoded_component})*)$ ||
        "${CROWSL_WORKSPACE_ALIAS##*/}" == . || "${CROWSL_WORKSPACE_ALIAS##*/}" == .. || ! -d /workspace ]]; then
    echo 'ERROR: invalid CroWSL workspace alias or missing /workspace' >&2
    exit 2
  fi
  for directory in /pi "${CROWSL_WORKSPACE_ALIAS%/*}"; do
    mkdir -m 700 -- "$directory" 2>/dev/null || :
    if [[ -L "$directory" || ! -d "$directory" || ! -O "$directory" || $(stat -c %a -- "$directory") != 700 ]]; then
      echo "ERROR: workspace alias directory is not private: $directory" >&2
      exit 2
    fi
  done
  if [[ ! -L "$CROWSL_WORKSPACE_ALIAS" || $(readlink -- "$CROWSL_WORKSPACE_ALIAS") != /workspace ]]; then
    ln -sT -- /workspace "$CROWSL_WORKSPACE_ALIAS" || exit 2
  fi
fi
children=()
ui_socket=''
preview_socket=''
cleanup() {
  local child
  trap - EXIT TERM INT
  for child in "${children[@]}"; do kill -- "-$child" 2>/dev/null || :; done
  for child in "${children[@]}"; do wait "$child" 2>/dev/null || :; done
  if [[ -n "$ui_socket" ]]; then
    rm -f -- "$ui_socket" && printf 'CroWSL UI %s: shutdown cleared relay socket\n' "$name" >&2
  fi
  if [[ -n "$preview_socket" ]]; then
    rm -f -- "$preview_socket" && printf 'CroWSL preview %s: shutdown cleared relay socket\n' "$name" >&2
  fi
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
if [[ ${CROWSL_PROXY_ENABLED:-1} == 1 ]]; then
  socket=/run/crowsl-proxy/proxy.sock
  [[ -S "$socket" ]] || { echo 'ERROR: instance proxy socket missing' >&2; exit 1; }
  setsid socat TCP-LISTEN:3128,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:"$socket" &
  children+=("$!")
  export HTTP_PROXY=http://127.0.0.1:3128 HTTPS_PROXY=http://127.0.0.1:3128
  export http_proxy=$HTTP_PROXY https_proxy=$HTTPS_PROXY
else
  unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
fi
export NO_PROXY=localhost,127.0.0.1,::1 no_proxy=localhost,127.0.0.1,::1
if [[ -n ${CROWSL_UI_PORT:-} ]]; then
  case "$CROWSL_UI_PORT" in 8732|3100) ;; *) echo 'ERROR: unsupported UI application port' >&2; exit 2 ;; esac
  [[ -d /run/crowsl-ui && -w /run/crowsl-ui ]] || { echo 'ERROR: dedicated UI directory missing' >&2; exit 1; }
  ui_socket=/run/crowsl-ui/ui.sock
  [[ ! -e "$ui_socket" || -S "$ui_socket" ]] || exit 1
  if [[ -S "$ui_socket" ]]; then printf 'CroWSL UI %s: replacing stale relay socket\n' "$name" >&2; fi
  rm -f -- "$ui_socket"
  umask 077
  setsid socat UNIX-LISTEN:"$ui_socket",mode=0600,fork TCP:127.0.0.1:"$CROWSL_UI_PORT" &
  children+=("$!")
  printf 'CroWSL UI %s: starting relay socket\n' "$name" >&2
fi
if [[ ${CROWSL_PREVIEW_ENABLED:-0} == 1 ]]; then
  [[ -d /run/crowsl-preview && -w /run/crowsl-preview ]] || { echo 'ERROR: dedicated preview directory missing' >&2; exit 1; }
  preview_socket=/run/crowsl-preview/preview.sock
  [[ ! -e "$preview_socket" || -S "$preview_socket" ]] || exit 1
  if [[ -S "$preview_socket" ]]; then printf 'CroWSL preview %s: replacing stale relay socket\n' "$name" >&2; fi
  rm -f -- "$preview_socket"
  umask 077
  setsid socat UNIX-LISTEN:"$preview_socket",mode=0600,fork TCP:127.0.0.1:4173 &
  children+=("$!")
  printf 'CroWSL preview %s: forwarding container loopback port 4173\n' "$name" >&2
fi
if (( $# )); then
  setsid "$@" &
  children+=("$!")
fi
(( ${#children[@]} )) || { echo 'ERROR: neither proxy nor application requested' >&2; exit 2; }
# Any child exiting stops the complete instance; never leave a half-running app.
set +e
wait -n "${children[@]}"
result=$?
exit "$result"
