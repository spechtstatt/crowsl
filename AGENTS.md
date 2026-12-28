# CroWSL coding-assistant instructions

## Start here

- Treat this file's directory as the repository root; do not assume a checkout location.
- Read [README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md) and
  [architecture](docs/architecture.md) before substantial changes. Consult
  [current readiness](docs/status.md), not historical plans, for validation gaps.
- Follow [CLI conventions](docs/development/cli-conventions.md) and the
  [console design spec](docs/development/console-design.md) for terminal output and interaction,
  including the Windows installer and test runner. Follow the
  [upgrade policy](docs/upgrades.md) for persisted state. Upgrade compatibility begins with the first
  published release; pre-publication candidates have no compatibility guarantee;
  preserve released references as immutable tags/artifacts, not duplicate maintained source trees.

## Non-negotiable boundaries

- New agent containers use `Network=none`, `NoNewPrivileges` and dropped capabilities.
  Mount only the instance's own proxy/UI directory and any explicitly enabled, dedicated
  per-instance `crowsl access` endpoint, never their shared parents. A dedicated user-owned
  shared configuration directory may be mounted read-only; it must contain no secrets and all
  its contents are visible to every instance. Never mount host control sockets or generic network
  tunnels. Preserve public-address filtering and default-deny hostname rules.
- CroWSL may provide an explicitly enabled, dedicated per-instance `crowsl access` endpoint for
  approved external operations, including but not limited to Git fetch and push and GitHub or
  Gitea issue, milestone, label and pull-request operations. Expose only named, validated operations
  against explicitly configured targets; enforce the instance's applied access policy and reject
  all other requests. Keep credentials on the WSL side, unreadable by and never returned to the
  instance. Do not expose arbitrary host commands, filesystem access, HTTP requests, SSH forwarding
  or host service controls.
- `crowsl access` is disabled by default; offline instances must not receive external access through
  it. Users explicitly configure and apply standing grants; ordinary starts and upgrades must not
  expand them. Private-network targets require explicit configuration and must not create a general
  network path into private networks. Do not run host-side Git against an agent-writable repository
  until the execution and data-transfer boundary has been designed and verified.
- Keep Windows interop and broad drive automount disabled; workspace mounting is explicit.
  Discover public Windows CAs with PowerShell, verify/store them in Linux and mount managed trust
  read-only. Never export private keys, bypass TLS or add another Windows mount for trust.
- Installation/ordinary starts must not expand applied policy. Explicit `network set`/`reload`
  authorizes requested rules; disruptive recreation of a running instance is separately confirmed.
  Preserve legacy unrestricted instances without claiming compliance; require restricted/offline
  selection before recreation. Never delete persistent volumes except through explicitly confirmed
  instance deletion; never silently reset user state.
- Startup is manual, never enabled at boot. New interactive setup may offer start-now; scripts
  require explicit `--start`. Global `--yes` never authorizes attaching a shell or guesses values.
- Do not claim security PASS or application readiness from skipped checks, mocks or source audits.
  Keep Pi WebUI's offline WSL evidence separate from online workflow validation;
  Paperclip remains experimental without relevant real target evidence.

## Delivery

- Follow the milestone-only workflow in `CONTRIBUTING.md`: assign issues to an
  open milestone before work, commit issue and eligible issue-less changes directly
  to its milestone branch, and open a pull request only when integrating the
  completed milestone into `main`.
- Follow the contributor workflow: choose focused tests for small, localized changes; run
  `bash tests/run.sh` for broad or cross-cutting changes and before releases. Report when the full
  suite was not run. Review the diff and make coherent autonomous commits. Package with
  `python3 scripts/package.py` when installed files change.
- Keep tests, contributor instructions and dated evidence out of the runtime manifest. The image's
  `images/development/AGENTS.md` is an intentional runtime file, not repository-agent guidance.
- Real Windows/WSL, Podman and systemd operations require explicit opt-in; do not mutate the host casually.
- Report exactly what was tested, skipped and still needs a real target. Do not turn status into a work log.
- If work is delegated, keep tasks self-contained and file ownership disjoint.
