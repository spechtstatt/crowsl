# Proposed WSL capability broker

Status: investigation for [issue #40](https://github.com/spechtstatt/crowsl/issues/40).
This is a proposal, not an implemented feature. This branch also proposes the corresponding
limited change to the security contract in root `AGENTS.md`; it is not effective on `main`
unless that change is merged.
Git and forge operations are the first motivating use cases. Future capabilities could
include another version control system or transfer of a selected artifact to a configured
server; this document does not approve or implement those operations. Pi model-provider
login remains outside this work and continues to use the existing instance-local Pi workflow.

## Existing boundary and proposed exception

Instances use `Network=none` and a host HTTPS CONNECT proxy with a separate socket and
applied domain policy per instance. The proxy permits only approved hostnames on port 443
and filters non-public addresses. Offline instances have no proxy socket. See
[architecture](../architecture.md), [network access](../network.md),
[`network/proxy.py`](../../network/proxy.py) and [`lib/instances.sh`](../../lib/instances.sh).
The proxy is not an authorization service for host actions.

The previous root `AGENTS.md` prohibited mounting a host control socket or generic network
tunnel. This branch proposes an explicit exception for a dedicated per-instance `crowsl access`
endpoint with named operations, configured targets and an applied policy; the prohibition on
general host control sockets and tunnels remains. The change requires review and does not
weaken the HTTPS proxy or itself enable private-network access. An `offline` instance must not receive
external access through the broker, even when WSL-wide grants exist. Any future local-only
capability needs a separate review; it must not make external access available indirectly.

## Proposed model

The WSL user configures named connections, credentials, targets and operation grants once
for the CroWSL environment. Instances receive no forge tokens or private keys. An
agent-facing adapter translates its tool calls to a versioned broker protocol; MCP can be
one adapter, not the broker's trust boundary or a requirement for every image. The broker
identifies the instance from a dedicated endpoint, not from an instance name in the request,
authorizes a concrete operation and target, and invokes a capability implementation.

The common broker should provide typed and versioned request/result schemas, authorization,
execution limits, audit and lifecycle. Capability implementations declare their operations,
input constraints, target types and effects. Configuration references a named, user-configured
target rather than accepting arbitrary executables, commands, URLs or host paths. New
capabilities require their own implementation and security review; a generic arbitrary
command, HTTP request, raw socket or plugin installation interface would defeat the model.
There is no need to implement a third-party plugin framework in the first version.

An initial common WSL-wide grant may apply to enabled instances; represent the caller and
grant separately so that narrower per-instance grants can be added later. Per-instance
endpoints allow disabling and attribution but do not distinguish individual processes in a
container: any process with endpoint access can use its granted authority. A read-only socket
mount does not make the actions read-only. Project files, agent instructions and tool output
are untrusted and must never grant access. Provider-side repository permissions and branch
protection remain independently necessary.

## Configuration and usability

Follow the network workflow's user experience, not its domain-only policy format. A guided
setup should let a user select a supported connection type, authenticate on the WSL side,
select repositories and operations, review the resulting access, and explicitly apply it.
Offer clear status and diagnostics showing configured versus applied access and actionable
authentication failures. An interactive setup is a usability goal; command names, server
discovery and the authentication flows still need design and validation.

Use named, human-readable connection and target records for non-secret configuration; a
record refers to a credential by an opaque identifier, never its value. Reuse an existing
WSL-wide connection when appropriate. Keep configured definitions distinct from the applied
snapshot, as with network rules, so installation, ordinary starts and updates cannot silently
expand access. Enabling or broadening a grant requires an explicit user action; users can
inspect, change and revoke access. A standing grant authorizes agent calls without a separate
confirmation for each operation. Provider permissions, approved repositories and operations,
and protected branches bound that authority. Do not silently turn a failed operation into an
interactive approval request or expose a credential to the agent.

### Proposed paths and CLI

Mirror the existing `network` organization under `${XDG_CONFIG_HOME:-$HOME/.config}/crowsl/`.
For example, `access/connections/` could hold non-secret connection definitions,
`access/common` shared rules, `access/instances/NAME` instance rules and `access/active/`
applied snapshots. These names and file formats are proposals, not existing CroWSL paths.
Keep managed defaults separate from user files, preserve existing user data on upgrade, and
never place credentials under `shared/` or in policy snapshots. A WSL-only credential store
may use a separately protected location; its exact path depends on the selected backend.

An initial CLI family could be named `crowsl access` (the name remains open):

```text
crowsl access set [NAME]             # guided account, repositories and operations
crowsl access show [NAME]            # effective grants, rule paths and pending changes
crowsl access reload [NAME]          # apply edited rules explicitly
crowsl access accounts               # list and manage saved forge accounts
crowsl doctor access [NAME]          # diagnose status and access decisions
```

These are illustrative interfaces, not commands currently available. Follow the existing CLI
conventions for omitted instance names, named options, non-interactive behavior and disruption
of running instances. Guided setup should allow a WSL-wide connection to be reused, and let
users select which repositories and operations each instance gets. Later, an instance may refer
to a different connection or credential without changing the agent protocol. Never show a token
in output, prompt history, process arguments or configuration examples.

`access set` should offer an existing connection or guide creation of one, then let the user
choose permitted targets and operations before displaying and applying the effective grant.
It should also offer to disable access. Account sign-in or repository discovery can fail or
require a browser; explain the failure and allow retry without claiming an authenticated
connection. Provide named options for scriptable non-secret selections, but do not guess an
account, repository or operation in a non-interactive run. Never require secrets in arguments.
The exact command signatures and credential input mechanisms remain to be designed.
The account-management entry should support adding, inspecting, reauthenticating and removing
accounts without requiring an instance; introduce scriptable subcommands if needed. Identify an
account by provider and server as well as account name. Non-account future capabilities may
need a different management model without expanding the initial Git and forge scope.

Removing a connection must identify affected instances and must not silently broaden their
access or delete a credential shared with another connection or external tool. Define explicit
revocation and credential-deletion behavior, including a way to remove instance grants without
deleting the WSL-wide account. Show pending changes and locked or unavailable credentials without
revealing their values. Distinguish local configuration checks from explicitly requested remote
verification; routine status and startup must not modify a repository.

Network rules are additive, so an instance addition cannot narrow permissions already granted
to all instances. Do not copy that property blindly: if shared rules grant access to repository A
for every enabled instance, an instance-specific list alone cannot restrict another instance to
repository B. Define the shared rules' exact inheritance and narrowing semantics before
implementation, show the resulting effective grants and require explicit application of any
expansion. Prefer an empty common grant by default. Offline overrides all external grants.
Provider-level permissions limit the whole credential; CroWSL rules further limit the actions
that each instance can request, but cannot make an overprivileged token safe if the broker or
host is compromised.

### Lifecycle integration

- `crowsl crow`: after the instance and its network choice are known, optionally offer access
  setup for an online instance. Declining leaves it without broker grants and shows how to
  configure access later. Re-running `crow` preserves existing grants and credentials without
  silently broadening them. Runtime-only and non-interactive setup must not prompt or invent access.
- `crowsl create`: after choosing the network profile, offer the same optional access setup. Reuse
  existing WSL-wide connections. For offline, skip external access setup and provide no external
  broker access. The existing start question and start flags remain independent of access setup.
- `crowsl start` / `restart`: use only already-applied grants; do not prompt for new permissions
  or silently apply pending edits. Report a locked store or unavailable broker accurately; determine
  when it should block startup rather than automatically preventing an otherwise usable instance
  from starting. Disclose and confirm disruption if adding or removing an endpoint requires it.
- `crowsl network set` / `reload`: switching to offline must disable external broker access even
  when credentials and rules remain stored. Switching back online must not silently activate
  permissions not already explicitly granted. Specify atomic transition and failure behavior so
  failure cannot leave stale broader access.
- `crowsl delete`: delete the instance's own policy and runtime endpoint with its existing confirmed
  deletion flow. Preserve WSL-wide connections and credentials used by other instances; determine
  and disclose the fate of an unreferenced instance-specific credential explicitly.

## Grants, lifecycle and audit

- Start disabled, with no operations or targets granted. Explicitly enable the service and
  approve each new or broadened WSL-wide grant; show effective operations and targets before
  activation. Ordinary startup, image updates and reconnects must not enlarge active grants.
- Store desired and applied capability policy separately from hostname policies. Validate a
  versioned snapshot, reject unknown operations or malformed targets, and fail closed on missing,
  stale or unavailable authorization. Revocation must prevent new requests; define and test how
  to cancel or complete operations already running. A capability is not implicitly authorized
  by an allowed network hostname.
- Bind each endpoint to one instance in host-controlled state; never expose another instance's
  socket or a shared parent. Protect host-side configuration, secrets and endpoint creation from
  containers. Enforce message and output bounds, timeouts, concurrency limits and per-operation
  validation. Restrict service authority and isolate workers; the precise OS isolation remains
  to be prototyped, not assumed from a separate process or Unix permissions alone.
- Record caller instance, operation, configured target, grant revision, result and a request ID,
  without tokens, private keys or sensitive request/response bodies. Audit data must itself have
  bounded retention and access. Distinguish an operation rejected before execution from one with
  an unknown outcome after a timeout; do not automatically repeat writes. Reconcile remote state
  before retrying and use idempotency mechanisms where supported.
- Credentials stay in a host-side store available only to the execution component that needs
  them. Prefer an established OS credential store when it is available to the WSL service,
  supports the intended unattended lifecycle and can be verified on the target. WSL may not
  have an unlocked desktop keyring; do not assume one exists. Evaluate a user-owned,
  permission-restricted WSL credential file as an explicit fallback. It protects against
  container access only if neither the file nor a way to read it is exposed to the container;
  it does not protect secrets from other processes running as the same WSL user or a compromised
  host. Do not claim that encrypting a file with a key stored alongside it adds such protection.
  Document backup, deletion, rotation, unattended startup, store unavailability and recovery.
  Never embed secrets in repository files, tool schemas, workspace files, logs or command-line
  arguments. Redact errors and redirects, and never forward credentials to an unapproved
  destination. Avoid exposing token values in environment variables to untrusted workers.

### Credential management candidates

Evaluate established credential tools before adding a custom store. Storage, sign-in and
authorization are separate concerns: the broker must enforce its own operation and target
grants even when a tool securely stores a more powerful credential. Candidate backends:

| Candidate | Benefits | Constraints to verify |
| --- | --- | --- |
| Secret Service provider, such as GNOME Keyring | Existing Linux secret-store interface usable for forge tokens | Headless WSL needs a session bus, provider and unlocked collection accessible to the service; availability and unlock lifecycle must be tested. See [headless Secret Service guidance](https://github.com/git-ecosystem/git-credential-manager/blob/main/docs/secretservice-headless.md). |
| `pass` with GPG | Established encrypted, file-backed secret store usable without a desktop | Requires key setup and an unlock strategy; unattended availability after reboot or expiration is not automatic. See [GCM credential-store documentation](https://github.com/git-ecosystem/git-credential-manager/blob/main/docs/credstores.md). |
| Git Credential Manager (GCM) | Established HTTPS Git authentication and provider sign-in experience | GCM is not itself a universal secret store: Linux requires a configured backing store. It supports HTTP(S) Git, not SSH, and forge API token use requires separate integration and scope checks. See [GCM](https://github.com/git-ecosystem/git-credential-manager) and its [credential stores](https://github.com/git-ecosystem/git-credential-manager/blob/main/docs/credstores.md). |

Windows Credential Manager is another possible integration, but CroWSL disables broad Windows
interop and drive automount. Do not rely on Windows Git or relax those boundaries without a
separate design decision. Compare setup complexity, credentials shared with ordinary WSL
processes, permissions, backup, token rotation, revocation, startup after WSL restart, locked
store behavior and real-target availability. SSH keys and host-key verification need their own
design. A credential store that needs unlocking may require an explicit one-time user action;
it must fail clearly when locked rather than prompting the agent or silently changing stores.
Choose a supported default only after these checks; do not build a new vault by default.

## First capabilities

| Capability | Candidate operations | Scope to authorize |
| --- | --- | --- |
| Forge read | List/read issues, milestones, labels and pull requests | Named forge account and repository |
| Forge write, later | Create/update issues, apply labels, open/update PRs | Named repository and operation; provider permissions still apply |
| Git fetch | Fetch from a configured remote | Repository, remote and permitted refs; fetch mutates local Git objects and refs |
| Git write, later | Push a specified branch | Repository, remote and permitted destination refs |

GitHub and Gitea backends should map the common intent to their own APIs, credential
scopes and supported features; report unsupported operations rather than assuming parity.
An HTTPS endpoint behind Authelia may require a separately configured approved route; Git
SSH access alone does not provide API access. Provider permissions are not interchangeable:
check the exact endpoints and permissions for each server version. Forge responses can contain
untrusted text and must not be interpreted as instructions or authority.

An eventual artifact-transfer capability would need a separate policy for its named source
artifact, fixed target, destination path, overwrite behavior, integrity and partial failure.
It must not inherit Git or forge permissions. Transfer or deployment is outside this investigation.

## Git transport investigation

The shared workspace and its `.git` directory are agent-writable. Git itself warns that
untrusted repository configuration and hooks can execute shell commands; running a host Git
command directly in such a checkout is therefore not an acceptable initial design. See
[Git security guidance](https://git-scm.com/docs/git#_security). Disabling global config
does not disable repository-local config, and individual command-line hardening switches are
not a substitute for a confinement boundary.

| Approach | Benefits | Unresolved risks |
| --- | --- | --- |
| Host-side Git with isolated broker-managed repository | Host credentials and approved remote stay outside the instance; operations can be narrow | How to safely import/export objects and refs from the agent checkout; untrusted Git object parsing, sandboxing, disk limits, synchronization and credential exposure to workers |
| Container-side Git with brokered transport | Preserves ordinary local Git workflow and keeps workspace parsing inside the instance | A general credential helper or tunnel can give broad reusable authority; transport must enforce target, operation and ref limits without returning secrets |

Prototype both with disposable repositories and fake credentials before choosing. Prefer a
broker-owned isolated repository and constrained object/ref exchange for the first candidate,
but do not treat it as safe until its isolation and object transfer are demonstrated. Explicitly
define how the selected local commit reaches a broker-owned repository and how fetched objects
and refs reach the instance without trusting its `.git` configuration. Fetch and applying changes
to a working tree are different actions: do not automatically merge, reset, overwrite local
changes or execute hooks. Define non-fast-forward pushes, force pushes, ref deletion, submodules,
Git LFS, redirects, SSH host-key verification and concurrent modifications explicitly; keep
unsupported cases rejected rather than silently granting them.

On 2026-12-23, a disposable WSL distribution imported from the user's Ubuntu base template
ran a benign local fixture: a one-commit Git bundle was verified and fetched into a separate
bare repository, and the commit IDs matched. This confirms only a basic data-transfer path;
it did not test a hostile checkout or bundle, worker confinement, concurrency, credentials,
remote fetch/push, or the reverse path into an instance.

A later 2026-12-23 WSL experiment used
[`tests/experiments/git_bundle_lab.py`](../../tests/experiments/git_bundle_lab.py) to import
one fixed ref from a copied bundle into a bubblewrap-isolated, broker-owned bare repository,
then export it to an agent-side incoming ref without changing a dirty working tree. Seven
fixture requests involving unexpected refs, stale IDs, a symlink, invalid or oversized input
were rejected; agent-side hook/config markers did not execute and the worker could not see a
fixture host path. This tests those exact cases, not general Git parser safety, concurrent
changes, intermediate symlinks, resource exhaustion or all malicious repository settings.

In the same disposable WSL distribution,
[`tests/experiments/git_remote_lab.py`](../../tests/experiments/git_remote_lab.py) imported a
selected fixture commit, used an isolated network-enabled worker and a scoped token to push
and fetch a temporary branch on the user's private test repository, compared commit IDs and
removed the branch. The token was not stored in Git config, but the worker's environment
contained the authorization header; the test does not establish protection from other processes
with the same WSL user or prove credential isolation from a real CroWSL instance. No full broker,
policy, agent integration or Gitea transport was tested.

The network-enabled worker shares the WSL network namespace: its fixed Git command names the
test repository, but this experiment does not constrain egress, verify redirects, or stop a
compromised worker from using other destinations. The bundle fixture exposes the entire temporary
broker directory to its worker, not a production-grade restricted object store. Bundle export
runs on the simulated agent side, outside the worker. Source review also identified untested
atomic ref promotion, non-fast-forward handling, concurrent source changes and corrupted object
packs. None of the research scripts is production code.

[`tests/experiments/endpoint_lab.py`](../../tests/experiments/endpoint_lab.py) additionally ran
an in-memory authorization stub in WSL and a rootless Podman container with `Network=none`,
dropped capabilities and a read-only mount of one fixture socket directory. The container used
the socket for an allowed request, saw two requests denied and could not directly connect to an
external IP. A separate offline fixture had no socket mount. This is a topology smoke test, not
evidence of production authentication, robust protocol framing, revocation or isolation from
other processes. The fixture did not run through a CroWSL instance or use real credentials.

A separate opt-in [`tests/experiments/crowsl_endpoint_lab.py`](../../tests/experiments/crowsl_endpoint_lab.py)
run used a freshly installed CroWSL 0.5.2 Pi instance in the same disposable WSL distribution.
It stopped the instance, mounted a synthetic socket through a temporary Quadlet drop-in,
started the existing service, and reached the stub from inside the container. One allowed and
two denied requests passed, direct external socket access failed, and Podman reported
`Network=none`. The drop-in was removed and the instance returned to stopped state. This is
not an implementation of `crowsl access`, a real policy or agent tool, and it did not test
credentials, Git through the endpoint, or an offline CroWSL instance. The initial start required
activating the WSL lab's `network-online.target` and reported missing Pi provider credentials.
After the temporary drop-in was removed, changing that instance to its existing offline profile
and starting it produced a `Network=none` container with no access socket. This establishes the
current baseline only; offline enforcement for the proposed broker does not yet exist.

A subsequent run of that temporary override exchanged a local fixture Git bundle from inside
the CroWSL Pi container through the synthetic endpoint into an isolated broker-owned bare
repository and returned it to an agent-side incoming ref. The commit ID matched, the agent's
dirty tracked file was preserved and the mounted endpoint directory contained only the socket.
It did not perform a remote Git operation through the endpoint or test credential exposure,
real authorization, agent tool discovery, concurrency or production lifecycle management.

A later optional run used a test-only host credential and worker to push the same container
fixture commit to the private GitHub test repository, fetch it back and return the bundle to
the Pi container. The selected OID matched, the dirty worktree stayed intact, and the uniquely
named remote branch was removed. The container still had `Network=none`. This was a temporary
stub and Quadlet override, not the `crowsl access` implementation. The remote worker shared
the host network and held the credential in its environment; provider permissions limited it
to the test repository, but isolation from same-user host processes was not established.

## Agent integration evidence

The bundled Pi Terminal is pinned to 1.5.2; its [upstream README](https://github.com/earendil-works/pi/blob/v1.5.2/packages/coding-agent/README.md)
describes extensions, but does not establish an MCP configuration for CroWSL. Pi WebUI
0.21.0 includes Pi 1.8.0 and `pi-mcp` in its lockfile; its [release notes](https://github.com/agegr/pi-web/releases/tag/v0.21.0)
describe MCP support. Neither establishes that a broker can be configured or used in a
CroWSL instance. Paperclip 2026.1106.0 is experimental and CroWSL uses its Pi-local legacy
runner; [upstream release notes](https://github.com/paperclipai/paperclip/blob/master/releases/v2026.1106.0.md)
discuss Runner MCP support, not proof for that exact integration. See [image details](../images.md)
and [`images/pi-web/package-lock.json`](../../images/pi-web/package-lock.json). Test each
pinned runtime and its actual execution path independently. A minimal in-container CLI plus
a Pi extension is a candidate alongside MCP; avoid requiring the UI or an arbitrary local
subprocess to have credential access. Record tested versions and any differences between shell
and web sessions.

## Suggested implementation sequence and evidence

1. Review the proposed boundary, target selection and grant lifecycle. Define an issue for the
   narrow broker foundation; keep policy and execution off by
   default and avoid changing the existing proxy.
2. Prototype both Git transport options with local fake services, disposable repositories and
   synthetic credentials. Verify host isolation and precise object/ref transfer before choosing.
3. Implement and test a minimal read-only capability and agent adapter, then independently add
   the GitHub/Gitea and Git operations justified by actual workflows. Grant writes only as a
   separate reviewed change. Do not promise operation parity across providers.
4. Add host-safe tests for malformed requests, caller spoofing, cross-instance access, forbidden
   targets, redirects, expired/revoked grants, policy persistence, restart, log redaction,
   resource exhaustion and uncertain write outcomes. Include adversarial Git config, hooks,
   helpers, symlinks, refspecs and concurrent workspace changes in transport tests.
5. With explicit opt-in, validate against a disposable WSL/Podman environment and test forge:
   actual instance isolation, endpoint lifecycle, host networking, credential isolation and
   each supported pinned agent path. Fixture success does not establish real-target readiness.

This investigation has not implemented or run a production broker or a live CroWSL access
integration. Credential storage, production process confinement, policy format,
supported transports, host-key management and the exact implementation milestones remain open.
