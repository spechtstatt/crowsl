#!/usr/bin/env bash
# Explicit setup and local provenance checks for the isolated Git worker image.
# Sourcing defines functions only.
access_worker_image_record() {
  printf '%s/access-worker-image-id' "${STATE_DIR:?CroWSL state directory is unavailable}"
}

access_worker_state_directory() {
  local info owner mode
  [[ -n ${STATE_DIR:-} ]] || fail 'CroWSL state directory is unavailable'
  mkdir -p -m 700 -- "$STATE_DIR" || fail "Cannot create state directory: $STATE_DIR"
  [[ -d "$STATE_DIR" && ! -L "$STATE_DIR" ]] || fail 'CroWSL state directory is unsafe'
  info=$(stat -c '%u %a' -- "$STATE_DIR") || fail 'Cannot inspect CroWSL state directory'
  read -r owner mode <<< "$info"
  [[ "$owner" == "$(id -u)" && "$mode" =~ ^[0-7]+$ ]] || fail 'CroWSL state directory is not user-owned'
  (( (8#$mode & 077) == 0 )) || fail 'CroWSL state directory must be private to the current user'
}

access_worker_check_dependencies() {
  local bwrap=${1:-/usr/bin/bwrap} prlimit=${2:-/usr/bin/prlimit} missing=()
  [[ -x "$bwrap" ]] || missing+=("bubblewrap (/usr/bin/bwrap): sudo apt-get install bubblewrap")
  [[ -x "$prlimit" ]] || missing+=("prlimit (/usr/bin/prlimit): sudo apt-get install util-linux")
  ((${#missing[@]} == 0)) ||
    fail "Missing access worker dependencies: ${missing[*]}. Install them, then rerun crowsl access setup."
}

access_worker_recorded_id() {
  local path info owner mode value
  path=$(access_worker_image_record) || return
  [[ -e "$path" || -L "$path" ]] || return 1
  [[ -f "$path" && ! -L "$path" ]] || fail 'Access worker image provenance record is unsafe'
  info=$(stat -c '%u %a' -- "$path") || fail 'Cannot inspect access worker image provenance record'
  read -r owner mode <<< "$info"
  [[ "$owner" == "$(id -u)" && "$mode" == 600 ]] || fail 'Access worker image provenance record is not private to the current user'
  IFS= read -r value < "$path" || fail 'Access worker image provenance record is invalid'
  [[ "$value" =~ ^[a-f0-9]{64}$ ]] || fail 'Access worker image provenance record is invalid'
  printf '%s\n' "$value"
}

# Print the installed image ID only when the fixed local tag still resolves to
# the ID recorded by an explicit `crowsl access setup` run.
access_worker_image_id() {
  local recorded actual image=localhost/crowsl-access-worker:0.1.0
  access_worker_state_directory || return
  recorded=$(access_worker_recorded_id) || fail 'Access worker image is not installed; run crowsl access setup'
  actual=$(podman image inspect --format '{{.Id}}' "$image" 2>/dev/null) || actual=''
  actual=${actual#sha256:}
  [[ "$actual" =~ ^[a-f0-9]{64}$ && "$actual" == "$recorded" ]] ||
    fail 'Access worker image does not match its setup record; run crowsl access setup'
  printf 'sha256:%s\n' "$recorded"
}

access_worker_image_setup() (
  local context ca path previous actual staging image=localhost/crowsl-access-worker:0.1.0
  [[ $# == 0 ]] || fail 'Usage: crowsl access setup'
  access_worker_check_dependencies || return
  access_worker_state_directory || return
  context="$KIT_DIR/images/access-worker"
  [[ -d "$context" && ! -L "$context" ]] || fail 'Access worker image source is unavailable'
  [[ -f "$context/Containerfile" && ! -L "$context/Containerfile" &&
     -f "$context/worker.py" && ! -L "$context/worker.py" ]] || fail 'Access worker image source is incomplete or unsafe'
  ca=/etc/ssl/certs/ca-certificates.crt
  [[ -r "$ca" ]] || fail 'Linux CA bundle missing; initialize certificate trust first'

  image_lock || return
  path=$(access_worker_image_record) || return
  if [[ -e "$path" || -L "$path" ]]; then
    previous=$(access_worker_recorded_id) || return
  else
    previous=''
    if podman image exists "$image"; then
      fail 'An unrecorded access worker image already uses the reserved tag; refusing to overwrite it'
    fi
  fi
  if podman image exists "$image"; then
    actual=$(podman image inspect --format '{{.Id}}' "$image" 2>/dev/null) || actual=''
    actual=${actual#sha256:}
    [[ -n "$previous" && "$actual" == "$previous" ]] ||
      fail 'Access worker image tag changed outside setup; refusing to overwrite it'
  fi

  notice 'Building the isolated access worker image...'
  podman build --secret "id=host_ca,src=$ca" -t "$image" \
    -f "$context/Containerfile" "$context" || fail 'Access worker image build failed'
  actual=$(podman image inspect --format '{{.Id}}' "$image" 2>/dev/null) ||
    fail 'Cannot verify the built access worker image'
  actual=${actual#sha256:}
  [[ "$actual" =~ ^[a-f0-9]{64}$ ]] || fail 'Podman returned an invalid access worker image ID'
  umask 077
  staging=$(mktemp "$STATE_DIR/.access-worker-image-id.XXXXXXXX") || fail 'Cannot record access worker image identity'
  if ! printf '%s\n' "$actual" > "$staging" || ! chmod 600 -- "$staging" || ! mv -fT -- "$staging" "$path"; then
    rm -f -- "$staging"
    fail 'Cannot record access worker image identity'
  fi
  notice "Access worker image is ready ($actual)."
)
