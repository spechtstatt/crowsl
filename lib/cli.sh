#!/usr/bin/env bash
# Functions only: sourcing this module must not mutate runtime state.

agent_overview() {
  local distro count
  distro=$(. /etc/os-release 2>/dev/null; printf '%s' "${PRETTY_NAME:-Linux}")
  printf 'CroWSL %s\n\n' "$(kit_version)"
  printf 'WSL distribution: %s\n' "${WSL_DISTRO_NAME:-unknown}"
  printf 'Linux environment: %s\n' "$distro"
  printf 'Podman: %s\n\n' "$(podman --version 2>/dev/null || printf 'unavailable')"
  printf 'Windows workspace root folder: %s\n' "${WINDOWS_WORKSPACE:-not configured}"
  printf 'Built images: %s\n' "$(installed_images)"
  if [[ -d "$INSTANCE_DIR" ]]; then
    count=$(find "$INSTANCE_DIR" -maxdepth 1 -name '*.conf' -type f 2>/dev/null | wc -l)
  else
    count=0
  fi
  if (( count > 0 )); then
    printf '\nInstances\n'
    list_instances
  else
    printf 'Instances: none\n'
  fi

}

# Migrations are deliberately small, cumulative and idempotent.
# System-managed files live in /opt/crowsl; user data stays in ~/.config/crowsl.

main() {
  local command=${1:-overview} sub name arg terminal=no
  (($# == 0)) || shift
  for arg in "$@"; do
    if [[ "$arg" == --help || "$arg" == -h ]]; then usage; return; fi
  done
  case "$command" in
    create|configure|start|stop|restart|delete|shell|upgrade) require_rootless ;;
    network) if [[ "${1:-list}" == set || "${1:-list}" == reload ]]; then require_rootless; fi ;;
    image) if [[ "${1:-list}" == build || "${1:-list}" == prune ]]; then require_rootless; fi ;;
    access) if [[ "${1:-}" == setup ]]; then require_rootless; fi ;;
  esac
  case "$command" in
    help|-h|--help) usage ;;
    overview) (($# == 0)) || fail 'Unexpected overview arguments'; agent_overview ;;
    list) (($# == 0)) || fail 'Usage: crowsl list'; list_instances ;;
    version) (($# == 0)) || fail 'Usage: crowsl version'; kit_version ;;
    crow) crowsl_crow "$@" ;;
    upgrade) crowsl_upgrade "$@" ;;
    workspace)
      sub=${1:-list}; (($# == 0)) || shift
      case "$sub" in
        list) (($# == 0)) || fail 'Usage: crowsl workspace list'; mounts_show ;;
        set) workspace_set "$@" ;;
        *) fail 'Usage: crowsl workspace list|set [--path WINDOWS_PATH] [--keep-aliases]' ;;
      esac ;;
    create|configure)
      name=${1:-}
      if [[ -z "$name" || "$name" == --* ]]; then
        if [[ "$command" == create ]]; then
          name=$(ask_value 'Instance name' '' 'the first argument')
        else
          name=$(choose_instance)
        fi
      else shift; fi
      configure_instance "$command" "$name" "$@" || return
      if [[ "$command" == create ]]; then
        local start=${INSTANCE_CREATE_START:-ask}
        printf '\n'
        if [[ "$start" == ask ]] && can_prompt; then
          if read_confirmation "Start instance $name now?" yes no; then start=yes; else start=no; fi
        fi
        if [[ "$start" == yes ]]; then
          service_action start "$name" || return
          printf '\n'
        fi
      elif [[ "$command" == configure && "${QUADLET_CHANGED:-no}" == yes ]]; then
        printf '\nApply container changes:\n  crowsl restart %s\n' "$name"
      fi ;;
    shell)
      name=''
      while (($#)); do
        case "$1" in
          -t|--terminal) terminal=yes ;;
          -*) fail "Unknown shell option: $1" ;;
          *) [[ -z "$name" ]] || fail 'Supply one instance'; name=$1 ;;
        esac; shift
      done
      [[ -n "$name" ]] || name=$(choose_instance shell)
      CROWSL_OPENING_SHELL=yes service_action start "$name" || return
      if [[ "$terminal" == yes ]]; then
        exec podman exec -it -w /workspace "crowsl-$name" bash
      fi
      exec podman exec -it -w /workspace "crowsl-$name" pi ;;
    start|stop|restart|delete|status)
      (($# <= 1)) || fail "Usage: crowsl $command [NAME]"
      name=${1:-}
      if [[ "$name" == --all && "$command" != delete && "$command" != status ]]; then manage_services "$command" --all; return; fi
      [[ "$name" != -* ]] || fail "Unknown option: $name"
      [[ -n "$name" ]] || name=$(choose_instance "$command")
      case "$command" in
        start|stop|restart) manage_services "$command" "$name" ;;
        delete) delete_instance "$name" ;;
        status) status "$name" ;;
      esac ;;
    network) network_command "$@" ;;
    access) access_command "$@" ;;
    doctor) doctor_command "$@" ;;
    image)
      sub=${1:-list}; (($# == 0)) || shift
      case "$sub" in
        list)
          (($# == 0)) || fail 'Usage: crowsl image list'
          local variant tag
          for variant in pi pi-web paperclip; do
            tag=$(resolve_image "$variant")
            printf '%-12s %-40s ' "$variant" "$tag"
            if command -v podman >/dev/null && podman image exists "$tag"; then log built;
            else log not-built; fi
          done ;;
        build) image_build_command "$@" ;;
        prune) image_prune "$@" ;;
        *) fail 'Usage: crowsl image list|build|prune' ;;
      esac ;;
    template)
      [[ "${1:-}" == clean ]] || fail 'Usage: crowsl template clean [--dry-run] [--remove-corporate-trust]'
      shift; crowsl_template_clean "$@" ;;
    *) fail "Unknown command: $command (run 'crowsl help')" ;;
  esac
}
