<p align="center">
  <img src="docs/assets/crowsl-banner.png" alt="CroWSL — a curious crow beside the CroWSL wordmark" width="760">
</p>

<p align="center">
  <a href="docs/provisioning.md"><img src="https://img.shields.io/badge/platform-WSL2-716078?labelColor=29232e" alt="Platform: WSL2"></a>
  <a href="docs/status.md"><img src="https://img.shields.io/badge/status-alpha-9a784f?labelColor=29232e" alt="Status: alpha"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-716078?labelColor=29232e" alt="License: Apache-2.0"></a>
</p>

<p align="center">
  <strong>A WSL sandbox for coding agents. Easy to start. Yours to control.</strong>
</p>

<p align="center">
  Keep your IDE on Windows. Share one workspace. <i>Choose</i> where your agent can connect.
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#everyday-commands">Everyday commands</a> ·
  <a href="#agents">Agents</a> ·
  <a href="#further-reading">Further reading</a>
</p>

---

## Your workspace. Your rules.

Give your coding agent room to work—not access to your entire machine.

<p align="center">
  <img src="docs/assets/crowsl-concept.png" alt="A Windows IDE shares project folders with Podman agent instances in WSL2, where network rules allow or block destinations." width="760">
</p>

CroWSL provides a sandbox around your coding agent—not a new agent or a replacement for your
editor. Your editor stays where it is; your agent runs inside a dedicated WSL environment.
No remote IDE or orchestration platform required.

**A typical setup:** `D:\AgentWorkspace\MyProject` on Windows becomes `/workspace` for your agent.
Changes appear in the same working tree, ready to inspect in your IDE.

CroWSL aims for a near-turnkey setup. You choose the workspace, agent image, and network
preset, then sign in to your provider. The guided setup handles dependencies, certificate trust,
the agent image, and instance configuration so you can start and stop your sandbox with a few
commands. Your agent and its tools remain responsible for how you work inside it.

> **Alpha State** — Under active development. Use a dedicated WSL environment and a backed-up test workspace. See [current status](docs/status.md).

## Agents

<table align="center">
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/earendil-works/pi"><img src="docs/assets/agent-terminal.svg" width="56" height="56" alt="Pi"></a>
      <h3>Pi Terminal</h3>
      <p>Code with Pi<br><i>Instance terminal</i></p>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/agegr/pi-web"><img src="docs/assets/agent-browser.svg" width="56" height="56" alt="Pi WebUI"></a>
      <h3>Pi WebUI</h3>
      <p>Code with Pi<br><i>Local browser</i></p>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/paperclipai/paperclip"><img src="docs/assets/agent-coordination.svg" width="56" height="56" alt="Paperclip"></a>
      <h3>Paperclip<sup><a href="#experimental" title="Experimental">*</a></sup></h3>
      <p>Coordinate multiple agents<br><i>Local browser</i></p>
    </td>
  </tr>
</table>

Pi Terminal and Pi WebUI are bundled options in the CroWSL alpha. See
[images and browser access](docs/images.md) for build instructions, local forwarding and current limitations.

## Quickstart

<p align="center">
  <img src="docs/assets/quickstart-comic.png" alt="A crow points to commands for installing Ubuntu WSL, installing CroWSL, entering Ubuntu and running crowsl crow, followed by an agent in a locked sandbox." width="760">
</p>

The illustration is an overview; follow the steps below for the complete setup.

### 1. Create your WSL environment

Use a dedicated distribution: CroWSL changes its Windows integration settings. If `Ubuntu` is already
used for other work, follow [Windows provisioning](docs/provisioning.md) for a separate setup.

In Windows PowerShell, install an Ubuntu distribution for a dedicated WSL2 environment:

```powershell
wsl --install -d Ubuntu
```

Complete Ubuntu's first-run setup with a Linux username and password, exit the vm and return to PowerShell.

See also [Microsoft's WSL setup guide](https://learn.microsoft.com/en-us/windows/wsl/install).

### 2. Download and install CroWSL

1. Open the [latest CroWSL release](https://github.com/spechtstatt/crowsl/releases/latest).
   CroWSL is alpha software; review the release notes and [current readiness](docs/status.md) before installing.
2. Under **Assets**, download `crowsl-VERSION.zip` and its matching `.zip.sha256` checksum.
   Choose the standard ZIP, not the `-test` edition or GitHub's automatically generated **Source code** archives.
3. In Windows, right-click the ZIP → **Properties** → **Unblock** (if shown) → **Apply**, then
   **Extract All**. Optionally compare `Get-FileHash .\crowsl-VERSION.zip -Algorithm SHA256`
   with the downloaded checksum before extracting. Replace `VERSION` with the release version.
4. Open PowerShell in the extracted folder and run:

```powershell
.\Install-CroWSL.ps1
```

Select your dedicated Ubuntu distribution when prompted. The installer prepares the WSL settings and checks certificate trust, including corporate certificates when needed.

### 3. Enter WSL and let it *crow*

From PowerShell, enter Ubuntu:

```powershell
wsl -d Ubuntu
```

The interactive Bash login shows a CroWSL header with quick command hints.
Then, inside Ubuntu:

```bash
crowsl crow
```

Example choices for your first setup:

| Setting | Example |
| --- | --- |
| Instance name | `dev` |
| Agent image | `piweb` |
| Network preset | Choose the preset matching your AI provider |
| Windows workspace root folder | `D:\AgentWorkspace` |
| Project inside that folder | `MyProject`, or `.` to share the workspace folder itself |

Create the Windows workspace and project folders before selecting them. The first setup installs missing
dependencies and builds the agent image, so allow time for downloads and building.

<!-- Future: a short recording of crowsl crow and the setup choices. No timing claim until target validation. -->

### 4. Start coding

```bash
crowsl start dev
crowsl shell dev
```

On first use, run `/login` in the Pi shell opened by `crowsl shell dev`. Use the same
workflow for Pi Terminal, Pi WebUI, and Paperclip's bundled Pi agent. For a browser
image, continue in the browser after signing in. See [provider setup](docs/lifecycle.md#provider-and-agent-registration).

Keep editing the same project in your Windows IDE;
the agent's changes are already there.

Pi and Pi WebUI keep each instance's global Git configuration across container recreation.
Inside the instance, use `git config --global user.name "Your Name"` and
`git config --global user.email "you@example.com"` to override the shared Git identity.
Repository-local Git settings take precedence.

**Next time?** Enter WSL, start your instance and open the agent—no need to repeat setup.

## Everyday commands

A few commands cover most days. Use `dev` below, or substitute your instance name.

| What you want to do | Command |
| --- | --- |
| Start your sandbox | `crowsl start dev` |
| Stop your sandbox | `crowsl stop dev` |
| Open the coding agent | `crowsl shell dev` |
| See your instances | `crowsl list` |
| Ask the doctor for a checkup | `crowsl doctor` |

**Something feels off?** Run `crowsl doctor` and see the [diagnostics guide](docs/diagnostics.md).
For the full command reference, run `crowsl help`.

## Project build environment

Ask your agent to set up the project's development environment. Bundled images include common native
build tools and uv; the agent can install .NET, Python, JVM, Go, Rust and JavaScript SDKs without sudo.

SDKs installed in the configured development prefix persist per instance, and standard development
download hosts are included in every online network preset.

See the [development environment guide](images/development/README.md) for supported paths, limitations,
validation status and upgrading existing instances. Private registries and unusual downloads may still
require additional [allowed domains](docs/network.md).

## Keep in mind

The agent can change or delete files in the shared workspace. Use Git and backups, and review its changes.
Allowed network services can receive data; domain allowlisting is not data-loss prevention.
See [security boundaries](docs/architecture.md#know-the-boundaries) for the full limits.

## Further reading

- [Windows provisioning](docs/provisioning.md) — prerequisites, distribution selection and certificate repair.
- [Network access](docs/network.md) — presets, allowed domains and blocked requests.
- [Agent lifecycle](docs/lifecycle.md) — setup options, authentication and WSL shutdown.
- [Images and browser access](docs/images.md) — builds, local forwarding and image cleanup.
- [Upgrading](docs/upgrades.md) — compatibility and preserving existing setups.
- [Architecture](docs/architecture.md) — isolation, storage locations and security boundaries.
- [Template preparation](docs/templates.md) — advanced cleanup before reuse.
- [Documentation index](docs/index.md) — all user and operator guides.
- [Contributing](https://github.com/spechtstatt/crowsl/blob/main/CONTRIBUTING.md) — source-checkout tests, packaging and release guidance.

CroWSL is developed with AI assistance.

## License

CroWSL is licensed under the [Apache License 2.0](LICENSE) (`Apache-2.0`).
Third-party applications and dependencies used in agent images retain their respective licenses;
see [third-party notices](THIRD_PARTY_NOTICES.md).

<a name="experimental"></a>

\* **Experimental.** See [current status](docs/status.md) for validation and known limits.
