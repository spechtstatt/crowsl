# Current readiness

Reviewed 2026-12-06 for the 0.4.2 source tree. **Alpha: implemented is not target-validated.**
Use a dedicated Ubuntu WSL2 distribution and a backed-up test workspace.

| Area | Implemented / host-safe coverage | Required target evidence |
| --- | --- | --- |
| Installation and upgrades | Manifest ownership, interruption recovery, preservation and synthetic next-patch tests | Real upgrades from the first published baseline, running/stopped instances and preserved auth/volumes |
| Windows provisioning and trust | Config/certificate helpers and mocked orchestration; selection tests need PowerShell | PowerShell 5.1/7, real certificate stores/corporate TLS, WSL restart and actual integration settings |
| Rootless runtime and lifecycle | Generated units, manual startup, repeated setup and readiness handling | Ubuntu WSL2, systemd/Quadlet compatibility, UID mapping, volume permissions and restart behavior |
| Restricted/offline networking | Policy snapshots, public-address proxy restrictions and fixture diagnostics | Actual application proxy/CA use, controlled negative TLS, isolation and Windows exposure review |
| External Git access | Experimental opt-in per-instance grants, broker, isolated worker, public GitHub fetch, and authenticated private GitHub fetch/push from disposable Pi instances with rebuilt image clients | Gitea, upgrades, corporate trust and storage limits |
| Pi Terminal | Image definition and local credential/model inspection | Real build, provider login and model request; local credential presence is not authenticated connectivity |
| Pi WebUI / Paperclip | Pi WebUI (agegr) has documented offline WSL startup, Pi RPC and local API checks; host-safe transport/startup/bootstrap tests and opt-in offline `doctor deep` probes | Commit/version-linked repeatable acceptance; Windows browser, auth, streaming/cancel and provider workflow for Pi WebUI; real Paperclip build, database/UI boot and Pi-local task execution |
| Development SDKs | Shared foundation, persistent storage wiring and Java trust tests | Opt-in ecosystem downloads/builds and persistence on WSL; unusual frameworks need separate checks |

**No completed Windows/WSL/Podman end-to-end acceptance record is currently available in this
repository.** Pi Terminal and Pi WebUI are bundled alpha options. The documented agegr Pi WebUI
result is limited to offline startup, Pi RPC and local API checks on WSL; it does not establish a
repeatable, commit/version-linked acceptance run or validate the packaged shell-login-to-browser
workflow. OpenAI is a standard bundled preset; its existing validation is not documented in the
repository's [profile evidence records](network.md#profile-validation-status).

Paperclip remains experimental. Its initial agent uses Pi local with the legacy runner;
native Runner, other adapters and remote sandboxes are not covered by that integration claim.

## Evidence and verification

Run `bash tests/run.sh` for current host-safe results. Counts and skips vary by commit and installed
tools; a passing fixture suite does not establish target readiness. The upgrade suite uses a
synthetic next-patch candidate, not a real previous-release/runtime upgrade.

Contributor procedures and dated evidence are in the repository's
[validation directory](https://github.com/spechtstatt/crowsl/tree/main/docs/development/validation)
(source checkout only, not included in delivery packages). Record new evidence with exact versions, environment and scope.

See [diagnostics](diagnostics.md) for the limits of live observations,
[development environments](../images/development/README.md#validation-status) for SDK checks and
[upgrades](upgrades.md) for supported-release validation requirements.

## Known limits

- Distribution creation/import remains manual; provisioning needs Python 3, curl, OpenSSL and CA packages.
- Missing subordinate-ID ranges require explicit non-overlapping allocation.
- Certificate repair imports only Windows-trusted self-signed roots, not intermediates; bootstrap
  revocation checks are not performed. Trust repair cannot solve every corporate-network restriction.
- Installation is atomic per file, not a whole-tree transaction. Application/state/image upgrades
  are separate explicit operations. Updating a provider preset leaves existing instances' applied
  rules in place until the operator explicitly applies the revised policy. See [upgrades](upgrades.md#applying-an-application-file-update).
- Template cleanup is not a credential scrubber and does not sanitize image layers or persistent data.
- Domain allowlisting is not DLP or TLS inspection. Diagnostics do not prove arbitrary-client TLS
  enforcement, kernel confinement or safety against a compromised host or allowed service.
- Shared agent instructions and Git identity need real-target validation for Pi WebUI session refresh,
  project-local instruction coexistence and live changes; host-safe tests are not end-to-end evidence.
