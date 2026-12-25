#!/usr/bin/env bash
# Startup feedback and readiness; callers have already loaded the instance.
wait_instance_ready() {
  local options=()
  [[ -z "${INSTANCE_UI_PORT:-}" ]] || options+=(--port "$INSTANCE_UI_PORT")
  python3 "$KIT_DIR/network/readiness.py" --instance "$1" \
    --variant "${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}" "${options[@]}"
}

finish_instance_start() {
  local name=$1 label result=0 availability='available while running'
  show_preview_endpoint "$name"
  # An explicit shell request must be able to repair login even if the UI is down.
  [[ "${CROWSL_OPENING_SHELL:-no}" != yes ]] || return 0
  case "${INSTANCE_VARIANT:-$(image_variant "$INSTANCE_IMAGE")}" in
    pi|pi-web|paperclip) ensure_agent_setup "$name" || return $? ;;
  esac
  label=$(instance_app_label)
  notice "Waiting for $label."
  wait_instance_ready "$name" || result=$?
  case "$result" in
    0) printf '%s is ready.\n' "$label" ;;
    1)
      printf '%s was not ready after 120 seconds. The instance remains running.\n' "$label"
      availability='available once ready' ;;
    130) return 130 ;;
    *) printf 'Instance %s stopped or failed before %s was ready.\n' "$name" "$label"
       availability='available once ready' ;;
  esac
  if ((result == 0)) && [[ "${INSTANCE_VARIANT:-}" == paperclip ]]; then
    if ! prepare_paperclip "$name"; then
      printf 'The instance remains running, but Paperclip agent preparation is incomplete.\n'
      printf 'For further investigation:\n  crowsl doctor %s\n' "$name"
      return 2
    fi
  fi
  show_ui_endpoint "$name" "$availability"
  if ((result)); then printf 'Run crowsl doctor %s to investigate.\n' "$name"; fi
  return "$result"
}
