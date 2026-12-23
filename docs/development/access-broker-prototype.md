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

## Additional prototype work

A candidate filtered remote transport was evaluated on the disposable WSL lab.
Bubblewrap's rootless network namespace rejected the attempt to enable loopback
with `EPERM`, so the proposed local HTTP proxy adapter could not start. The
candidate was not retained in the runtime module; `access_remote.py` still uses
host networking and must not be wired to an instance. A transport compatible with
rootless WSL and its direct-network isolation remains necessary.

Experimental configuration and credential helpers and an operation handler are
present as unconnected modules. Credentials are bound to an exact repository URL;
policy activation requires the trusted instance network profile. These modules
are not exposed through `crowsl` and do not start a service. The handler uses a
fresh private bare repository per operation, but has no total storage quota.

## Rootless Podman transport experiment

On 2026-12-23, `tests/experiments/podman_access_transport.py` ran in the
`crowsl-git-poc-296fd415` Ubuntu WSL lab with the existing Pi image. A rootless
`podman run --network none --userns keep-id` container connected to its local
proxy; direct TCP to 1.1.1.1:443 failed with errno 101. The host relay rejected
an example.com request and forwarded a github.com:443 request to a resolved
public address. `git ls-remote https://github.com/git/git.git HEAD` completed
through the relay with TLS inside the container. This was an unauthenticated
read; private GitHub credentials, push, Gitea, denial races, resource limits,
container cleanup on failure and the shipped worker were not exercised.

This supports a Podman-based worker as a direction; it does not change the
existing host-networked worker or validate the complete broker boundary. The
experiment uses an existing Pi image and a research relay. Production would need
a trusted pinned worker image, bounded relay and storage, scoped credentials,
trusted instance policy integration and lifecycle handling.

A standalone experimental relay now enforces a canonical host and port, filters
DNS results to public addresses and connects to the selected numeric address.
It bounds concurrent clients, headers, DNS/connect time, connection lifetime and
bytes, and removes only its own socket. The relay is not yet connected to the
Podman experiment or the remote worker; fixture tests do not establish end-to-end
broker safety.
