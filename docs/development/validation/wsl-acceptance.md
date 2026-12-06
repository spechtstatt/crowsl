# CroWSL acceptance tests on WSL2

On Windows, run `tests\Invoke-CroWSLTests.ps1` from a source checkout or an extracted
CroWSL test distribution. The runner presents the available tests and asks before it
creates or changes disposable WSL distributions. It supports Windows PowerShell 5.1
and PowerShell 7. The test distribution adds contributor tools to the standard payload
and can also be installed normally.

## Set up the test inputs

1. Place the extracted CroWSL packages in versioned directories under `C:\WSL\crowsl`,
   such as `crowsl-0.2.3`. The menu also offers the package the runner shipped with.
2. Start the runner. On first launch it creates `test-config.json` from the example,
   shows its path, and groups missing inputs by the steps needed to make tests available.
   Both the source checkout and the test distribution use
   `C:\WSL\tests\test-config.json` by default. Use `-Config` to select another
   file, including a config kept in the earlier location under `C:\WSL\crowsl`.
3. Set `ubuntuImage` and `ubuntuUser`. The Ubuntu WSL2 export must already have the
   matching non-root default user, subordinate UID/GID ranges, and the
   installer prerequisites listed in the [provisioning guide](../../provisioning.md).
   For example, prepare a plain Ubuntu distro through its first user setup and make
   sure `/etc/wsl.conf` sets that user as the default before exporting it. Set
   `ubuntuImageSha256` to pin the input image.

By default, finished exports go under `C:\WSL\templates\crowsl`, disposable distros
under `C:\WSL\instances`, the image cache under `C:\WSL\crowsl\image-cache`, and disposable
Windows workspaces and reports under `C:\WSL\tests`. Restoring a template requires its recorded workspace path.
The runner creates that fixture if needed. Keep different runs using the same
workspace or browser ports sequential, including any paused login run with a
browser service that is still active.

### Enable passwordless sudo for first setup

**First crow** and **Full validation** check passwordless sudo on the imported
Ubuntu copy before installing CroWSL. First setup also runs `sudo -v` before
mounting the workspace. By default, `sudo -v` can prompt if another matching
rule (such as Ubuntu's `%sudo` rule) requires a password. Use a separate
test-only Ubuntu export because this configuration grants the specified user
unrestricted passwordless sudo.

1. Open a disposable Ubuntu copy as the user configured in `ubuntuUser`. Check
   the username with `whoami`. If the preflight failed, the runner prints a
   command to open the test copy it already imported.
2. Run `sudo visudo -f /etc/sudoers.d/crowsl-test` and add the line below.
   Replace `tester` with the Linux username.

   ```sudoers
   tester ALL=(ALL:ALL) NOPASSWD: ALL
   ```

   Then remove the test user from Ubuntu's password-bearing `sudo` group. The
   explicit rule above retains unrestricted passwordless sudo for this dedicated
   test archive while ensuring `sudo -v` does not also match `%sudo`.

   ```bash
   sudo gpasswd -d tester sudo
   ```

3. Save and verify that both running a command and refreshing sudo credentials
   work without a cached password. Continue only if both checks pass.

   ```bash
   sudo -n -k -- /usr/bin/true && sudo -n -k -v && echo "Both sudo checks passed"
   ```

4. Exit the WSL shell. In PowerShell, replace `Ubuntu-Test` with the name of that
   disposable WSL distribution and export it to a new file.

   ```powershell
   wsl.exe --terminate Ubuntu-Test
   wsl.exe --export Ubuntu-Test C:\WSL\templates\ubuntu-test.tar
   ```

5. Set `ubuntuImage` in `test-config.json` to the new archive. Update
   `ubuntuImageSha256` if it was set, or clear it. Then rerun the test.

The standalone **WSL provisioning** test can use the original export. If you
run `crowsl crow` manually in an interactive WSL shell, you can enter your
ordinary sudo password at its prompt.

## Choose a test

- **Source tests** runs the existing `bash tests/run.sh` in Ubuntu. Choose the matching
  checkout or test distribution. Install optional tools such as Linux PowerShell in
  the source-test fixture if you require their suites. The source test output identifies
  applicable skips.
- **WSL provisioning** exercises the packaged Windows installer and checks the live
  distro and repeat installation. The suite begins with WSL2 and an importable Ubuntu
  export. For the interactive first-run prompt path, run the installer and `crowsl crow`
  interactively on a separate disposable copy before a release.
- **First crow** runs provisioning once and branches into clones for the selected
  variants. It exercises scripted `crowsl crow` and credential-free checks. With
  `-ExportTemplates`, it exports each passing setup and runs checks on a fresh import
  before publishing the template's metadata.
- **Existing setup / final template** imports a selected template and checks saved
  settings, running isolation, a Windows-visible workspace write, lifecycle, and
  persistent state. Browser variants get a loopback HTTP request from Windows. Use
  the [browser-image procedure](https://github.com/spechtstatt/crowsl/blob/main/docs/development/validation/browser-images.md)
  for interactive Windows browser checks.
- **Logged-in setup** asks for a restricted provider profile and creates a private
  test distro. Complete Pi login and model selection there. Resume by run ID to test
  local startup. A real Pi Terminal provider request requires separate opt-in. For
  Pi WebUI streaming/cancellation and Paperclip Pi-local execution, use the
  [browser-image procedure](https://github.com/spechtstatt/crowsl/blob/main/docs/development/validation/browser-images.md)
  on that private distro. Never export a
  logged-in distro as a reusable test template.
- **Upgrade** pairs a template from a supported released version with a candidate
  package. Create the baseline by running First crow with the released package and
  template export enabled. The upgrade test uses the documented Linux file installer
  to preserve the running-instance test condition, then runs `crowsl upgrade`. It
  checks running and stopped instances and seeds local synthetic auth/state for
  preservation checks without requiring provider access. The [upgrade guide](../../upgrades.md)
  describes the compatibility contract.
- **Full validation** runs matching source tests first, then provisioning, first crow
  and existing checks for the selected variants. Select login and upgrade separately.

Examples for scripted runs from Windows:

```powershell
.\tests\Invoke-CroWSLTests.ps1 -Stage first -Version 0.2.3 -Variant pi -ExportTemplates -AllowWsl
.\tests\Invoke-CroWSLTests.ps1 -Stage upgrade -Template C:\WSL\templates\crowsl\crowsl-0.2.2-pi-0123456789ab.tar -Version 0.2.3 -AllowWsl
.\tests\Invoke-CroWSLTests.ps1 -Stage resume -RunId 0123456789ab -LiveProvider -AllowWsl
```

Use `-Version` with a version, a unique fingerprint prefix, or an extracted package
directory. For checks on a registered disposable distro created by the runner, pass
`-Distro` to Source tests or Existing setup. For Existing setup, also select the
template that describes its version and workspace. To run checks directly in WSL
on a disposable fixture, see `bash tests/wsl/acceptance.sh --help`.

## Cache and reports

Paperclip uses `-Build cached` by default. On a miss the runner pulls the pinned upstream
image and saves a compressed snapshot of the normal user's rootless Podman store to
the Windows cache. This preserves the repository digest for multi-platform images;
an OCI archive of only the selected platform cannot preserve that relationship. On a
hit the runner verifies the archive checksum and its architecture, Podman/storage,
UID and subordinate-ID compatibility metadata before restoring it into the empty
store. The cache is never mounted into WSL. The exact pinned reference must resolve
both before a snapshot is published and after one is restored. Use the explicit cold
opt-out when validating the upstream download path without retaining a snapshot.

Each run writes `run.json` with the selected inputs, generated distro names, and
step outcomes. A successful check can coexist with unrun or blocked checks, which
are recorded separately. Failed and paused runs remain available for diagnosis.
For unattended scripted execution, use `Invoke-CroWSLTestSupervisor.ps1`. It closes
standard input, writes full stdout and stderr logs, and maintains a compact JSON state
file for monitoring without repeatedly loading build output.
Use `-Cleanup` to unregister only distros created in a successful invocation.
Failed tests unregister their run-owned distros automatically. Templates, workspace fixtures,
and private login distros retained for sign-in are not removed.
Paused runs retain their disposable distros for sign-in. When a paused run or an older failed run is
no longer needed, clean it explicitly using its report ID:

```powershell
.\tests\Invoke-CroWSLTests.ps1 -Stage cleanup -RunId 0123456789ab -AllowWsl
```

This reads the run report and unregisters only validated `crowsl-test-<run-id>-...` distributions
recorded there. Already-absent distributions are reported and skipped. Templates and workspace
fixtures are not removed.
