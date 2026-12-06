# Application file installer

`crowsl install [--source DIR] [--prefix /opt/crowsl] [--bin-dir /usr/local/bin] [--profile-dir /etc/profile.d]`
installs application files, not Ubuntu packages, images, user configuration, or services.
Python 3 is required. The CLI handles elevation; the installer itself never invokes sudo
or sources configuration. `--help` lists options. Downgrades require `--allow-downgrade`.

`install-manifest.txt` is the single runtime file list. Blank lines and whole-line `#`
comments are allowed. Entries must be unique relative paths to regular source files;
absolute paths, traversal, backslashes and symlink components are rejected. Tests,
Windows provisioning and contributor documentation are not Linux runtime files.
Files beginning with a shebang receive mode 0755; all others receive 0644.
The installer creates command symlinks for manifest-listed launchers, refusing unrelated
existing commands. The source and destination trees must not overlap.

Installation also links `/etc/profile.d/crowsl.sh` to the packaged login header
(`--profile-dir` overrides that directory for staging/testing). Interactive Bash login
shells with terminal output show the crow artwork, installed version and quick command
hints. Noninteractive shells, redirected output and other shells remain quiet. The hook
never loads user configuration or starts agents. Existing unrelated profile hooks are
not overwritten; remove a conflict only after reviewing/backing it up. The normal
`crowsl` overview remains text-only. Reinstall CroWSL to add the hook to an existing
installation, then open a new WSL login session.

The prefix's `.crowsl-install.json` records version and SHA-256 ownership baselines.
Upgrades preserve modified tracked files (including code) and pre-existing configuration,
with warnings; preserved code may therefore remain older than the requested release.
For a conflict, review and back up the local file, then remove it and rerun installation
to accept the packaged version. Pre-ownership application files outside `config/` are
updated in place. Unknown files are never pruned. Obsolete owned files are removed only
when their content still matches the recorded baseline; modified obsolete files become
unmanaged. No Podman volume, workspace or user configuration directory is touched.

All manifest entries and destination conflicts are validated before writing. A per-prefix
advisory lock serializes installers; each file and the ownership record are atomically
replaced. This is not a whole-tree transaction: an I/O failure may leave some files updated;
rerun after correcting it. An interruption before the ownership record is committed can
cause updated files to be treated as local modifications on retry; review warnings.
Use trusted source/destination directories: this is not a defense against another process
maliciously changing directory components during installation. No WSL or service runtime
validation is performed by this command.
