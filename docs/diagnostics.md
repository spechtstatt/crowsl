# Diagnostics: observations, not a sandbox proof

`crowsl doctor [NAME]` is the normal read-only health check: application entry point/manifest,
WSL runtime signals, systemd user manager, rootless Podman, proxy status, and the selected
instance's workspace, service state and network/proxy configuration. Required failures return
nonzero; an unconfigured workspace is explicitly skipped. Stopped agents are not started.
It never performs repairs. Omit NAME to select the only instance or choose among several;
scripts must name an instance if ambiguous. Without any instances, it checks setup only and
points to `crowsl crow` for guided first-time setup. There is no separate `doctor check` alias.

```bash
crowsl doctor dev
crowsl doctor network dev --blocked --limit 20
crowsl doctor network dev --follow
crowsl doctor network dev --json
```

For a running browser instance, `crowsl doctor dev` checks the WSL loopback listener,
the instance's Unix socket and the application's readiness API separately. This checks
the WSL side of the browser path. If only the Windows browser fails, compare its
Network tab with the service journal.

```bash
journalctl --user -u crowsl-ui-dev.service -u crowsl-dev.service -u crowsl-proxy.service
journalctl -t crowsl-runtime
```

The UI forwarder logs missing, refused or timed-out upstream connections and recovery.
Repeated failures of the same kind are logged at most once per minute. Forwarder
messages contain the instance name and failure reason. CroWSL logs socket setup and its
own cleanup actions, including the run ID for disposable deep checks. External removal
can still leave a missing-socket message without a corresponding cleanup event.

For configured development previews, `crowsl doctor NAME` checks the WSL loopback listener
and the instance's preview Unix socket while the instance runs. This is a transport check;
it does not establish that a development server is listening on container port 4173.

`doctor network [NAME]` displays the selected instance's recorded proxy requests; it does
**not** actively test connectivity. Optional filters are `--blocked` or `--allowed`,
`--limit N` (1–10000), and `--follow` (`-f`). An omitted instance follows the same selection
rule as other existing-instance commands. This replaces the old `network log` command.

Default output is one readable line per request: local date/time with an explicit UTC
offset, decision, instance, destination and optional reason. `--json` emits one JSON
object per line for scripts, with ISO-8601 local timestamps retaining microsecond
precision. Missing or invalid journal timestamps display as `-` in text and are omitted
from JSON. Both modes support filters and follow mode; neither changes the stored journal.

Only `crowsl doctor repair podman-namespace` requests a repair explicitly. The low-level
local-file installer (`install --source DIR`) and `template clean` belong to **Advanced**
help, not routine diagnostics. The Windows installer handles installing/updating application
files; `crow` prepares the sandbox and is safe to rerun without resetting existing data.

`crowsl doctor security NAME` checks an **existing running instance**. It never recreates
the container, changes policy, modifies persistent settings, installs tools or weakens
rules for a test. Bounded `podman exec` probes perform HEAD requests and fixed invalid
CONNECT requests; normal proxy access logs can record these probes. Node and curl must
already exist in the agent image. Required unavailable/ambiguous observations report
`UNKNOWN` and return nonzero, not `PASS` or proof that a connection was blocked.

The assessment checks:

- Rootless Podman, nonprivileged mode, configured/actual `Network=none`.
- Real loopback-only interfaces, empty effective/bounding capabilities and NoNewPrivs.
- The configured workspace source; no common broad host/control mounts or socket paths.
- The Linux-managed read-only CA mount and the instance's own read-only proxy socket
  directory (a shared parent socket directory does not pass).
- The live host proxy service PID and network namespace, outside the container.
- The loaded runtime policy snapshot, not merely editable/prepared configuration.
- Allowed HTTPS through the proxy, explicitly using `/run/crowsl-ca/ca-certificates.crt`.
  TLS must verify. HTTP errors can still prove connectivity, not API authentication.
- A denied `.invalid` hostname must receive a definitive proxy CONNECT 403. Missing curl,
  DNS failures, timeouts and unavailable relays are not accepted as a successful denial.
- Direct-IP HTTPS with proxy bypass must fail with an explicit network-unreachable/no-route
  error, together with observed network=none and only loopback interfaces. A refusal,
  timeout or missing executable is insufficient.
- Direct UDP DNS sends one fixed `.invalid` query to public `1.1.1.1:53`. Only explicit
  ENETUNREACH/EHOSTUNREACH with network=none and loopback-only interfaces proves denial;
  a timeout/refusal/missing Node is UNKNOWN, while a DNS response is FAIL.
- Fixed non-443 and IP-literal CONNECT requests must be rejected as malformed.
- A controlled invalid-certificate endpoint must be rejected by normal TLS verification.
- For a configured browser UI, actual `ss` host listeners must be loopback-only, the fixed
  local HTTP endpoint must respond, and no generic container port may be published.

## Disposable application smoke checks

After installing/updating CroWSL and explicitly building the desired images, run:

```bash
crowsl doctor deep
crowsl doctor deep --image pi
crowsl doctor deep --image pi-web
crowsl doctor deep --image paperclip
crowsl doctor deep --json > crowsl-deep-report.json
```

**This command explicitly starts temporary test applications.** Unlike ordinary `doctor`,
it creates disposable resources and writes synthetic files. It requires a prepared Ubuntu
WSL2 host, a working rootless Podman/systemd user manager, managed CA bundle and an existing
Windows workspace mount visible to Podman. It never installs, downloads, builds, repairs,
changes live policies, or starts/stops existing instances. All selected images must already
exist locally; missing images fail their check rather than being silently skipped.

The default tests all three bundled image tags, pinned to their inspected local image IDs
for the run. It does not test an existing instance's possibly older image or persisted state.
Each image gets an exclusively named instance, private configuration, new state/development
volumes, and a synthetic temporary directory **inside the configured Windows workspace
root**. Only that new directory is mounted at `/workspace`; no existing project or user
credentials are mounted. Browser images use separate socket directories and temporary
loopback ports. The normal Quadlet writer and shipped startup entrypoint are used, with
`Network=none`, dropped capabilities, no-new-privileges and **offline** networking.

Checks currently include:

- Real service/container startup and bounded readiness checks.
- Pi's version and a credential-free `get_state` RPC exchange in every image, plus
  synthetic workspace, agent-state and development-prefix writes.
- Pi WebUI workspace registration, session create/read roundtrip and an actual SSE
  heartbeat through the loopback socket bridge. This release uses SSE, not WebSockets.
- Paperclip database/API boot and the shipped initial-agent bootstrap against the real
  fresh database. A placeholder model configures a Pi-local legacy agent; no model request
  or task heartbeat is intentionally submitted. This is **not adapter task execution**.
- Existing `doctor security` observations against each disposable offline instance;
  required unavailable observations remain `UNKNOWN` and make the command fail.

Output includes versions/image IDs, per-check results, per-image elapsed time and cleanup
results. `--json` emits one JSON report instead of progress text. Exit status is zero only
when all required checks in the selected **offline** scope pass; required `FAIL`/`UNKNOWN`
results return nonzero. Online proxy/CA/provider execution, real model streaming/cancel,
Windows browser access, upgrade/persistence and advanced attacks remain explicitly
`NOT TESTED`. A successful report is not full application acceptance or a security proof.
No provider-request option is implemented yet; use the source repository's browser-image
acceptance procedure for the remaining checks.

Normal completion, errors, Ctrl-C and SIGTERM attempt scoped cleanup. The command first
establishes that its services stopped and removes its container before deleting its volumes
or temporary directories. If safe cleanup cannot be established, it retains data and reports
the exact resource names/paths. Stop only those named services before manually removing their
resources; never use global prune. SIGKILL, host shutdown or power loss cannot guarantee
cleanup. Review reports before sharing: they contain host versions and temporary paths.

## Controlled TLS fixtures

Without an independently controlled negative TLS endpoint, a restricted-instance
assessment **must remain nonzero/UNKNOWN**. It must not add a fixture domain to a live
policy just to obtain a green result.

```bash
CROWSL_SECURITY_ALLOWED_URL=https://allowed-corporate-host.example/ \
CROWSL_SECURITY_BAD_TLS_URL=https://already-allowed-controlled-bad-cert.example/ \
  crowsl doctor security my-agent
```

Both overrides must be HTTPS on port 443, without credentials or fragments, and their
hostnames must match the **active** instance rules. The allowed URL defaults to the first
exact allowed hostname; wildcard-only policies need an explicit URL. The negative fixture
must genuinely be controlled and present an invalid certificate; a certificate-verification
failure proves this curl client rejected it, not how every possible client behaves.
No `--insecure`, temporary policy broadening or private payload is used.

For an offline instance, proxy/allowed/negative-TLS checks are not applicable and are
explicitly skipped. Network=none, actual interfaces, direct-IP/DNS denial and absence of an
egress proxy mount remain required. Legacy shared-policy instances are preserved by normal
operations but cannot receive a compliant per-instance security PASS before explicit migration.

## Limits and target validation

Successful probes demonstrate ordinary-client connectivity and selected runtime boundaries.
They do **not** prove TLS inspection, SNI matching, protection against a malicious allowlisted
server, data-loss prevention, custom clients ignoring certificates, DNS rebinding, kernel
escapes, Windows junction safety or resistance to a compromised container toolchain.
An HTTP response from a browser UI does not prove its application workflow works.
Loopback listener observation does not test external routing or Windows port forwarding.

`python3 -m unittest discover -s tests -p test_diagnostics.py` uses mocked engine output,
mocked namespaces and offline Node sandboxes (when Node is available). It does not operate
on production containers. Genuine Windows/WSL, Podman, corporate TLS and browser/application
checks remain **NOT TESTED** until deliberately run on the real target.


The main `crowsl doctor` snapshot also prints optional troubleshooting commands, including forcing a Bash shell
with `crowsl shell NAME --terminal` and entering/terminating the WSL distribution from Windows PowerShell.
This guidance does not start a container, invoke Windows commands, or change the diagnostic result/exit code.
