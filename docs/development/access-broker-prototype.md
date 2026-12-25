# Access broker development evidence

The issue branch implements an experimental opt-in Git access broker. The broker
validates applied per-instance grants and the current network profile, then uses a
private temporary repository and a dedicated rootless Podman worker. The worker
has `Network=none`; a per-operation host relay resolves and connects only to a
public address for the configured HTTPS host. Credentials are stored in private
WSL files and mounted only into the worker for the operation.

## Disposable WSL checks

On 2026-12-23, `tests/experiments/podman_access_transport.py` demonstrated a public
GitHub read through a fixture relay, with direct container egress and an unapproved
host denied. A Bubblewrap alternative could not bring up loopback in the rootless
lab and was not retained.

On 2026-12-24, in `crowsl-git-poc-296fd415`, the dedicated worker image was built
using the managed CA and the broker fetched the public `octocat/Hello-World` master
branch. A real CroWSL Pi instance, using its own socket, first fetched with a copied
client and then with the client included in a rebuilt Pi image. An ungranted
branch was denied, disabling access denied the previously granted branch, and an
offline recreation had no access endpoint. No Pi provider login was performed.

On 2026-12-25, at host source commit `4214af6` in the same disposable distro, a uniquely
tagged derived Pi image containing the access client completed an authenticated private
GitHub push and fetch through the real Pi-instance socket. The pushed commit was fetched back
into a dirty worktree without changing its existing files. The exact temporary branch was
removed and verified absent afterward. This validates private GitHub Git access only; no Pi
provider login was performed.

The full candidate suite ran 560 tests with 33 skips (including PowerShell-dependent
checks and a Node.js-dependent check). The
optional `tests/experiments/access_integrated_github_lab.py` targets the private
test repository and requires a separately supplied token.

## Remaining validation and limits

Gitea, upgrades, and a real corporate CA remain untested.
The 2 MiB bundle limit excludes many normal histories. The temporary broker
repository has no per-request total disk quota; a worker can read the credentials
mounted for its operation, and its hostname-scoped relay cannot inspect encrypted
repository paths. Provider credentials should therefore be scoped to the intended
repository and permissions. These observations are not a security certification.
