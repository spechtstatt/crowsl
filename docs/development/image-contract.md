# Contract for Pi-based application images

This is the contributor checklist for adding a CroWSL image that runs an application with Pi.
It describes requirements for an integration, not evidence that an existing image satisfies every
requirement. Start with [image details](../images.md), [architecture](../architecture.md),
[network policy](../network.md), [upgrades](../upgrades.md) and [current readiness](../status.md).
The existing Pi WebUI and experimental Paperclip integrations are examples, not generic plugins:
adding another bundled variant requires changes to CroWSL as well as an image recipe.

## Required behavior

- Provide a `pi` executable for `crowsl shell NAME` and support interactive `/login` there.
  The application must use the same instance-local Pi provider state and a compatible Pi version;
  do not assume two independently bundled Pi versions share a compatible authentication format.
  Persist authentication, settings and sessions across stop/start, container recreation and upgrades.
  Never transfer credentials between instances or bake them into an image.
- Mount the selected project at `/workspace` and preserve the common development foundation and
  per-instance development volume. Load shared agent instructions alongside instance and project
  instructions, without overwriting them. The shared directory is read-only and visible to all
  instances; it must not contain secrets.
- Include `/run/crowsl-shared/.gitconfig` at lower precedence than instance-global and repository-local
  Git configuration. Users must be able to override the shared author identity for one instance,
  persist that override through recreation and upgrades, and leave the shared identity untouched.
  Repository-local configuration can override the instance identity. Preserve existing settings;
  never invent an identity or copy credentials into the shared directory.
- Run as the mapped unprivileged user with `Network=none`, all capabilities dropped and
  `NoNewPrivileges`. Use only the instance's own proxy and UI socket directories; never mount their
  parent, a host control socket or a generic tunnel. Keep hostname default-deny and public-address
  filtering. Offline operation must not require external access. Installation and ordinary starts
  must not expand applied network policy.
- Use managed Linux CA trust at runtime and the existing build-time CA secret mechanism. Do not
  bake host trust into image layers, export private keys, disable TLS verification or add a Windows
  trust mount. Verify that the application and its Pi adapter actually honor proxy and CA settings.
- For a browser app, bind the application to container loopback and use the per-instance fixed-socket
  bridge and WSL loopback forwarding. Do not publish container ports or expose a remote listener.
  Each instance also gets a separate preview socket forwarded only to container loopback port 4173.
  HTTP upgrade traffic must pass through unchanged. Declare `io.crowsl.preview=socket-v1` only
  when the image entrypoint starts and supervises the preview relay. Local browser access is not authentication.
- Start manually, preserve user state and image pinning, and follow the upgrade and explicit network
  authorization policies. Do not delete volumes or silently recreate existing instances. Pin and
  document upstream versions, sources, licenses and build inputs; distinguish pinned inputs from a
  fully reproducible build.

## Git identity persistence

The Pi base symlinks `/home/node/.gitconfig` to `/home/node/.pi/gitconfig` and
`/home/node/.config/git` to `/home/node/.pi/git`. The `/home/node/.pi` directory is persisted for Pi
and Pi WebUI instances, so per-instance global identity changes made with `git config --global`
survive container recreation. Paperclip uses `/paperclip` as its persistent home, which also holds
its Git configuration. The shared identity remains a lower-precedence system include; a per-instance
global identity overrides it, and repository-local configuration overrides the global setting. The
host-safe tests cover the symlinks and configuration precedence. Acceptance on a real target should
still verify persistence through recreation or upgrade. A repository-local override affects everyone
using that shared project and is not a substitute for an instance-wide identity.

## Adding a bundled image

1. Select and pin the app and compatible Pi versions. Decide which process owns provider state, the
   persistent paths, startup command and, for browser apps, loopback transport. Inspect
   `images/pi/Containerfile`, `images/pi-web/Containerfile` and `images/paperclip/Containerfile`.
2. Add the recipe under `images/`, preferably extending the Pi base and preserving its shared
   instructions, Git, proxy, trust, user and development integrations. If the app supplies its own
   Pi, make the shell use that compatible Pi as well. Include required files in `install-manifest.txt`.
3. Integrate the variant into build, cache and image identification (`lib/images.sh` and
   `lib/image_recipe.py`), selection and CLI handling, instance configuration/Quadlet generation
   (`lib/instances.sh`), startup and any app-specific setup, upgrade and diagnostics. Inspect existing
   variant branches rather than assuming this list is exhaustive. Add network policy definitions only
   for justified destinations; applying changed policy remains an explicit user action.
4. Document installation, versions, persistent paths, login, browser access, limitations and migration
   in the relevant topic guides. Update readiness only with supported evidence. Keep contributor-only
   material out of the runtime manifest.
5. Add focused host-safe tests for recipe/registration, persistence wiring, precedence, policy,
   startup and failure handling. Run the broader suite for cross-cutting changes and package installed
   changes as described in [Contributing](../../CONTRIBUTING.md).

## Target acceptance

With explicit permission for real Windows/WSL, Podman and systemd operations, build the packaged image
on the supported target and record versions, environment, commands, results and remaining gaps. At
minimum check shell `/login` followed by an actual app-initiated Pi request, shared and instance Git
identity precedence, and persistence after stop/start and container recreation or upgrade. Check shared
and project instructions together, proxy and managed CA use, offline isolation, browser streaming and
cancellation where applicable, and that policy changes require explicit application. Exercise failure
and recovery without destroying persistent data. A mock, source audit, local credential check or UI
health check alone does not establish a working provider workflow or security PASS.
