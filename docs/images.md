# Images and browser access

## Status and pinned inputs

Pi Terminal and Pi WebUI are bundled options in the CroWSL alpha. Paperclip remains experimental.

`pi` installs [`@earendil-works/pi-coding-agent` 1.5.2](https://github.com/earendil-works/pi/blob/v1.5.2/packages/coding-agent/package.json).
New builds default to `localhost/crowsl-pi:0.2.0-pi1.5.2` (or an explicit user-configured `DEFAULT_IMAGE`).
Building does not rewrite any instance's configured image; legacy `localhost/crowsl-pi:base` and
`localhost/pi-agent:base` are recognized as Pi but are not retagged by default builds.
The base uses Node 24.11.1 on Debian trixie. Existing built images and instance volumes are not removed by updates.

`pi-web` integrates the [agegr/pi-web v0.21.0 release](https://github.com/agegr/pi-web/releases/tag/v0.21.0),
which bundles Pi 1.8.0. Its image tag is `localhost/crowsl-pi-web:0.21.0-agegr`.
The image installs agegr from its pinned npm lockfile. Agegr runs the Pi SDK for browser sessions,
and `crowsl shell` opens the CLI from that same Pi package, keeping
provider login and browser state on the same Pi version. The browser service listens on container
loopback port 8732; CroWSL does not invoke an installer or updater at startup. Existing instances
remain pinned to their configured image and are not migrated automatically. Persist `/home/node/.pi`:
it includes auth, settings, sessions and UI metadata. Browser controls can edit files and
execute commands with the agent's permissions. No login guarantee is claimed.

`paperclip` is an **experimental controller/adapter integration**, pinned to
[Paperclip v2026.1106.0](https://github.com/paperclipai/paperclip/releases/tag/v2026.1106.0),
commit `d69631b01b9c658f80bf8bed389863dce82643e1`.
Its image tag is `localhost/crowsl-paperclip:2026.1106.0`. Its final runtime extends the configured
Pi base, including the bundled Pi CLI. A local Paperclip build prepares that base first.
The recipe imports the complete compiled `/app` tree and `/opt/paperclip-runner` provider artifacts
from the [upstream prebuilt release](https://github.com/paperclipai/paperclip/pkgs/container/paperclip).
The first container start can take several minutes while rootless Podman maps this large image into
the instance's `keep-id` user namespace. Paperclip therefore has a longer start deadline than the
smaller Pi images; subsequent starts reuse the mapped storage.
Release `2026.1106.0` is pinned to multi-architecture index
`sha256:d6584f05cf57a4b26c117eb083725f18c1fe69ddafa7d16c9f8cce83f6fa17da` (Linux amd64/arm64).
There is **no local Paperclip, TypeScript or Rust compilation**, avoiding the source build's high
compiler memory demand. The first pull is still large (several GB); allow disk space and download time.
Later builds reuse cached layers. The Pi base supplies Python and the shared development foundation.
Both the prebuilt release and Pi base use Debian trixie and Node 24. The final image retains Pi's
UID/GID mapping, proxy supervisor and CA settings, not upstream's startup script or global adapter CLIs.
The provider pack is retained intact, but remote sandbox execution is not validated or enabled by this change.
The prebuilt input is immutable; Pi's npm transitives and OS repositories mean the overall image build
is **not fully reproducible**. Build-time artifact checks do not substitute for application testing.
The bundled Pi version comes from the same base as Pi Terminal (default `1.5.2`); its
compatibility with Paperclip's Pi adapter remains subject to real execution testing.
Persist `/paperclip` (`HOME` and `PAPERCLIP_HOME`), including database, secrets, configuration, files
and Pi's `/paperclip/.pi` auth/settings/sessions. This is separate from other instances' Pi volumes.
CroWSL generates a signing secret on first start and reuses it from the instance's `/paperclip`
volume so Paperclip can issue credentials for agent runs. An explicitly configured Paperclip
signing secret takes precedence. The server listens on loopback port 3100 in
[`local_trusted` mode](https://github.com/paperclipai/paperclip/blob/v2026.1106.0/docs/deploy/deployment-modes.md).
This mode has no login and is only appropriate for the local single-operator trust model.

## Missing images during creation

`crowsl create` offers to build a missing `pi`, `pi-web` or `paperclip` image before
continuing with instance setup (`[Y/n]`). Declining or a failed build stops creation.
Existing images are reused. Custom image references are not built automatically.
In scripts or with `--non-interactive`, a missing image still produces the manual
build command unless `--yes` explicitly authorizes the build. Building a browser
variant locally also prepares its Pi base.

## Browser UI ports

`crowsl create` selects a local UI port automatically, without an extra prompt.
It starts at `8732` for Pi WebUI or `3100` for Paperclip and uses the next available
port, skipping ports assigned to other instances (even stopped ones) and ports
currently occupied on the WSL host. It also skips ports assigned to development
previews. Reconfiguring an instance keeps its saved port.

Use `--ui-port PORT` with `crowsl create` or `crowsl configure` only when you want a
specific port. An explicit port already assigned to another instance is rejected,
not silently replaced. Run `crowsl list` to see each instance's browser URL.
Port selection is a point-in-time check, not a reservation against unrelated
applications binding the port later or a check of Windows-side port availability.

## Development preview ports

Each new instance also receives a distinct, stable Windows-host preview URL,
separate from any bundled browser UI URL. `crowsl list`, instance configuration,
and `crowsl start` show it as **Preview URL**. Run a development server bound to
`127.0.0.1:4173` inside the instance, then open the printed URL in a browser on
the Windows host. CroWSL forwards that instance's socket only to container loopback
port 4173; HTTP upgrades used by hot reload pass through. The URL uses Windows
localhost, is local to that host, and is available while the instance runs even
when no app is listening.

Choose a different host port with `--preview-port PORT` on `crowsl create` or
`crowsl configure`. The override must be unused and cannot match a saved UI or
preview port, including stopped instances. Port availability is checked on the
WSL host at configuration time; Windows-side conflicts are not checked. Configuring
an older instance does not add a preview unless `--preview-port` is supplied.
Changing a configured preview port requires an explicit instance restart to apply
the updated container mount and host listener. While a listener is active, status,
list, and start output show its applied port and identify a changed configured port
as pending restart. New bundled-image creation asks to
rebuild a stale image when its preview relay is missing. Existing instances keep
their pinned image; after rebuilding, explicitly configure the instance with
`--image VARIANT` to move it to the new image before enabling preview. Custom images
must include the CroWSL preview relay contract; otherwise the URL is shown as
configured but the listener has no upstream.

## Bundled image cache

On a Windows-provisioned distro, `crowsl crow`, `crowsl create`, `crowsl upgrade`, and
`crowsl image build` can restore compatible finished `pi`, `pi-web`, and `paperclip` images
when they are missing or their recipes have changed. A cache miss uses the regular build.
Successful builds publish an archive by default. Archives are keyed by the image recipe,
platform, Pi settings, UID and GID, so changing an image's recipe invalidates its old archive.
Old archives are left in the cache and are not automatically deleted. Keep the cache in a
directory you trust, since imported images contain executable code.

The cache folder is mounted in WSL for each read or write and unmounted afterward.
The test runner's Podman store snapshots may share the same directory and have their
own archive names.

The cache uses the same settings for all three image variants. To keep cache reads and disable
publishing for your WSL user, add this setting to
`~/.config/crowsl/crowsl.conf` (or its equivalent under `$XDG_CONFIG_HOME`):

```bash
POPULATE_IMAGE_CACHE=no
```

Set `IMAGE_CACHE_DIRECTORY='D:/WSL/image-cache'` in that file to override the
installer path for your user, or use `IMAGE_CACHE_DIRECTORY=''` to disable the cache.
Create a new override directory on Windows before using it.

## Trust, execution and transport

Build from `images/` as the shared context. `crowsl image build --image VARIANT` supplies Linux trust with
Podman's `--secret id=host_ca,src=/etc/ssl/certs/ca-certificates.crt`. The CA file is never copied into an image layer.
The Pi base image switches Debian archive and security sources to HTTPS before APT runs and points APT
at this secret bundle for both metadata and package downloads. APT peer and hostname verification and
Debian repository signature checks remain enabled. The temporary secret mount is readable by APT's
unprivileged fetcher during that build step, then disappears with the step and is not included in the
image. Other bundled variants inherit the Pi base and do not perform separate APT downloads.
At runtime mount the managed CA **directory** read-only at `/run/crowsl-ca`; applications use its
`ca-certificates.crt`. This lets atomic bundle updates become visible without baking corporate trust into an image.
There is no Windows CA/private-key mount. System packages are installed during the build, not at startup.
Language SDKs/project packages can be installed by the agent without sudo; see the
[development environment guide](../images/development/README.md). All bundled variants
inherit the common native build foundation and mount a separate `crowsl-NAME-dev` volume
at `/opt/crowsl-dev`. Existing auth mounts and their contents are unchanged.

Build arguments `USER_UID`/`USER_GID` map the image's `node` passwd entry and home ownership to the actual
host account, which also lets embedded PostgreSQL resolve its non-root OS user. The images declare `USER node`; Quadlets must use rootless `keep-id` with the actual host UID/GID,
`Network=none`, dropped capabilities and no-new-privileges. Do not start the upstream root-remapping entrypoint.
Run `/usr/local/bin/crowsl-proxy-entrypoint NAME -- COMMAND...`. It supervises the command and:

- a container-loopback 3128 CONNECT relay to the individual `/run/crowsl-proxy/proxy.sock`;
- for the browser variants, a dedicated `/run/crowsl-ui/ui.sock` relay to the fixed application loopback port.

`CROWSL_PROXY_ENABLED=0` disables egress relay for offline instances; `CROWSL_UI_PORT` is limited to 8732 or 3100.
The legacy entrypoint's single profile argument still means relay-only. Any child exiting shuts down the others;
TERM/INT clean up their process groups and the UI socket. `tini` reaps orphan descendants.
HTTP(S) proxy variables and `NODE_USE_ENV_PROXY` are set, but **every adapter/tool still requires real proxy testing**;
these settings do not prove all SDKs honor a proxy. Direct network access remains unavailable.

On the host run `python3 network/ui.py --instance NAME --port PORT`. It binds **IPv4 127.0.0.1 only**,
forwarding raw HTTP/WebSocket bytes exclusively to `$XDG_RUNTIME_DIR/crowsl/ui/NAME/ui.sock`.
Mount only that instance's dedicated UI directory writable into its container. Never mount the UI parent directory,
proxy parent directory, container-control sockets or publish container TCP ports. The forwarding process cannot
select arbitrary upstream destinations from a request. Local browser access is not authentication: other processes
and users able to reach the host loopback port share this trust boundary. Do not expose it through remote forwarding.

## Pruning and validation

`crowsl image prune --dry-run` previews deletion; `--yes` is explicit destructive intent.
Build and prune serialize on `~/.config/crowsl/.images.lock` (respecting XDG configuration paths);
unresolvable saved instance references abort pruning instead of assuming they are unused.
Only `io.crowsl.managed=true` images are candidates. Current variant tags, every container's image ID (including
stopped containers), and every saved instance configuration's image are retained. No force/global prune or
volume deletion is used. Legacy unlabeled images are never candidates.

Automated tests cover loopback/fixed-socket transport, raw WebSocket bytes, missing sockets, explicit image build
arguments/CA secrets, ownership/ref-aware pruning and offline entrypoint supervision.
See [current readiness](status.md) for Pi WebUI's offline WSL results and the remaining target checks.


## Starting and registering agents

Agent instances do not start automatically when WSL starts. New interactive `crowsl crow` setup offers to
start the selected instance immediately; this does not enable boot autostart or attach a terminal.
`crowsl start [NAME]` is sufficient to launch a browser image and prints its configured local URL.

`crowsl list` shows the saved image variant (rather than its full pinned SHA) and the configured
browser URL. Stopped instances retain their URL in the list; check the status before opening it.
`crowsl status NAME` and `crowsl doctor NAME` also print the URL. Detailed status retains the exact image ID.

The agegr browser URL includes the `cwd` parameter to select the working directory for a new chat.
CroWSL supplies a project alias under `/pi/<number>/<project>` when the bundled image supports
workspace aliases; the alias points to the same project mounted at `/workspace`. The alias gives
new chats a project-specific working-directory name, which the UI can use in the chat title.
Existing sessions remain available from the sidebar and retain their saved working directory.
Older pinned Pi WebUI images still register `/workspace` through their workspace API when their
workspace list is empty. See [Pi workspace aliases](lifecycle.md#pi-workspace-aliases) for root
identity reuse, component escaping and the `--keep-aliases` move behavior.

`crowsl shell [NAME]` opens Pi for every image, using the image's persistent home directory.
All bundled images include Pi; custom images must provide the `pi` executable to use this command.
Use `crowsl shell [NAME] --terminal` (or `-t`) to open Bash instead.
Use `/login` in that Pi shell for provider setup across the bundled Pi images. See
[provider setup](lifecycle.md#provider-and-agent-registration).

### Pi versions

Each image can pin the Pi release its application supports. Pi Terminal uses the CLI directly,
and Paperclip's Pi local adapter runs the CLI. Pi WebUI v0.21.0 bundles Pi 1.8.0 for both the
shell and the browser. Pi Terminal and Paperclip retain their own pins.

## Before target testing

See [current readiness and validation evidence](status.md) before relying on these integrations.
Paperclip now inherits Pi; other coding-agent CLIs remain optional and are not bundled.
Controller startup must not be confused with working Pi adapter execution.

### Using the bundled Pi with Paperclip

`crowsl start NAME` checks the instance's Pi provider credentials and default model before
announcing browser access. If setup is missing, it offers to open the **Pi shell**; use `/login`
(for example, GitHub Copilot) and `/model`, then exit. Noninteractive starts print setup guidance
instead. You can also run `crowsl shell NAME` explicitly, then rerun `crowsl start NAME`.
Credentials are instance-local: a separate Pi Terminal instance's login is not shared.

After Paperclip's health check passes, CroWSL prepares a fresh installation through its local API:
a company named after the instance and an initial `Workspace agent`, using **Pi local** (`pi_local`),
command `pi`, working directory `/workspace`, and the explicit provider/model selected in Pi.
It explicitly chooses Paperclip's legacy/local CLI runner so native Runner auto-selection cannot
switch this integration away from the bundled Pi. It completes the initial hire approval and leaves
scheduled heartbeats disabled; preparation does not submit tasks or test provider access. The browser
opens an already prepared workspace rather than requiring a separate OpenAI/Codex connection.

Preparation is serialized and safe to repeat, including retrying an interrupted initial hire approval.
A completion receipt in `/paperclip/.crowsl-pi-prepared` prevents subsequent starts from recreating
companies or agents the user deliberately removed; it contains no credentials or agent configuration.
Existing companies and agents are **not** converted or overwritten. If you already used Paperclip's
onboarding, select the Pi local adapter and matching provider/model in that existing agent yourself.
The generated initial agent retains its saved model on later starts; selecting a different Pi default
never silently rewrites it. Additional companies/agents remain normal Paperclip configuration, not
an enforced Pi-only policy. Existing failed browser onboarding drafts may need dismissing.

Select a suitable restricted network preset (such as `github-copilot`). Check a minimal task,
cancellation and restart persistence before relying on the integration. Local configuration checks
cannot establish provider entitlement, token validity, network access, or actual adapter compatibility.

For an installed-release update, use `crowsl upgrade` to reconcile all instances while preserving
data; see [upgrading](upgrades.md). The commands below are the manual, per-instance alternative.

Rebuilding only updates the image tag, not existing image-ID-pinned instances. To move an existing
Paperclip instance to the new combined image, stop it, explicitly run
`crowsl configure NAME --image paperclip`, then `crowsl restart NAME`. Its existing `/paperclip`
volume is retained. No automatic credential transfer from another Pi instance is performed.
