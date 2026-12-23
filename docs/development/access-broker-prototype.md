# Access broker prototype

This issue branch contains experimental Git capability primitives, not a usable
`crowsl access` feature. The design is intentionally instance-scoped and keeps
credentials on the WSL side. The current modules validate exact target, operation
and branch grants; persist configured and explicitly applied policy separately;
frame bounded bundle requests; and preserve dirty agent worktrees by importing
fetches into `refs/crowsl/incoming/...`.

## Current gaps

There is no `crowsl access` command, credential setup or store, running host
service, trusted instance-profile adapter, Quadlet socket mount, runtime lifecycle
integration, Pi command registration, or configured Git/GitHub/Gitea operation
handler. The service and client modules are test primitives and are not connected
to an instance. A user cannot enable this capability from CroWSL yet.

The remote Git worker shares the WSL host network namespace. Its exact configured
HTTPS URL, Git protocol restrictions and disabled redirects constrain ordinary
Git behavior, but they do not enforce CroWSL's public-address filter. DNS is not
pinned, private resolved addresses are not rejected, and an untrusted Git process
could reach beyond the selected target if exploited. The broker repository has no
total disk quota. A 2 MiB bundle cap excludes many normal repositories. These are
implementation blockers for a supported service, even though the feature is
opt-in.

## Evidence, 2026-12-23

- `tests/test_access_*.py`: 76 tests passed in the disposable Ubuntu WSL2 lab.
- `bash tests/run.sh`: 498 tests passed, 33 PowerShell-dependent checks skipped.
  The suite ran in `/home/wsl/access-suite`, assembled from the issue-branch
  source plus the experimental access modules and manifest.
- The Pi fixture experiment on `crowsl-git-poc-296fd415` exchanged bundles through
  a temporary host socket and pushed/fetched a temporary branch in the private
  test repository; it removed the branch afterward. That experiment used a
  separate fixture handler, not `network/access_remote.py` or a shipped service.
- Standard package generation completed. It validates the runtime manifest and
  archive; it does not make the feature usable.

These results validate protocol, policy, state, bundle, broker and client
primitives. They do not establish an integrated feature or private-network safety.
