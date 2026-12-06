#!/usr/bin/env bash
# Functions only: sourcing this module must not mutate runtime state.

windows_normalize() {
  local value=${1//\\//}
  value=${value%/}
  printf '%s\n' "$value"
}

windows_source() {
  local value
  value=$(windows_normalize "$1")
  [[ "$value" =~ ^[A-Za-z]:/ ]] || fail "Expected absolute Windows path: $1"
  [[ "$value" != *$'\n'* && "$value" != *$'\r'* ]] || fail 'Invalid Windows path'
  printf '%s\n' "$value"
}

# Test a proposed Windows folder before changing fstab or the active workspace.
# A scoped read-only drvfs mount works without interop or broad drive automount.
windows_workspace_check() (
  local source=$1 probe mounted=no
  probe=$(mktemp -d /tmp/crowsl-workspace.XXXXXXXX) || return
  trap 'if [[ "$mounted" == yes ]]; then sudo umount "$probe"; fi; rmdir "$probe"' EXIT
  sudo mount -t drvfs -o ro,nosuid,nodev,noexec -- "$source" "$probe" || return
  mounted=yes
  sudo umount "$probe" || return
  mounted=no
)

mounts_show() {
  printf 'Windows workspace root folder: %s\n' "${WINDOWS_WORKSPACE:-not configured}"
  printf 'WSL workspace mount: %s\n' "$WORKSPACE_ROOT"
}

mounts_check() {
  [[ -n "${WINDOWS_WORKSPACE:-}" ]] || fail 'Configure a workspace with crowsl workspace set --path WINDOWS_PATH'
  mountpoint -q "$WORKSPACE_ROOT" || fail "Not mounted: $WORKSPACE_ROOT"
  local fs
  fs=$(findmnt -n -o FSTYPE --mountpoint "$WORKSPACE_ROOT")
  [[ "$fs" == drvfs || "$fs" == 9p ]] || fail "Unexpected mount type: $fs"
  log "PASS workspace mounted ($fs)"
}

mounts_setup() {
  [[ -n "${WINDOWS_WORKSPACE:-}" ]] || fail 'Workspace root not configured'
  sudo -v || return
  sudo install -d -m 755 "$WORKSPACE_ROOT" || return

  local tmp
  tmp=$(mktemp) || return
  if [[ -f /etc/fstab ]]; then
    grep -v ' # crowsl-managed$' /etc/fstab > "$tmp" || :
  fi

  local escaped
  escaped=${WINDOWS_WORKSPACE//\\//}
  escaped=${escaped// /\\040}
  printf '%s %s drvfs metadata,uid=%s,gid=%s 0 0 # crowsl-managed\n' \
    "$escaped" "$WORKSPACE_ROOT" "$(id -u)" "$(id -g)" >> "$tmp"

  sudo install -m 644 "$tmp" /etc/fstab || { rm -f "$tmp"; return 1; }
  rm -f "$tmp"
  sudo systemctl daemon-reload || return

  if mountpoint -q "$WORKSPACE_ROOT"; then
    sudo umount "$WORKSPACE_ROOT" || fail 'Workspace mount busy: stop containers first'
  fi
  notice "Mounting Windows workspace root folder: $WINDOWS_WORKSPACE"
  sudo mount "$WORKSPACE_ROOT" || return
  mounts_check || return
  ensure_podman_mount repair
}

# Do not remount the global root while an instance is active or transitioning.
# Otherwise a service retry could start with its old alias on the new mount.
workspace_require_instances_stopped() {
  local file name state
  for file in "$INSTANCE_DIR"/*.conf; do
    [[ -f "$file" ]] || continue
    name=${file##*/}
    name=${name%.conf}
    state=$(systemctl --user show --property=ActiveState --value "$(service_name "$name")") || return
    case "$state" in
      inactive|failed) ;;
      *) fail 'Stop all instances before changing the Windows workspace root folder.'$'\n  crowsl stop --all' ;;
    esac
  done
}

workspace_set() {
  local path='' keep_aliases=no
  while (($#)); do
    case "$1" in
      --path)
        (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --path'
        [[ -z "$path" ]] || fail 'Supply --path once'
        path=$2; shift 2 ;;
      --keep-aliases) keep_aliases=yes; shift ;;
      *) fail 'Usage: crowsl workspace set [--path WINDOWS_PATH] [--keep-aliases]' ;;
    esac
  done
  if [[ -n "$path" ]]; then
    init_workspace "$path" no "$keep_aliases" || return
  else
    init_workspace '' yes "$keep_aliases" || return
  fi
  mounts_show
}

# A rootless Podman namespace may retain a mount view from before the 9p mount.
# Never migrate while any container is running; migrate affects all rootless containers.

podman_mount_visible() {
  local target=$1
  timeout 20s podman unshare stat -- "$target" >/dev/null 2>&1 || return 1
  # A visible directory alone is insufficient: ensure the 9p/drvfs mount is visible.
  local fs
  fs=$(timeout 20s podman unshare findmnt -n -o FSTYPE --mountpoint "$WORKSPACE_ROOT" 2>/dev/null) || return 1
  [[ "$fs" == 9p || "$fs" == drvfs ]]
}

ensure_podman_mount() {
  local action=${1:-check} target=${2:-$WORKSPACE_ROOT}
  mountpoint -q "$WORKSPACE_ROOT" || fail "Workspace mount missing: $WORKSPACE_ROOT"
  [[ -d "$target" ]] || fail "Workspace path does not exist: $target"
  if podman_mount_visible "$target"; then return 0; fi
  if [[ "$action" != repair ]]; then
    warn "Podman cannot see the workspace mount: $target"
    printf 'Stop the running containers before repairing the mount:\n  crowsl doctor repair podman-namespace\n' >&2
    return 1
  fi
  if [[ -n "$(podman ps -q 2>/dev/null)" ]]; then
    fail "Cannot refresh Podman namespace while containers are running. Stop them first, then execute 'crowsl doctor repair podman-namespace'."
  fi
  notice 'Refreshing stale rootless Podman namespace with podman system migrate...'
  podman system migrate || fail 'Podman namespace migration failed'
  podman_mount_visible "$target" || fail "Workspace still not visible to Podman: $target"
  log 'PASS Podman workspace mount visible'
}

resolve_workspace() {
  local candidate=$1 normalized root path winroot
  [[ "$candidate" != *$'\n'* && "$candidate" != *$'\r'* && "$candidate" != *$'\t'* ]] || fail 'Workspace path contains control characters'
  root=$(realpath -e "$WORKSPACE_ROOT") || fail 'Workspace root not mounted'
  normalized=$(windows_normalize "$candidate")

  if [[ "$normalized" =~ ^[a-zA-Z]:/ ]]; then
    winroot=$(windows_normalize "${WINDOWS_WORKSPACE:-}")
    [[ "${normalized,,}" == "${winroot,,}" || "${normalized,,}" == "${winroot,,}/"* ]] || fail 'Windows path outside configured workspace root'
    candidate=${normalized:${#winroot}}
    candidate=${candidate#/}
  elif [[ "$normalized" == /* ]]; then
    candidate=$normalized
  else
    candidate=$normalized
  fi

  if [[ "$candidate" == /* ]]; then
    path=$(realpath -e -- "$candidate") || fail 'Workspace does not exist'
  else
    path=$(realpath -e -- "$root/$candidate") || fail 'Workspace does not exist'
  fi
  [[ -d "$path" && ( "$path" == "$root" || "$path" == "$root/"* ) ]] || fail 'Workspace escapes configured root'
  printf '%s\n' "$path"
}

# Assign stable numeric identities to normalized Windows roots. The registry is
# deliberately separate from global settings so several former roots can share
# an identity after an explicitly requested move.
workspace_alias_namespace() {
  workspace_root_id "${WINDOWS_WORKSPACE:-}" no lookup
}

workspace_root_id() {
  local root=$1 keep=${2:-no} mode=${3:-ensure} current_root=${4:-${WINDOWS_WORKSPACE:-}}
  local state_dir=${STATE_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/crowsl}
  local registry=$state_dir/workspace-roots.json marker=$state_dir/workspace-roots.initialized
  [[ -n "$root" ]] || fail 'Workspace root not configured'
python3 - "$registry" "$marker" "${root,,}" "$keep" "${current_root,,}" "$mode" <<'PYREGISTRY'
import fcntl, json, ntpath, os, sys, tempfile
path, marker, root, keep, current, mode = sys.argv[1:]
def normalize(value): return ntpath.normcase(ntpath.normpath(value)).replace('\\', '/')
root, current = normalize(root), normalize(current)
def valid_id(value): return type(value) is int and value >= 0
lock = None
if mode != 'lookup':
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    lock = open(path + '.lock', 'a', encoding='utf-8')
    fcntl.flock(lock, fcntl.LOCK_EX)
try:
    with open(path, encoding='utf-8') as stream:
        data = json.load(stream)
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data.get('version') != 1 or
        not valid_id(data.get('next_id')) or
        not isinstance(data.get('roots'), dict) or
        any(not isinstance(k, str) or normalize(k) != k or not valid_id(v) for k, v in data['roots'].items()) or
        (data['roots'] and data['next_id'] <= max(data['roots'].values()))):
        raise ValueError('invalid registry schema')
except FileNotFoundError:
    if os.path.exists(marker):
        print('Error: Workspace root registry is missing after initialization; refusing to reset aliases.', file=sys.stderr)
        sys.exit(1)
    data = {'version': 1, 'next_id': 0, 'roots': {}}
    if mode == 'lookup':
        print('Error: Workspace root registry is not initialized; run workspace setup first.', file=sys.stderr)
        sys.exit(1)
except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
    print(f'Error: Workspace root registry is malformed; preserving it: {exc}', file=sys.stderr)
    sys.exit(1)
roots = data['roots']
if keep == 'yes' and root in roots and current in roots and roots[root] != roots[current]:
    print('Error: --keep-aliases conflicts with the registered identity of this workspace root.', file=sys.stderr)
    sys.exit(1)
if mode == 'validate':
    if root in roots: print(roots[root])
    sys.exit(0)
if root not in roots:
    if mode == 'lookup':
        print('Error: Workspace root is missing from the CroWSL registry; rerun workspace setup.', file=sys.stderr)
        sys.exit(1)
    if keep == 'yes' and current in roots:
        roots[root] = roots[current]
    else:
        roots[root] = data['next_id']
        data['next_id'] += 1
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    marker_fd = os.open(marker, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(marker_fd)
    fd, temporary = tempfile.mkstemp(prefix='.workspace-roots.', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, sort_keys=True)
            stream.write('\n')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)
print(roots[root])
PYREGISTRY
}

# $1 is a resolved instance workspace inside the WSL mount. The alias basename
# must be a single filename and safe in a generated Quadlet Environment value.
workspace_alias_path() {
  local workspace=$1 root namespace relative
  root=$(realpath -e -- "$WORKSPACE_ROOT") || return
  if [[ "$workspace" == "$root" ]]; then
    relative='.'
  elif [[ "$workspace" == "$root/"* ]]; then
    relative=${workspace#"$root/"}
  else
    return 1
  fi
  namespace=$(workspace_alias_namespace) || return
  [[ "$namespace" =~ ^[0-9]+$ ]] || fail 'Invalid workspace root ID in CroWSL registry'
  python3 - "$namespace" "$relative" <<'PYALIAS'
import hashlib
import os
import sys

namespace, relative = sys.argv[1:]
safe = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_."

def encode(component):
    return "".join(chr(byte) if byte in safe else f"+{byte:02X}" for byte in os.fsencode(component))

name = "+root" if relative == "." else "~".join(map(encode, relative.split("/")))
if len(name) > 255:
    name = "+long-" + hashlib.sha256(os.fsencode(relative)).hexdigest()
print(f"/pi/{namespace}/{name}")
PYALIAS
}

workspace_show() {
  local name=${1:-$DEFAULT_INSTANCE}
  mounts_show
  load_instance "$name"
  printf '\nInstance %s\n' "$name"
  printf '  Project path in WSL: %s\n' "${INSTANCE_WORKSPACE:-not selected}"
  printf '  Container path: /workspace\n'
}

workspace_use() {
  local name=$1 selected=$2
  load_instance "$name"
  INSTANCE_WORKSPACE=$(resolve_workspace "$selected")
  save_instance
  write_quadlet "$name"
  log "Workspace updated: $INSTANCE_WORKSPACE"
  printf '\nApply container changes:\n  crowsl restart %s\n' "$name"
}

# Quadlet owns the container lifecycle; no podman run command is constructed here.
