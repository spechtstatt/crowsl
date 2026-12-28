# Architecture and security boundaries

CroWSL uses a dedicated Ubuntu WSL2 environment with rootless Podman containers and systemd user services.
Agent containers use `Network=none`; a host-side filtering proxy provides approved HTTPS connections through
an individual Unix socket for each migrated/new instance.

Effective rules combine **common + image + selected network preset + instance additions**.
Corporate CA trust is managed in Linux and mounted read-only into containers; it is not baked into the new images.
Browser environments use fixed per-instance local socket bridges instead of publishing container network
ports. Each instance also has a loopback-only Windows-host preview listener that forwards its own socket
to container loopback port 4173; containers retain `Network=none`.

CroWSL aims to give users one guided setup and a consistent day-to-day workflow across images.
It manages runtime dependencies, image builds, and service configuration. Users choose which
workspace to share, which network access to allow, and which provider to sign in to.

| Location | Purpose |
| --- | --- |
| Your selected Windows workspace root folder | Shared workspace mounted for the instance |
| `C:\WSL\crowsl\image-cache` or installer override | Optional Windows folder temporarily mounted in WSL during bundled image cache reads and writes |
| `/opt/crowsl` | Installed application files and bundled defaults |
| `~/.config/crowsl` | Your settings, instance definitions and local policy additions |
| `~/.config/crowsl/shared` | User-owned shared agent instructions and Git identity, mounted read-only into instances |
| Podman named volumes | Persistent agent authentication, sessions and application state |
| `$XDG_RUNTIME_DIR/crowsl` | Disposable proxy/UI/preview sockets and loaded policy snapshots |

Application updates preserve user settings and volumes. New instances pin an image ID; building another image
does not silently switch existing instances to it.

The shared directory respects `XDG_CONFIG_HOME` and is user-owned; CroWSL creates default `AGENTS.md`
only when missing and preserves an empty or edited file. On first interactive `crowsl crow`, after project
selection, an optional shared Git author identity can be saved as `shared/.gitconfig`. A recent commit
may be suggested but is never used without confirmation; noninteractive setup never guesses an identity.
Edit either file in WSL to change it; do not put credentials in this directory. The image includes Git's
shared config below instance-global and repository-local settings. Pi loads the shared instructions via an
image-bundled extension without replacing instance or project instruction files. Existing containers need
an explicit upgrade/recreation to acquire the mount and image integration; no running instance is silently
recreated. Live Pi WebUI session refresh and Paperclip integration still require real-target validation.
[Upgrade policy](upgrades.md) · [Validation status](status.md)

The bundled Pi integrations use one provider setup workflow. Users run `/login` through
`crowsl shell NAME`, and the Pi runtime for that instance uses the same persistent provider
state. Each image can pin the Pi release its integration supports. See
[provider setup](lifecycle.md#provider-and-agent-registration) and [image details](images.md).

## Responsibility boundaries

- `Install-CroWSL.ps1` selects/provisions an existing WSL distribution, discovers Windows public
  CAs and invokes the Linux file installer. It does not create the distribution or initialize Podman.
- `crowsl install` installs manifest-owned application files and command links; it does not set up
  Ubuntu packages, instances or runtime services.
- `crowsl crow` prepares missing dependencies, rootless Podman, services, images, workspace and
  instances as the normal Linux user, elevating individual system operations only.
- Installed CA certificates are Linux system state, separate from application-file ownership.
- Saved instance settings and policy definitions describe intended configuration; generated Quadlets
  and prepared/active snapshots are derived artifacts. Active snapshots capture applied permissions
  and must not silently expand when definitions change. Explicit `network set`/`reload` applies rules.

New instances cannot use unrestricted networking. Legacy unrestricted instances are preserved but
noncompliant; recreation requires an explicit restricted/offline choice. Migration must preserve
user policy additions and persistent data; see [network access](network.md) and [upgrades](upgrades.md).
Agent startup is manual, not a Quadlet boot target; see [lifecycle](lifecycle.md).

## Know the boundaries

- **Shared means writable.** The agent can change or delete files in its workspace, including uncommitted work.
  Use Git and backups; review changes before accepting them.
- **Shared configuration is visible to every instance.** The dedicated shared directory is mounted
  read-only, but every file in it can be read and copied by agents and their processes. Keep credentials,
  secrets and instance-private data elsewhere. It is not a shared proxy/UI parent or a host control socket.
- **Allowed services can receive data.** Domain allowlisting is not data-loss prevention or inspection of encrypted content.
- **Tool access runs as the WSL user.** The on-demand access service is shared by enabled instances,
  but each instance gets only its own Unix socket. Git uses a clean temporary metadata directory
  connected to the selected workspace's object store; repository hooks and Git configuration do
  not run in the credentialed remote operation. Credentials stay in WSL-owned state. A process
  running as the same WSL user remains inside this trust boundary, so use a dedicated distribution.
- **Local browser access is not authentication.** Do not expose browser interfaces through remote forwarding.
- **The host is trusted.** CroWSL does not promise protection against kernel escapes or a compromised Windows/WSL host.


## Development tools

Bundled images share native build prerequisites. Each instance additionally mounts its own
`crowsl-NAME-dev` named volume at `/opt/crowsl-dev` for unprivileged SDKs and caches. This is
agent-writable executable data, not host system storage or a trusted image layer. Authentication
volumes retain their existing mounts. Recreation/pruning does not delete development volumes.
Every online policy includes the shared development download baseline; existing snapshots only
expand through explicit network set/reload. Offline isolation, dropped capabilities, no-new-privileges
and per-instance socket mounts remain unchanged. See the
[development guide](../images/development/README.md) for scope and validation limitations.
