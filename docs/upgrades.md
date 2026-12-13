# Upgrade policy

**The first published release establishes the supported upgrade-compatibility baseline** (currently planned
as 0.2.0). Future published releases must support safe upgrades from their documented supported versions
beginning with that baseline. Pre-publication candidates are not a supported migration source and carry no
backward-compatibility guarantee. This does not permit deleting unknown configuration or data, silently
expanding permissions, or resetting user state.

## What must survive an upgrade

- Instance names, workspace mappings and network preset selections.
- User-defined domains and effective permissions: no silent broadening.
- Provider settings, authentication/session state and persistent Podman volumes.
- Workspace contents and unrelated host/container resources.
- Existing image selections; image/application-state upgrades require explicit operator intent.

File installation must remain safe to repeat and recover from interruption. Runtime initialization must check
existing state rather than duplicate resources or unnecessarily restart working services. Incompatible settings
require a backup and explicit migration/warning, not silent replacement with defaults.

## Applying an application-file update

From a trusted new release package or source directory:

```bash
sudo bash ./crowsl install --source "$PWD"
```

This updates managed application files and command links, not packages, runtime services, instances, or volumes.
Then run `crowsl upgrade` to reconcile all instances, as described below.
Providers can move services to new hostnames or introduce features that require additional hostnames.
A CroWSL release can update the shipped presets for those changes. The installer reports version changes
and changed profile definitions and preserves each existing instance's applied rules. Use `crowsl network show NAME`
to review pending differences, then `crowsl network reload NAME` to apply the revised policy
to that instance.
Review preserved-local-file warnings and the release's migration notes. Any runtime or policy changes must be
explicitly applied and verified; do not assume file installation activated them. Back up important state first.

## Locally modified application files

The installer preserves locally modified managed files and reports conflicts. Preserved code may
remain older than the requested release. Review and back up each conflicting file, then remove it
and rerun installation to accept the packaged version. Do not delete user settings or volumes to
resolve application-file conflicts. Interrupted updates can leave a partial file update; correct
the reported failure and rerun, reviewing preservation warnings.

## Release and test discipline

1. At publication, preserve an immutable version tag and release artifact for the first published release and subsequent releases.
   Do not overwrite published artifacts or silently move their tags.
2. For each future release, test against a genuine supported previous release. Keep that reference external
   to the maintained source tree (for example an explicitly obtained release archive or separate checkout).
   Record the exact version/commit and checksum. Ordinary host-safe tests must not download code implicitly.
3. Exercise existing instances, custom policy layers, provider/authentication state, workspaces and volumes.
   Verify the CLI/proxy still work and restrictions remain enforced after updating.
4. Repeat install and initialization; check no duplicate resources, permission expansion, state loss, or
   unexpected service restarts. Test both running and stopped instances in a disposable target environment.
5. Report file-level, mocked and real WSL/Podman results separately. A clean installation is not an upgrade test.

`tests/test_upgrade.py` currently installs the current source with the real installer, seeds representative
user state, applies a **synthetic next-patch candidate**, and checks file/config preservation and repeatability.
It uses temporary paths, not real Podman volumes or running instances. This protects upgrade mechanics now;
it does not replace a real previous-release/runtime test when the next release is prepared.

## Upgrade the environment after installation

After installing the new application files, run as your normal Linux user:

```bash
crowsl upgrade
# Explicit confirmation for scripts:
crowsl --non-interactive --yes upgrade
```

This command checks **installed bundled images and all configured instances**; there is no
per-instance upgrade argument. It discovers managed older image tags as well as current tags,
so an existing Paperclip image can be upgraded even when you have no instances. It does not build
unused optional images; missing images needed by instances or by other images are built.
A host with no images or instances still records successful completion without building anything.
Every successful run reports `Successfully upgraded to CroWSL VERSION.` and lists any configured
instances with their current service status.

The login banner always shows the installed software version. With no saved instances or upgrade
state, it points to `crowsl crow` for first setup. Creating the first instance through
`crow` establishes the environment baseline before any optional start. Runtime-only setup
leaves first-instance setup pending.

An existing environment that needs reconciliation shows **CroWSL environment upgrade required**,
the last completed baseline version (`never` if no completion receipt exists or `unknown` if its
version is unreadable or invalid), and
`crowsl upgrade`. A current baseline and current instance receipts show `Environment up to date.`
The check is read-only: it reads receipts and configuration bytes but never sources configuration,
launches Podman or probes applications. It notices release/same-version source changes and saved
global settings changes; external Podman image changes are checked when `upgrade` runs, not at login.
An unsuccessful/partial upgrade never replaces the last whole-environment completion receipt.

### How the delta is decided

- **Release identity:** installed manifest content, including VERSION. This controls completion
  notices, not image rebuilds or automatic container recreation.
- **Per-image recipe identity:** each variant's local recipe/COPY inputs, effective Pi version,
  base reference, UID/GID and architecture. Stored as `io.crowsl.recipe` on built images and used
  as the portable cache key. Pi inputs include the shared development files. Pi Web and Paperclip
  incorporate the Pi base recipe identity, so a Paperclip-only change does not rebuild Pi/Pi Web;
  a Pi recipe change invalidates both child images. The identity does not depend on a concrete Pi
  base image ID, so matching recipes can be reused across Podman stores. Missing/old broad labels
  trigger a one-time rebuild. Changing only CroWSL VERSION does not rebuild images.
- **Instance delta:** desired concrete image ID, generated-unit/startup integration inputs,
  saved instance configuration and outstanding release migrations. Only changed/pending instances are
  recreated; a release-number-only update does not interrupt already reconciled instances.
- **Release migrations:** ordered steps live in `migrations/RELEASE/NNN_name.py`. A migration ID
  is its release directory plus step filename. The installed release runs all eligible, outstanding
  steps in release and filename order, including steps from releases skipped by the user. Each
  successful step is recorded in its existing environment or per-instance upgrade receipt; release
  numbers and image recipe changes do not stand in for migration completion. Do not remove published
  migration steps or reuse their IDs. Newer or missing recorded migrations fail before mutation.

Each step declares `SCOPE` (`environment` or `instance`), a user-facing `DESCRIPTION`, and
`is_satisfied(root, state, instance)`, `apply(root, state, instance)`, and
`validate(root, state, instance)` functions. The runner inspects actual persisted state, validates
before it records success, and records each completed step atomically. `is_satisfied` and `validate`
are read-only because the upgrade plan inspects state before asking for confirmation. An interrupted
or failed step is retried on the next `crowsl upgrade`; its `apply` function must tolerate a partially
applied state.
Steps can declare `BACKUP_PATHS` (state-relative paths, optionally computed from the root, state and
instance) for copies under `upgrades/backups/migrations/` before changes. Steps must preserve unrelated
settings, credentials and data. A changed image recipe never authorizes resetting or migrating
application data implicitly.

Fresh setup records an earlier step as satisfied only after that step's state inspection and
validation confirm its required layout. It does not apply an unsatisfied migration during normal
startup or first-instance setup. `crowsl upgrade` displays pending migration descriptions and asks
for confirmation before applying them. Environment steps run before instance reconciliation;
instance steps run with the affected service stopped. Legacy state without migration records is
inspected by each step and is migrated or recorded as already satisfied based on its real contents.
The existing instance schema field remains a format guard; persisted-data migrations use release step
IDs rather than increasing another schema counter.

Upgrade validates all image variants and rejects unsupported custom images, legacy unrestricted
networking and legacy published ports before changing instances. Resolve these explicitly first.
Preserved installation conflicts in application code must also be resolved before proceeding.
After confirmation it imports matching cached images or builds missing/outdated required images,
verifies their recipe labels,
and re-pins/recreates only instances whose image or runtime/configuration/migration delta requires it.
It never deletes volumes, shared workspaces, images or custom mounted data. Configuration backups
are stored under `~/.config/crowsl/upgrades/backups/RELEASE-ID/` (respecting `XDG_CONFIG_HOME`).

Only instances running when upgrade reaches them are restarted. Stopped instances remain stopped;
images/units are reconciled without claiming application readiness. Running instances must pass
the usual startup/setup checks before their upgrade is recorded. Restart intent survives an
interrupted upgrade. Rerun `crowsl upgrade` to resume; unchanged instances are skipped.
Do not edit instance definitions or run other lifecycle/image commands concurrently with upgrade.

This is not a whole-environment transaction or a database rollback mechanism. A failure may leave
some instances upgraded and others pending. Existing Paperclip companies/agents and selected
models are not rewritten; fresh-workspace Pi preparation follows the normal startup path.
Previously configured agents may still need their Pi local adapter selected manually.
Existing applied network permissions are preserved: upgrade does not call network reload or
authorize additional domains. Apply needed policy changes explicitly with the network commands.
Normal start commands do not automatically perform upgrades; the login notice remains until
reconciliation succeeds. No persisted application-data schema migration is introduced here.
