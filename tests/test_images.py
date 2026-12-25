import os
import fcntl
import hashlib
import time
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ImageTests(unittest.TestCase):
    def shell(self, body, env=None):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        return subprocess.run(['bash', '-c', f'''set -euo pipefail
fail() {{ echo "$*" >&2; exit 1; }}
notice() {{ :; }}
DEFAULT_IMAGE=localhost/crowsl-pi:0.2.0-pi1.5.2
KIT_DIR={ROOT}
IMAGE_CACHE_DIRECTORY=${{IMAGE_CACHE_DIRECTORY-}}
INSTANCE_DIR=${{TEST_INSTANCE_DIR:-/nonexistent}}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/images.sh"
{body}
'''], env=dict(os.environ, STATE_DIR=state.name, **(env or {})), text=True, capture_output=True)

    def test_prepare_missing_variants_requires_explicit_scripted_approval(self):
        for variant in ('pi', 'pi-web', 'paperclip'):
            for flags, approved in (({}, False), ({'NON_INTERACTIVE': 'yes'}, False),
                                    ({'ASSUME_YES': 'yes', 'NON_INTERACTIVE': 'yes'}, True)):
                with self.subTest(variant=variant, flags=flags):
                    result = self.shell(f'''podman() {{
  if [[ "$*" == *'image inspect'* ]]; then echo socket-v1; return 0; fi
  [[ -f "$STATE_DIR/built" ]]
}}
image_build() {{ echo "BUILD $1"; touch "$STATE_DIR/built"; }}
prepare_image {variant}
prepare_image {variant}
''', flags)
                    self.assertEqual(result.returncode == 0, approved, result.stderr)
                    self.assertEqual(result.stdout.count('BUILD '), int(approved))
                    if not approved:
                        self.assertIn(f'crowsl image build --image {variant}', result.stderr)

    def test_prepare_never_builds_existing_or_custom_images(self):
        for image, exists in (('pi', True), ('localhost/custom:test', False),
                              ('localhost/crowsl-paperclip:old', False), ('registry.example/custom:v1', False)):
            with self.subTest(image=image, exists=exists):
                result = self.shell(f'''podman() {{
  if [[ "$*" == *'image inspect'* ]]; then echo socket-v1; return 0; fi
  return {0 if exists else 1}
}}
image_build() {{ echo unexpected-build; }}
prepare_image {image}
''', {'ASSUME_YES': 'yes'})
                self.assertNotIn('unexpected-build', result.stdout)
                self.assertEqual(result.returncode == 0, exists or not image.startswith('localhost/'))

    def test_prepare_failed_build_cannot_continue_even_in_conditional(self):
        result = self.shell('''podman() { return 1; }
image_build() { return 19; }
if prepare_image pi; then echo unexpected-continuation; else exit $?; fi
''', {'ASSUME_YES': 'yes'})
        self.assertEqual(result.returncode, 19)
        self.assertNotIn('unexpected-continuation', result.stdout)

    def test_pinned_variants_and_context_build_secret(self):
        result = self.shell('podman() { printf "%s\\n" "$*"; }; image_build paperclip')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--secret id=host_ca,src=/etc/ssl/certs/ca-certificates.crt', result.stdout)
        self.assertIn('localhost/crowsl-paperclip:2026.1106.0', result.stdout)
        self.assertIn('--build-arg USER_UID=' + str(os.getuid()), result.stdout)
        self.assertTrue(result.stdout.strip().endswith('/images'))
        for variant in ('pi', 'pi-web', 'paperclip'):
            text = (ROOT / 'images' / variant / 'Containerfile').read_text()
            self.assertNotIn('COPY host-ca', text)
            self.assertNotIn('@latest', text)
            self.assertIn('io.crowsl.managed="true"', text)
        pi_recipe = (ROOT / 'images/pi/Containerfile').read_text()
        self.assertIn('RUN --mount=type=secret,id=host_ca,required=true,mode=0444', pi_recipe)
        self.assertIn("s|http://deb.debian.org|https://deb.debian.org|g", pi_recipe)
        self.assertIn("s|http://security.debian.org|https://security.debian.org|g", pi_recipe)
        self.assertEqual(pi_recipe.count('Acquire::https::CAInfo=/run/secrets/host_ca'), 2)
        self.assertNotIn('Acquire::https::Verify-Peer=false', pi_recipe)
        self.assertNotIn('Acquire::https::Verify-Host=false', pi_recipe)
        self.assertNotEqual(self.shell('image_build ../escape').returncode, 0)

    def test_failed_build_never_reports_ready_even_in_conditional(self):
        for variant in ('pi', 'pi-web', 'paperclip'):
            with self.subTest(variant=variant):
                result = self.shell(f'''notice() {{ echo "$*"; }}
podman() {{ echo "BUILD $*"; return 19; }}
if image_build {variant}; then exit 0; else exit 1; fi
''')
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn('Image ready:', result.stdout)
                if variant != 'pi':
                    self.assertEqual(result.stdout.count('BUILD '), 1)

    def test_failed_lock_never_starts_build_in_conditional(self):
        for setup in (
            'flock() { return 1; }',
            'mkdir "$STATE_DIR/.images.lock"',
            'STATE_DIR=/dev/null/not-a-directory',
        ):
            with self.subTest(setup=setup):
                result = self.shell(setup + '''
podman() { echo unexpected-build; }
if image_build pi; then exit 0; else exit 1; fi
''')
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('unexpected-build', result.stdout)

    def test_browser_images_build_base_first_with_shared_arguments(self):
        for browser in ('pi-web', 'paperclip'):
            with self.subTest(browser=browser):
                result = self.shell(f'''podman() {{ printf "%s\\n" "$*"; }}
DEFAULT_IMAGE=localhost/custom-pi:test
PI_VERSION=1.5.2
image_build {browser}
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                if browser == 'paperclip':
                    self.assertIn('Paperclip is experimental', result.stderr)
                else:
                    self.assertNotIn('experimental', result.stderr)
                builds = result.stdout.splitlines()
                self.assertEqual(len(builds), 2)
                for build, variant in zip(builds, ('pi', browser)):
                    self.assertIn(f'/images/{variant}/Containerfile', build)
                    self.assertIn('--build-arg PI_BASE=localhost/custom-pi:test', build)
                    self.assertIn('--build-arg PI_VERSION=1.5.2', build)
                    self.assertIn('--build-arg USER_UID=' + str(os.getuid()), build)
                    self.assertIn('--build-arg USER_GID=' + str(os.getgid()), build)
                    self.assertIn('--secret id=host_ca,src=/etc/ssl/certs/ca-certificates.crt', build)
                self.assertIn('-t localhost/custom-pi:test', builds[0])

    def test_failed_browser_build_stops_after_successful_base(self):
        for browser in ('pi-web', 'paperclip'):
            with self.subTest(browser=browser):
                result = self.shell(f'''notice() {{ echo "$*"; }}
podman() {{
  if [[ "$1 $2" == 'image inspect' ]]; then
    [[ "$*" != *io.crowsl.recipe* ]] || return 1
    printf '%064d\\n' 1
    return 0
  fi
  echo "BUILD $*"; [[ "$*" == *'/images/pi/Containerfile'* ]];
}}
if image_build {browser}; then exit 0; else exit 1; fi
''')
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(result.stdout.count('BUILD '), 2)
                self.assertEqual(result.stdout.count('Built agent image '), 1)
                self.assertIn('Built agent image localhost/crowsl-pi:', result.stdout)

    def test_dependency_reconciliation_uses_portable_child_identity(self):
        result = self.shell(r'''podman() {
  local variant=pi label='' arg
  for arg in "$@"; do
    case "$arg" in
      *crowsl-paperclip:*) variant=paperclip ;;
      *crowsl-pi-web:*) variant=pi-web ;;
      io.crowsl.recipe=*) label=${arg#io.crowsl.recipe=} ;;
    esac
  done
  if [[ "$1 $2" == 'image inspect' ]]; then
    if [[ "$*" == *io.crowsl.recipe* ]]; then cat "$STATE_DIR/$variant.recipe";
    else cat "$STATE_DIR/base-id"; fi
    return
  fi
  [[ "$1" == build ]] || return 1
  printf '%s' "$label" > "$STATE_DIR/$variant.recipe"
  if [[ "$variant" == pi ]]; then printf '%064d' 1 > "$STATE_DIR/base-id"; fi
  echo "BUILD $variant"
}
image_ensure paperclip
image_ensure paperclip
image_ensure pi-web
printf '%064d' 2 > "$STATE_DIR/base-id"
image_ensure paperclip
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['BUILD pi', 'BUILD paperclip',
                                                     'BUILD pi-web'])

    def test_reconciliation_imports_cached_child_over_outdated_local_tag(self):
        result = self.shell(r'''image_recipe() { echo current-recipe; }
image_cache_settings() { cache_source=C:/cache; cache_populate=no; }
image_lock() { :; }
image_cache() { echo "CACHE $1 $2"; }
podman() {
  case "$1 $2" in
    'image inspect') echo outdated-recipe ;;
    'image exists') return 0 ;;
    *) echo "unexpected $*"; return 1 ;;
  esac
}
image_ensure pi-web
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'CACHE load pi-web')

    def test_paperclip_uses_pinned_prebuilt_artifacts_and_pi_runtime(self):
        recipe = (ROOT / 'images/paperclip/Containerfile').read_text()
        self.assertIn('ARG PI_BASE=localhost/crowsl-pi:0.2.0-pi1.5.2', recipe)
        prebuilt, runtime = recipe.rsplit('FROM ${PI_BASE}', 1)
        self.assertIn(
            'FROM ghcr.io/paperclipai/paperclip:2026.1106.0@sha256:'
            'd6584f05cf57a4b26c117eb083725f18c1fe69ddafa7d16c9f8cce83f6fa17da AS paperclip',
            prebuilt)
        self.assertEqual(recipe.count('FROM '), 2)
        for source_build in ('pnpm ', 'cargo ', 'rustup', 'codeload.github.com', 'AS build'):
            self.assertNotIn(source_build, recipe)
        self.assertIn('COPY --chown=node:node --from=paperclip /app /app', runtime)
        self.assertIn('COPY --from=paperclip /opt/paperclip-runner /opt/paperclip-runner', runtime)
        self.assertIn('PAPERCLIP_RUNNER_REMOTE_PROVIDER_PACK_PATH=/opt/paperclip-runner/provider-pack', runtime)
        checks = runtime.split('USER node', 1)[1]
        self.assertIn('test -r server/dist-runtime/index.mjs', checks)
        self.assertIn('test -r /opt/paperclip-runner/provider-pack/provider-pack.json', checks)
        self.assertIn('node --check server/dist-runtime/index.mjs', checks)
        self.assertNotIn('apt-get install', runtime)  # Python is inherited from Pi.
        self.assertIn('chown node:node /paperclip', runtime)
        self.assertIn('HOME=/paperclip PAPERCLIP_HOME=/paperclip', runtime)
        self.assertIn('HOST=127.0.0.1 PORT=3100', runtime)
        self.assertIn('USER node', runtime)
        self.assertIn('COPY --chmod=755 paperclip/start.sh /usr/local/bin/crowsl-paperclip-start', runtime)
        self.assertIn('ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/usr/local/bin/crowsl-paperclip-start"]', runtime)
        self.assertIn('CMD ["node", "/app/server/dist-runtime/index.mjs"]', runtime)
        for redundant in ('groupmod', 'usermod', 'COPY pi/',
                          'NODE_EXTRA_CA_CERTS=', 'NODE_USE_ENV_PROXY=', 'npm install'):
            self.assertNotIn(redundant, runtime)

    def test_all_variants_import_checksum_named_cache_before_building_dependencies(self):
        with tempfile.TemporaryDirectory() as cache:
            data = b'valid docker archive fixture\n'
            checksum = hashlib.sha256(data).hexdigest()
            for variant in ('pi', 'pi-web', 'paperclip'):
                with self.subTest(variant=variant):
                    key = 'a' * 64
                    Path(cache, f'crowsl-{variant}-v2-{key}-{0:064d}.tar').write_bytes(b'corrupt')
                    Path(cache, f'crowsl-{variant}-v2-{key}-{checksum}.tar').write_bytes(data)
                    result = self.shell(r'''windows_source() { printf '%s' "$1"; }
image_recipe() { printf '%s\n' "$CACHE_KEY"; }
sudo() {
  case "$1" in
    mount) echo "MODE $5"; cp "$TEST_CACHE_DIR"/crowsl-"$TEST_VARIANT"-v2-* "${@: -1}"/ ;;
    umount) rm -- "${@: -1}"/*.tar; echo UNMOUNT ;;
    *) return 1 ;;
  esac
}
podman() {
  case "$1 ${2-}" in
    'image exists') return 1 ;;
    'load ')
      [[ $# == 1 ]] || { echo "unexpected load arguments: $*" >&2; return 1; }
      echo "LOAD-STREAM"; cat > "$TEST_LOADED"; return 0 ;;
    'image inspect') printf '%s\n' "$CACHE_KEY" ;;
    *) return 1 ;;
  esac
}
image_build "$TEST_VARIANT"
''', {'IMAGE_CACHE_DIRECTORY': 'C:/image-cache', 'TEST_CACHE_DIR': cache,
      'CACHE_KEY': key, 'TEST_VARIANT': variant,
      'TEST_LOADED': str(Path(cache, 'loaded.tar'))})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count('LOAD-STREAM'), 1)
                    self.assertIn('Imported agent image', result.stderr)
                    self.assertIn(f'Checking Windows image cache for {variant}...', result.stderr)
                    self.assertIn(f'Verifying cached {variant} image...', result.stderr)
                    self.assertIn(f'Loading cached {variant} image...', result.stderr)
                    self.assertIn('MODE ro', result.stdout)
                    self.assertIn('UNMOUNT', result.stdout)
                    self.assertNotIn('BUILD ', result.stdout)
                    self.assertEqual(Path(cache, 'loaded.tar').read_bytes(), data)
                    # In particular, a browser cache hit must not require/build a local Pi base.
                    self.assertNotIn('/images/pi/Containerfile', result.stdout)

    def test_cache_save_uses_read_write_mount_for_each_variant(self):
        with tempfile.TemporaryDirectory() as cache:
            for variant in ('pi', 'pi-web', 'paperclip'):
                with self.subTest(variant=variant):
                    result = self.shell(r'''
sudo() {
  case "$1" in
    mount) echo "MODE $5" ;;
    umount) mv -- "${@: -1}"/*.tar "$TEST_CACHE_DIR"/; echo UNMOUNT ;;
    *) return 1 ;;
  esac
}
podman() {
  case "$1 $2" in
    'save --format')
      [[ "$*" != *'--output'* && "$*" != *'/tmp/crowsl-image-cache.'* ]] || {
        echo "Podman received a host mount path: $*" >&2; return 1;
      }
      printf archive ;;
    *) return 1 ;;
  esac
}
cache_source=C:/image-cache
image_cache save "$TEST_VARIANT" ignored "$(printf '%064d' 1)"
''', {'TEST_CACHE_DIR': cache, 'TEST_VARIANT': variant})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('MODE rw', result.stdout)
                    self.assertIn('UNMOUNT', result.stdout)
                    checksum = hashlib.sha256(b'archive').hexdigest()
                    archive = Path(cache, f'crowsl-{variant}-v2-{"0" * 63}1-{checksum}.tar')
                    self.assertEqual(archive.read_bytes(), b'archive')

    def test_cache_save_failure_cleans_staging_and_does_not_publish_archive(self):
        with tempfile.TemporaryDirectory() as cache:
            result = self.shell(r'''sudo() {
  case "$1" in
    mount) echo MOUNTED ;;
    umount) find "${@: -1}" -mindepth 1 -maxdepth 1 -printf '%f\n' > "$TEST_CACHE_DIR/unmounted-files" ;;
    *) return 1 ;;
  esac
}
podman() {
  [[ "$1 $2" == 'save --format' ]] || return 1
  [[ "$*" != *'--output'* && "$*" != *'/tmp/crowsl-image-cache.'* ]] || return 2
  printf partial
  return 7
}
cache_source=C:/image-cache
if image_cache save pi ignored "$(printf '%064d' 1)"; then exit 0; else exit $?; fi
''', {'TEST_CACHE_DIR': cache})
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(list(Path(cache).glob('crowsl-*.tar')), [])
            self.assertTrue(Path(cache, 'unmounted-files').is_file())
            self.assertEqual(Path(cache, 'unmounted-files').read_text(), '')

    def test_cache_miss_or_corruption_falls_back_to_build(self):
        for contents in (None, b'corrupt'):
            with self.subTest(corrupt=contents is not None), tempfile.TemporaryDirectory() as cache:
                if contents is not None:
                    Path(cache, f'crowsl-pi-v2-{"a" * 64}-{"0" * 64}.tar').write_bytes(contents)
                result = self.shell(r'''windows_source() { printf '%s' "$1"; }
image_recipe() { printf '%s\n' "$CACHE_KEY"; }
sudo() {
  case "$1" in
    mount) cp "$TEST_CACHE_DIR"/* "${@: -1}"/ 2>/dev/null || : ;;
    umount) rm -f -- "${@: -1}"/*.tar ;;
    *) return 1 ;;
  esac
}
podman() {
  case "$1 $2" in
    'image exists') return 1 ;;
    build*) echo BUILD; return 0 ;;
    *) return 1 ;;
  esac
}
image_build pi
''', {'IMAGE_CACHE_DIRECTORY': 'C:/image-cache', 'TEST_CACHE_DIR': cache,
      'CACHE_KEY': 'a' * 64})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('BUILD', result.stdout)
                self.assertIn('Checking Windows image cache for pi...', result.stderr)
                self.assertIn('Building agent image', result.stderr)
                self.assertNotIn('Loading cached pi image...', result.stderr)

    def test_cache_disabled_skips_mount_and_population_can_be_disabled(self):
        result = self.shell(r'''windows_source() { printf '%s' "$1"; }
sudo() { echo unexpected-mount; return 1; }
podman() { [[ "$1" != build ]] || echo BUILD; }
image_build pi
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('unexpected-mount', result.stdout)
        with tempfile.TemporaryDirectory() as cache:
            result = self.shell(r'''windows_source() { printf '%s' "$1"; }
sudo() { echo "MODE $5"; return 0; }
podman() { [[ "$1" != build ]] || echo BUILD; }
image_build pi
''', {'IMAGE_CACHE_DIRECTORY': 'C:/image-cache', 'POPULATE_IMAGE_CACHE': 'no'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('MODE rw', result.stdout)

    def test_prune_retains_configured_and_all_container_references(self):
        ids = {key: key * 64 for key in 'abcde'}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'stopped.conf').write_text('INSTANCE_IMAGE=custom:stopped\n')
            stub = '''
podman() {
  case "$1 $2" in
    'images --no-trunc') printf '%s\\n' A B C D ;;
    'ps --all') printf '%s\\n' B ;;
    'image inspect')
      case "${@: -1}" in custom:stopped) echo C ;; localhost/crowsl-pi:0.2.0-pi1.5.2) echo A ;; *) return 1 ;; esac ;;
    'image rm') printf 'REMOVED %s\\n' "${@: -1}" ;;
    *) return 1 ;;
  esac
}
'''
            for letter in 'ABCD':
                stub = stub.replace(' ' + letter + ' ', ' ' + ids[letter.lower()] + ' ').replace(' ' + letter + ' ;', ' ' + ids[letter.lower()] + ' ;')
            result = self.shell(stub + '\nimage_prune --dry-run', {'TEST_INSTANCE_DIR': temporary})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(ids['d'], result.stdout)
            for letter in 'abc':
                self.assertNotIn(ids[letter], result.stdout)
            self.assertNotIn('REMOVED', result.stdout)
            result = self.shell(stub + '\nASSUME_YES=yes image_prune', {'TEST_INSTANCE_DIR': temporary})
            self.assertEqual(result.stdout.strip(), 'REMOVED ' + ids['d'])
        self.assertNotEqual(self.shell('image_prune').returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'unknown.conf').write_text('INSTANCE_IMAGE=missing:image\n')
            result = self.shell(stub + '\nASSUME_YES=yes image_prune', {'TEST_INSTANCE_DIR': directory})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('pruning aborted', result.stderr)
            self.assertNotIn('REMOVED', result.stdout)

    def test_build_and_prune_wait_for_shared_lock(self):
        for operation in ('image_build pi', 'ASSUME_YES=yes image_prune'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                marker = root / 'podman-called'
                with (root / '.images.lock').open('w') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    script = f"""set -euo pipefail
source {ROOT}/lib/common.sh
source {ROOT}/lib/images.sh
fail() {{ echo "$*" >&2; exit 1; }}
notice() {{ :; }}
podman() {{ touch '{marker}'; [[ $1 != image ]]; }}
DEFAULT_IMAGE=localhost/crowsl-pi:0.2.0-pi1.5.2
KIT_DIR={ROOT}
IMAGE_CACHE_DIRECTORY=
INSTANCE_DIR=/nonexistent
{operation}
"""
                    process = subprocess.Popen(['bash', '-c', script], env=dict(os.environ, STATE_DIR=directory), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    try:
                        time.sleep(0.05)
                        self.assertIsNone(process.poll())
                        self.assertFalse(marker.exists())
                        fcntl.flock(lock, fcntl.LOCK_UN)
                        out, error = process.communicate(timeout=3)
                        self.assertEqual(process.returncode, 0, error)
                        self.assertTrue(marker.exists())
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.communicate()
