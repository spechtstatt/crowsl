# Development inside a CroWSL instance

Tell your agent which environment the project needs. It can install SDKs and project
packages without sudo; it cannot install arbitrary system packages. This guide is also
available inside bundled images at `/usr/local/share/crowsl/development.md`, referenced
by the image's `/AGENTS.md`.

## Included foundation

All three bundled images inherit Node.js/npm, Git, curl, uv (pinned at build time),
Python 3 with venv/development headers, GCC/G++, Clang, Make, CMake, Ninja, GDB,
pkg-config, archive tools and common OpenSSL, FFI, compression, SQLite, ICU and Kerberos
prerequisites. Language SDKs other than the base Node/Python are installed on demand.
Frameworks such as React, Django, Spring and ASP.NET belong in project dependencies.
The foundation deliberately does not include every database/client library or GUI stack.

## Persistent SDK locations

`CROWSL_DEV_HOME=/opt/crowsl-dev` is backed by the instance's `crowsl-NAME-dev` volume.
It is writable by the agent and separate from authentication data and `/workspace`.
The image preconfigures the following paths and adds executable directories to `PATH`:

| Ecosystem | Installation approach | Persistent location |
| --- | --- | --- |
| JS/TS | Existing Node/npm; extract alternate Node distributions with the top directory stripped | `/opt/crowsl-dev/node`; npm globals in `$NPM_CONFIG_PREFIX` |
| Bun/Deno | Official installers, honoring `$BUN_INSTALL` / `$DENO_INSTALL` | `/opt/crowsl-dev/bun`, `/opt/crowsl-dev/deno` |
| Python | `uv python install VERSION`; `uv venv --python VERSION`; `uv sync` | `$UV_PYTHON_INSTALL_DIR`; project `.venv` in `/workspace` |
| JVM | Extract a Linux Temurin/OpenJDK JDK (17+) with the top directory stripped into `$JAVA_HOME`; then run `crowsl-java-trust` | `/opt/crowsl-dev/java` |
| .NET | Official `dotnet-install.sh --channel CHANNEL --install-dir "$DOTNET_ROOT"` | `/opt/crowsl-dev/dotnet` |
| C/C++ | Use the bundled compilers and build tools | System toolchain; project build output in `/workspace` |
| Go | Extract the official Linux archive (which contains `go/`) into `$CROWSL_DEV_HOME` | `/opt/crowsl-dev/go`; `$GOPATH` for installed commands |
| Rust | Official rustup installer with `-y --no-modify-path` | `$RUSTUP_HOME`, `$CARGO_HOME` |

Create target directories before extraction. Select Linux amd64/arm64 artifacts matching
`uname -m`; inspect downloaded installer scripts, verify published checksums/signatures
when available, and respect project version pins. Do not run an unreviewed remote script
just because its host is allowed. Use `--no-modify-path` where supported: the image PATH
works for noninteractive agent commands without sourcing shell startup files.
For CLI tools without a configured prefix, use `/opt/crowsl-dev/bin`.

Use project Maven/Gradle wrappers. Maven downloads can be extracted under
`/opt/crowsl-dev/maven`; its `bin` directory is already on PATH. Gradle caches and the
Maven local repository are configured to persist. Wrapper bootstrap caches or custom
version managers which ignore these environment variables may need an explicit path
under `$CROWSL_DEV_HOME`. Do not assume arbitrary writes elsewhere in HOME persist.
Multiple SDK versions are possible, but switching versions/symlinks is the agent's job;
CroWSL does not implement another version manager. Keep the environment recipe/version
pins in the project so the installation can be reconstructed.

## Browser preview

CroWSL assigns each instance a stable Windows-host preview URL. Start a project web
server inside the container on `127.0.0.1:4173` (or `localhost:4173`), for example:

```bash
npm run dev -- --host 127.0.0.1 --port 4173
```

Use the **Preview URL** printed by `crowsl create`, `crowsl configure`, `crowsl start`,
or shown by `crowsl list`. Open it in a browser on the Windows host. The address uses
Windows localhost and is available while the CroWSL instance runs, even before an app
listens. CroWSL forwards only this instance's socket to container loopback port 4173;
HTTP streaming and WebSocket upgrades pass through. The listener is bound to WSL
loopback, containers keep `Network=none`, and the URL is not available from other
network interfaces. This provides no authentication for other users on the Windows host.
Choose a different host port with `crowsl create NAME --preview-port PORT` or
`crowsl configure NAME --preview-port PORT`. Changing an active instance's port
requires `crowsl restart NAME`; until then, CroWSL reports the current listener
and the configured URL as pending restart.

## Network and trust

Every online preset includes `config/network/common.domains`: standard installer,
registry, source archive and download hosts for these ecosystems. Redirect hosts are
explicitly listed; no wildcard CDN/cloud rules or direct networking are added. Some
hosts (notably GitHub and Google Storage) host arbitrary user content, and registries
may accept uploads. This is a convenience/security trade-off, not data-loss prevention.
Private registries, unusual mirrors and optional framework downloads can still need
instance additions. Offline instances never receive these rules or a proxy.

HTTP(S)_PROXY variables are configured by CroWSL. Python/pip/uv, npm, curl, Cargo and
other compatible clients use the mounted Linux trust bundle; do not disable TLS checks.
The JVM requires explicit proxy and trust configuration: online Quadlets set
`JDK_JAVA_OPTIONS` for the loopback CONNECT proxy, and the image sets
`JAVA_TOOL_OPTIONS` to the user-local Java truststore. After installing the JDK, run
`crowsl-java-trust` to build that store from the mounted Linux CA bundle. Repeat after
CA changes; unchanged bundles are a no-op and removed CAs are not retained.
Do not overwrite these options in project scripts without retaining the trust/proxy
settings. Custom clients may require additional proxy configuration; tools which cannot
use HTTP CONNECT cannot download in this sandbox.

Reference installation documentation:
- [.NET scripted installation and native prerequisites](https://learn.microsoft.com/en-us/dotnet/core/install/linux-scripted-manual)
- [uv-managed Python](https://docs.astral.sh/uv/concepts/python-versions/)
- [Rust installation](https://www.rust-lang.org/tools/install)
- [Go installation](https://go.dev/doc/install)
- [Temurin downloads](https://adoptium.net/temurin/releases/)
- [Gradle proxy configuration](https://docs.gradle.org/current/userguide/networking.html)

## Limits and lifecycle

APT is not available to the unprivileged agent. The repository hostnames allow HTTPS
downloads, not privilege escalation. The image is Debian trixie, not Ubuntu; WSL host
APT is outside the instance policy. Unusual native dependencies require an explicit
custom image build. Windows-only tooling, Android/emulators, GUI/browser dependencies,
GPU ML and sibling service containers are not covered by ordinary CLI SDK support.
There is no host container-control socket, sudo, added capabilities or direct network.

SDKs and caches survive stop/start and restart because the named volume is reused.
Existing tools installed outside it are not automatically migrated. Do not delete the
volume to update an SDK; caches can be cleaned by the agent within the prefix.
SDK storage is executable, agent-writable data, not a trusted image layer. Existing
instances remain pinned to their old image until explicitly configured to a new build.

## Enable this on an existing instance

After installing updated CroWSL application files, replace `dev` and `pi` as appropriate:

```bash
crowsl stop dev
crowsl image build --image pi
crowsl network reload dev
crowsl configure dev --image pi
crowsl restart dev
```

Build `pi-web` or `paperclip` for those variants (they rebuild the Pi base first).
This preserves existing auth/workspace volumes and attaches the additional SDK volume.
The explicit network reload activates the development baseline; installation and ordinary
starts must not silently expand an existing instance's policy. No automatic starts occur.

## Validation status

Host-safe tests check definitions, isolation, persistence wiring and Java trust handling.
The opt-in `tests/wsl/development-smoke.sh` performs actual ecosystem builds/downloads
inside an already-created disposable restricted instance. No live WSL/Podman execution
or seven-ecosystem compatibility is claimed until those checks have run. Installer and
registry changes can introduce additional hosts; report sanitized blocked-host logs
rather than broadening the policy indiscriminately.

Run the opt-in checks from the source checkout on the WSL host, after creating and
starting a **disposable** online instance named `sdk-test` with the rebuilt image:

```bash
podman exec -i crowsl-sdk-test bash -s -- --allow-downloads < tests/wsl/development-smoke.sh
```

The script downloads/executes SDK installers and project dependencies, writes a persistence
marker into the development volume, and removes its temporary build tree on exit. It does
not build/reconfigure/start an instance, grant access, or delete SDKs. Afterwards explicitly
restart the disposable instance and check the marker and SDK commands remain.
Bun/Deno, Gradle, special frameworks and GPU/GUI workloads need additional target tests.
