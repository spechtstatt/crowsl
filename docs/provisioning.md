# Windows provisioning and certificate repair

From Windows PowerShell 5.1 or PowerShell 7:

```powershell
.\Install-CroWSL.ps1
# Optional explicit selection for scripts:
.\Install-CroWSL.ps1 -Distro Ubuntu
.\Install-CroWSL.ps1 -Distro Ubuntu -RepairCertificates
# Explicit shutdown consent for unattended updates of a running distribution:
.\Install-CroWSL.ps1 -Distro Ubuntu -NonInteractive -ConfirmShutdown
# Use an existing cache without populating it:
.\Install-CroWSL.ps1 -Distro Ubuntu -ImageCacheDirectory 'D:\WSL\image-cache' -PopulateImageCache $false
# Optional corporate connectivity endpoints (HTTPS only):
.\Install-CroWSL.ps1 -Distro Ubuntu -RepairCertificates -TestUrls @('https://registry.npmjs.org/-/ping', 'https://github.com/')
```

This targets an **existing Ubuntu WSL2 distribution**. Creating/importing distributions
is deliberately manual: use `wsl --install -d Ubuntu`, complete its non-root user setup,
and install the minimum prerequisites `python3`, `openssl`, `curl`, and `ca-certificates`
before running this script. The script does not install packages or initialize Podman,
images, workspaces or instances. Run `crowsl crow` as the normal Linux user afterward.
A distribution whose launch user is root is rejected rather than silently reset.

The Windows installer configures the shared bundled image cache at
`C:\WSL\crowsl\image-cache`. It creates the directory on Windows when population is enabled
(the default), so later setup can mount just that directory. The installer does not build
or import an image. Set `-ImageCacheDirectory ''` to disable the cache for the distro.
Reinstalling preserves the cache settings unless you supply an override.
See [bundled image cache](images.md#bundled-image-cache).

All transport is Windows -> `wsl.exe` using public base64 stdin; Linux Windows interop
and Windows drive automount are not required. The single installation manifest is
validated, transferred to a fresh staging directory and passed to `crowsl install` as
root. Staging is cleaned in `finally`. Normal installation then merges `/etc/wsl.conf`:

```ini
[boot]
systemd=true
[interop]
enabled=false
appendWindowsPath=false
[automount]
enabled=false
mountFsTab=true
```

The existing non-root launch user is persisted under `[user] default=...`; unrelated
settings, hostname and comments are preserved. Ambiguous duplicate sections or keys
fail rather than guessing. Changed configuration gets a private backup alongside the
file. Fresh installations restart the selected distribution when that configuration changes.
Updates/reinstalls of an existing CroWSL installation use the running distribution to install
files and run checks, then leave it stopped after staging cleanup, even on failure. There is no
initial shutdown; a configuration change may still require a restart during installation. If it was running
when the installer began, shutdown requires confirmation (default No), warning that **all processes
in that distribution**, not just CroWSL agents, will stop. Declining cancels before staging or
application/configuration writes. Scripts use `-NonInteractive -ConfirmShutdown`; `-NonInteractive`
alone rejects a running target update. Other distributions are never terminated. Certificate-only
repair does not use this update shutdown flow.

Reopen WSL afterward and run `crowsl upgrade`. The framed login notice remains until installed images and all instances
have been reconciled successfully; see [upgrading](upgrades.md).

During installation, the restarted target must actually have systemd as PID 1, no enabled WSLInterop binfmt handler, no broad `/mnt/<drive>` Windows mounts,
no Windows drive paths in PATH, and a working installed CLI. Explicit workspace mounts
are not prohibited. An unchanged file with stale live settings fails verification;
restart that target explicitly and rerun, rather than treating it as PASS.

## Choosing a distribution

For manually imported CroWSL distributions, use a separate install directory such as
`C:\WSL\crowsl\dists\Ubuntu-CroWSL`. Keep the shared image cache beside `dists` under
`C:\WSL\crowsl\image-cache`. WSL export archives can live under `C:\WSL\templates`.
The installer selects the distro by its registered name, regardless of its install directory.

Use a dedicated Ubuntu WSL2 distribution: CroWSL disables broad Windows-drive automount
and Windows executable interoperability there. If `Ubuntu` is already used for other work,
create or import a separate Ubuntu distribution first; see [Microsoft's WSL guide](https://learn.microsoft.com/en-us/windows/wsl/install).
Substitute its registered name in `-Distro NAME` and `wsl -d NAME` throughout setup.
Without `-Distro`, the installer lists registered distributions and asks you to select one,
even if only one exists. Enter `q` (or leave the answer empty) to cancel before any target changes.
It does not assume that a distribution is suitable based on its name: the selected target
must still pass the Ubuntu, WSL2 and non-root-user checks.
For unattended runs, pass `-Distro NAME` to skip the prompt.

## Setup notes

The installer stages public files in a private `/var/tmp/crowsl-provision.*` directory
so they survive the WSL restart that applies configuration changes. It removes that
directory on completion or a handled failure; `/tmp` is unsuitable because Ubuntu may clear it at boot.

You may need administrator privileges to enable WSL or restart Windows when prompted.
Linux setup uses `sudo` for system operations; run `crowsl crow` as your normal user, not root.
Corporate environments can require additional network/proxy configuration: importing certificates
alone does not solve every corporate connectivity restriction.
Before updating an existing setup, read the [upgrade policy](upgrades.md). Pre-publication candidate
versions have no upgrade-compatibility guarantee; the first published release establishes the baseline.

## Certificate scope

Windows trusted Root and Intermediate CA stores are enumerated for CurrentUser and
LocalMachine. Only self-signed root candidates may be promoted to Linux trust anchors. Candidates must have CA BasicConstraints, current validity and a valid
Windows trusted X509Chain (signatures, chain policy and validity). Revocation checking
is not performed during bootstrap because it would depend on the network being
repaired. Only **public DER certificates** are exported, never private keys.

Linux independently validates DER parsing, CA constraints and validity. Curl probes
report DNS, connect, timeout, TLS and HTTP outcomes separately. Only TLS failures trigger
candidate testing: already Linux-trusted certificates are excluded, a temporary combined
bundle must demonstrably repair the affected URLs, and greedy removal reduces it to an
inclusion-minimal useful set. This may perform multiple HTTPS probes when many Windows
CAs are not already trusted by Ubuntu. Intermediate CAs are not promoted to trust anchors; incomplete server chains that cannot be repaired
with a trusted root fail diagnostically rather than weakening chain validation. Selected CA files are named by SHA-256 fingerprint
under `/usr/local/share/ca-certificates/crowsl/`; unrelated/system certificates are not
removed or replaced. No temporary certificate glob is ever installed.
`update-ca-certificates` runs only when selected certificate files change. The resulting
system CA bundle is atomically copied to `/var/lib/crowsl/ca/ca-certificates.crt` for
read-only container propagation. Trust remains system-managed; TLS verification is never
disabled. A certificate-only repair does not reinstall files, rewrite WSL configuration,
restart WSL, or rebuild images. The bundle directory is mounted read-only, so atomic file replacement is visible inside existing containers.
Applications that cache trust may need a restart.

Installer HTTPS checks print readable per-URL results and a certificate-trust summary.
When a non-certificate failure occurs, they summarize how many configured endpoints
were reachable. If none were reachable, check this WSL distribution's network and
host firewall or proxy settings. If only some failed, the endpoint-specific problem
may be temporary; wait briefly and retry. These probes test HTTPS reachability, not
provider sign-in or authentication.
For scripted diagnostics, `provisioning/certificates.py --json` emits JSON lines;
`--check-only` keeps the same exit codes (0: reachable, 1: non-trust failure, 2: TLS failure).

HTTP 401/403/404 responses prove that TLS/HTTP connectivity worked, not successful API
authentication. Copilot's root endpoint can return such a response. Probes do not claim
that coding agents or corporate authentication are working. Certificates unrelated to
these test endpoints will not be imported; supply representative `-TestUrls` as needed.

## Validation

Verification runs as the configured user directly through `wsl.exe --exec`, not
through `sudo` or a shell that clears the environment. It checks the required
configuration, systemd, Windows PATH entries, broad drive mounts, and the absence
of a `WSL_INTEROP` session variable in that fresh launch. WSL2's enabled
`/proc/sys/fs/binfmt_misc/WSLInterop` handler is VM-wide, not evidence that this
distribution permits interop. See [WSL interop documentation](https://wsl.dev/technical-documentation/interop/)
and [WSL's per-launch session implementation](https://github.com/microsoft/WSL/blob/master/src/linux/init/init.cpp).
These are configuration/runtime-signal checks, not an attempted Windows executable
launch or proof of a Windows containment boundary. Do not disable the shared binfmt
handler to satisfy this check; that can affect other distributions.

`python3 -m unittest discover -s tests -p test_provisioning.py` runs offline temporary-file
and mocked-process tests. `python3 -m unittest discover -s tests -p test_installer_selection.py`
tests interactive selection with a fake WSL command when `pwsh` is available (otherwise skipped).
`tests/wsl/provisioning-smoke.ps1 -Distro <DISPOSABLE> -AllowProvisioning`
is an explicit opt-in live Windows/WSL test: it provisions twice, checks unchanged
configuration/default user, and checks certificate-only repair leaves application/config
ownership untouched. It requires network access and mutates that named distribution.

The Linux development environment cannot run Windows PowerShell, enumerate real Windows
certificate stores or boot WSL. Those checks remain **NOT TESTED** until the opt-in test
is actually run on the intended Windows target. No container-runtime PASS is implied.

### Login header and Ubuntu maintenance notices

Installation adds a system-wide `crowsl-ubuntu.sh` profile hook, before Ubuntu's
`update-motd.sh`. On Ubuntu it sets `MOTD_SHOWN` to mark the welcome display as
handled by CroWSL. No `.hushlogin` files are created, Ubuntu files are not replaced,
and APT, unattended updates, PAM and SSH settings are unchanged. This targets the
once-daily WSL shell welcome, not every possible login mechanism.

The interactive Bash terminal header shows an **Ubuntu maintenance** section only
when local Ubuntu state reports available package updates, updates that could not
be installed automatically, or a required restart. It reads the existing
`/var/lib/update-notifier/updates-available`,
`/var/lib/unattended-upgrades/kept-back`, and `/run/reboot-required` files; it does
not run MOTD scripts, refresh APT, contact the network, or write files at login.
Notices recur on each interactive login until their source state clears.
Update counts are cached, may be stale, and currently recognize Ubuntu's English
count formats. Missing/unreadable state is skipped, not evidence of a healthy
system. No extra notifier packages are installed. Routine statistics, news,
subscription promotions and release-upgrade advertisements are omitted.

To restore Ubuntu's normal welcome display, remove only CroWSL's suppression link:

```bash
sudo rm /etc/profile.d/crowsl-ubuntu.sh
```

Start a fresh WSL session (existing shells retain `MOTD_SHOWN`). Reinstalling
CroWSL restores its managed link. The CroWSL header remains enabled.
