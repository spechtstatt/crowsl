#!/usr/bin/env bash
# Image lifecycle. Sourcing defines functions only.
resolve_image() {
  case "$1" in
    pi) printf '%s\n' "$DEFAULT_IMAGE" ;;
    pi-web) printf 'localhost/crowsl-pi-web:0.21.0-agegr\n' ;;
    paperclip) printf 'localhost/crowsl-paperclip:2026.1106.0\n' ;;
    *) printf '%s\n' "$1" ;;
  esac
}

pi_web_uses_agegr() {
  local image=$1 backend
  [[ "$image" != "$(resolve_image pi-web)" ]] || return 0
  backend=$(podman image inspect --format '{{ index .Labels "io.crowsl.pi-web" }}' "$image" 2>/dev/null) || return 1
  [[ "$backend" == agegr ]]
}

image_supports_workspace_alias() {
  local version
  version=$(podman image inspect --format '{{ index .Labels "io.crowsl.workspace-alias" }}' "$1" 2>/dev/null) || return 1
  [[ "$version" == 2 ]]
}

validate_image() {
  local tag
  tag=$(resolve_image "$1")
  if [[ "$tag" == localhost/* ]] && ! podman image exists "$tag"; then
    fail "Image not built: $tag. Execute 'crowsl image build --image $1'."
  fi
}

# Creation may offer a build, but only for variants with a bundled recipe.
prepare_image() {
  local variant=$1 tag
  tag=$(resolve_image "$variant")
  case "$variant" in
    pi|pi-web|paperclip)
      if ! podman image exists "$tag"; then
        if image_import_cache "$variant"; then return; fi
        if [[ "${ASSUME_YES:-no}" == yes ]] ||
           [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 2 ]]; then
          notice "Agent image is missing: $tag"
          notice 'Building it requires downloads.'
          confirm_action "Build the $variant image now?" yes || return
          image_build "$variant" || return
        fi
      elif ! image_supports_preview "$tag"; then
          if [[ "${ASSUME_YES:-no}" == yes ]] ||
             [[ "${NON_INTERACTIVE:-no}" != yes && -t 0 && -t 2 ]]; then
            notice "The $variant image does not include the current preview relay."
            confirm_action "Rebuild the $variant image now?" yes || return
            image_build "$variant" reconcile || return
          else
            fail "The $variant image needs the preview relay. Run 'crowsl image build --image $variant' before creating an instance."
          fi
      fi ;;
  esac
  validate_image "$variant"
}

image_supports_preview() {
  local label
  label=$(podman image inspect --format '{{ index .Labels "io.crowsl.preview" }}' "$1" 2>/dev/null) || return 1
  [[ "$label" == socket-v1 ]]
}

image_variant() {
  case "$1" in
    "$DEFAULT_IMAGE"|localhost/crowsl-pi:base|localhost/pi-agent:base) printf 'pi' ;;
    localhost/crowsl-pi-web:*|localhost/pi-pi-web:latest) printf 'pi-web' ;;
    localhost/crowsl-paperclip:*|localhost/pi-paperclip:latest) printf 'paperclip' ;;
    *) printf '%s' "$1" ;;
  esac
}

# Human-readable instance summary; the persisted image ID remains authoritative.
instance_image_label() {
  local label=${INSTANCE_VARIANT:-}
  [[ -n "$label" ]] || label=$(image_variant "$INSTANCE_IMAGE")
  if [[ "$label" == sha256:* ]]; then label=${label:0:19};
  elif ((${#label} > 24)); then label="${label:0:21}..."; fi
  printf '%s' "$label"
}

instance_app_label() {
  case "$(instance_image_label)" in
    paperclip) printf 'Paperclip' ;;
    pi-web) printf 'Pi WebUI' ;;
    pi) printf 'Pi Terminal' ;;
    *) printf 'Instance' ;;
  esac
}

image_lock() {
  local directory=${STATE_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/crowsl}
  mkdir -p -m 700 -- "$directory" || fail "Cannot create image lock directory: $directory"
  exec 9>"$directory/.images.lock" || fail "Cannot open image lifecycle lock: $directory/.images.lock"
  flock -x 9 || fail 'Cannot acquire image lifecycle lock'
}

image_build_command() {
  local image=''
  while (($#)); do
    case "$1" in
      --image)
        (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail 'Missing value for --image'
        [[ -z "$image" ]] || fail 'Supply --image once'
        image=$2; shift 2 ;;
      *) fail 'Usage: crowsl image build [--image VARIANT]' ;;
    esac
  done
  [[ -n "$image" ]] || image=$(choose_image) || return
  image_build "$image"
}

# Effective build settings are part of the recipe identity, not just the tag.
image_recipe() {
  local variant=$1
  python3 -B "$KIT_DIR/lib/image_recipe.py" --root "$KIT_DIR" --variant "$variant" \
    --pi-version "${PI_VERSION:-1.5.2}" --pi-base "$DEFAULT_IMAGE" \
    --uid "$(id -u)" --gid "$(id -g)" --arch "$(uname -m)"
}

image_cache_settings() {
  local -a defaults=()
  if [[ -r /etc/crowsl-image-cache.conf ]]; then
    mapfile -t defaults < /etc/crowsl-image-cache.conf
  fi
  cache_source=${IMAGE_CACHE_DIRECTORY-${defaults[0]:-}}
  cache_populate=${POPULATE_IMAGE_CACHE-${defaults[1]:-yes}}
  if [[ -n "$cache_source" ]]; then
    cache_source=$(windows_source "$cache_source") || return
    [[ "$cache_source" =~ ^[A-Za-z]:/.+ ]] || fail 'The image cache must be a folder below a Windows drive root'
  fi
}

# Keep the Windows mount local to each cache operation and outside all containers.
image_cache() (
  local operation=$1 variant=$2 image=$3 key=$4 mount_dir archive checksum expected mounted=no previous_id=''
  local staging=''
  local -a privilege=(sudo)
  local options=ro
  [[ "${NON_INTERACTIVE:-no}" != yes ]] || privilege+=(-n)
  [[ "$operation" != save ]] || options=rw
  mount_dir=$(mktemp -d /tmp/crowsl-image-cache.XXXXXXXX) || return
  trap 'if [[ -n "$staging" ]]; then
          rm -f -- "$staging/image.tar"
          rmdir -- "$staging"
        fi
        if [[ "$mounted" == yes ]] && ! "${privilege[@]}" umount -- "$mount_dir"; then
          warn "Could not unmount image cache at $mount_dir"
        else
          rmdir -- "$mount_dir"
        fi' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  "${privilege[@]}" mount -t drvfs -o "$options,nosuid,nodev,noexec,uid=$(id -u),gid=$(id -g)" -- "$cache_source" "$mount_dir" 2>/dev/null || return
  mounted=yes

  if [[ "$operation" == load ]]; then
    previous_id=$(podman image inspect --format '{{.Id}}' "$image" 2>/dev/null) || previous_id=''
    for archive in "$mount_dir"/crowsl-"$variant"-v2-"$key"-*.tar; do
      [[ -f "$archive" && ! -L "$archive" ]] || continue
      expected=${archive##*-}
      expected=${expected%.tar}
      [[ "$expected" =~ ^[a-f0-9]{64}$ ]] || continue
      notice "Verifying cached $variant image..."
      checksum=$(sha256sum < "$archive") || continue
      [[ "${checksum%% *}" == "$expected" ]] || continue
      # The rootless Podman namespace may not see this temporary drvfs mount.
      # Let the host shell open it and pass an already-open stream instead.
      notice "Loading cached $variant image..."
      if podman load < "$archive" &&
          [[ "$(podman image inspect --format '{{ index .Labels "io.crowsl.cache-recipe" }}' "$image")" == "$key" ]] &&
          [[ "$(podman image inspect --format '{{ index .Labels "io.crowsl.recipe" }}' "$image")" == "$key" ]]; then
        return 0
      fi
      if [[ -n "$previous_id" ]]; then
        podman tag "$previous_id" "$image" || return
      elif podman image exists "$image"; then
        podman untag "$image" "$image" || return
      fi
    done
    return 1
  fi
  [[ "$operation" == save ]] || return 1

  staging=$(mktemp -d "$mount_dir/.crowsl-$variant.XXXXXXXX") || return
  # Redirect from the host shell for the same mount-namespace reason as load.
  podman save --format docker-archive "$image" > "$staging/image.tar" &&
    checksum=$(sha256sum < "$staging/image.tar") &&
    mv -fT -- "$staging/image.tar" "$mount_dir/crowsl-$variant-v2-$key-${checksum%% *}.tar"
)

# Load a matching portable image before building dependencies. Cache contents are
# trusted executable code; the checksum detects corruption, not malicious authors.
image_import_cache() (
  local variant=$1 image key cache_source='' cache_populate
  image_cache_settings || fail 'Invalid image cache settings'
  [[ -n "$cache_source" ]] || return 1
  notice "Checking Windows image cache for $variant..."
  image=$(resolve_image "$variant")
  key=$(image_recipe "$variant") || return
  image_lock
  if image_cache load "$variant" "$image" "$key"; then
    notice "Imported agent image $image from the Windows cache."
    return 0
  fi
  return 1
)

# Recipe identity is portable across stores and includes the Pi base recipe for
# browser variants, so a finished child can be imported without a local base.
image_ensure() {
  local variant=$1 tag expected actual
  tag=$(resolve_image "$variant")
  expected=$(image_recipe "$variant") || return
  actual=$(podman image inspect --format '{{ index .Labels "io.crowsl.recipe" }}' "$tag" 2>/dev/null) || actual=''
  if [[ "$actual" != "$expected" ]]; then
    image_build "$variant" reconcile || return
  fi
}

image_build() (
  local variant=${1:-pi} image ca recipe
  local cache_source='' cache_populate
  case "$variant" in pi|pi-web|paperclip) ;; *) fail "Unknown image variant: $variant" ;; esac
  image=$(resolve_image "$variant")
  image_cache_settings || fail 'Invalid image cache settings'
  recipe=$(image_recipe "$variant") || fail 'Cannot identify image recipe'
  if [[ -n "$cache_source" ]] && { [[ "${2:-}" == reconcile ]] || ! podman image exists "$image"; }; then
    if image_import_cache "$variant"; then return; fi
  fi
  ca=/etc/ssl/certs/ca-certificates.crt
  [[ -r "$ca" ]] || fail 'Linux CA bundle missing; initialize certificate trust first'
  if [[ "$variant" == pi-web || "$variant" == paperclip ]]; then
    image_ensure pi || fail "Pi base build failed; $variant build aborted"
  fi
  image_lock
  if [[ "$variant" == paperclip ]]; then
    warn 'Paperclip is experimental. Application and adapter execution still need live validation.'
  fi
  notice "Building agent image $image..."
  podman build --label "io.crowsl.recipe=$recipe" --label "io.crowsl.cache-recipe=$recipe" --secret "id=host_ca,src=$ca" --build-arg "PI_BASE=$DEFAULT_IMAGE" \
    --build-arg "PI_VERSION=${PI_VERSION:-1.5.2}" \
    --build-arg "USER_UID=$(id -u)" --build-arg "USER_GID=$(id -g)" -t "$image" \
    -f "$KIT_DIR/images/$variant/Containerfile" "$KIT_DIR/images" || fail "Image build failed: $image"
  notice "Built agent image $image."
  if [[ -n "$cache_source" && "$cache_populate" == yes ]]; then
    image_cache save "$variant" "$image" "$recipe" || warn "Could not save the $variant image to the Windows cache."
  fi
)

installed_images() {
  if [[ ${CROWSL_FAST_OVERVIEW:-0} == 1 ]]; then
    printf "use 'crowsl image list' to inspect"
    return
  fi
  local variant found=()
  for variant in pi pi-web paperclip; do
    if timeout 3s podman image exists "$(resolve_image "$variant")" 2>/dev/null; then found+=("$variant"); fi
  done
  if (( ${#found[@]} )); then printf '%s' "${found[*]}"; else printf none; fi
}

image_prune() (
  local dry=no arg candidates containers image ref id file variant
  local -A retained=()
  for arg in "$@"; do
    case "$arg" in --dry-run) dry=yes ;; *) fail 'Usage: crowsl image prune [--dry-run]' ;; esac
  done
  if [[ "$dry" != yes && "${ASSUME_YES:-no}" != yes ]]; then
    printf 'Preview the obsolete images eligible for removal:\n  crowsl image prune --dry-run\n' >&2
    confirm_action 'Remove obsolete CroWSL images?' || return
  fi
  image_lock
  candidates=$(podman images --no-trunc --filter label=io.crowsl.managed=true --format '{{.ID}}') || fail 'Cannot inventory owned images'
  containers=$(podman ps --all --no-trunc --format '{{.ImageID}}') || fail 'Cannot inventory container image references'
  while IFS= read -r id; do [[ -z "$id" ]] || retained[${id#sha256:}]=1; done <<< "$containers"
  # Retain current named versions, plus every configured instance (even stopped/uncreated).
  for variant in pi pi-web paperclip; do
    ref=$(resolve_image "$variant")
    if id=$(podman image inspect --format '{{.Id}}' "$ref" 2>/dev/null); then retained[${id#sha256:}]=1; fi
  done
  if [[ -d "$INSTANCE_DIR" ]]; then
    for file in "$INSTANCE_DIR"/*.conf; do
      [[ -f "$file" ]] || continue
      ref=$(INSTANCE_IMAGE=''; source "$file"; printf '%s' "$INSTANCE_IMAGE") || fail "Cannot inspect config: $file"
      [[ -n "$ref" ]] || continue
      id=$(podman image inspect --format '{{.Id}}' "$ref" 2>/dev/null) || fail "Cannot resolve configured image '$ref' in $file; pruning aborted"
      [[ -n "$id" ]] || fail "Empty image ID for config: $file"
      retained[${id#sha256:}]=1
    done
  fi
  while IFS= read -r image; do
    [[ -n "$image" ]] || continue
    [[ -z ${retained[${image#sha256:}]:-} ]] || { notice "Preserve referenced image $image"; continue; }
    [[ "$image" =~ ^(sha256:)?[a-f0-9]{12,64}$ ]] || fail 'Unexpected image identifier from Podman'
    if [[ "$dry" == yes ]]; then printf 'Would remove owned image %s\n' "$image";
    else podman image rm -- "$image" || fail "Could not remove image $image (references may have changed)"; fi
  done <<< "$candidates"
)
