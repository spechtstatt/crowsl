# Browser-image target acceptance

This is a maintained contributor procedure, not a record of successful execution.
See [current readiness](../../status.md) and the dated
[source/metadata audit](evidence/2026-11-20-browser-image-audit.md).
The [image guide](../../images.md) describes current pins, transport and adapter scope.

## Opt-in Ubuntu WSL2 acceptance checklist

Use a dedicated WSL distribution, backed-up disposable Windows project, and separate test instances.
These steps **build images, create persistent volumes, start services and can incur provider charges**.
Run manually on the target; do not interpret this checklist as an automated PASS.

### 1. Record prerequisites and build

Record `git rev-parse HEAD` from the source checkout as well as the installed version.
Use the recipe versions at that commit; update the example image references below if pins change.

Inside WSL as the normal Linux user:

```bash
crowsl version
podman version
systemctl --user --version
uname -m
id
crowsl doctor
crowsl image build --image pi-web
crowsl image build --image paperclip
podman image inspect localhost/crowsl-pi-web:0.21.0-agegr --format '{{.Id}}'
podman image inspect localhost/crowsl-paperclip:2026.1106.0 --format '{{.Id}}'
```

Stop on any failure. Record the CroWSL commit/version, architecture, image IDs and build logs;
redact secrets before sharing logs. Test each advertised architecture separately.

### 2. Create and start isolated instances

After configuring the Windows workspace with `crowsl crow`, substitute an existing disposable
project relative to that workspace. These examples deliberately start offline:

```bash
crowsl create audit-web --image pi-web --profile offline --workspace SmokeProject --ui-port 18732 --non-interactive
crowsl create audit-paper --image paperclip --profile offline --workspace SmokeProject --ui-port 13100 --non-interactive
crowsl start audit-web
crowsl start audit-paper
journalctl --user -u crowsl-audit-web.service -u crowsl-audit-paper.service --since '10 minutes ago' --no-pager
curl --fail http://127.0.0.1:18732/ > /dev/null
curl --fail http://127.0.0.1:13100/ > /dev/null
ss -ltn
```

Fresh volumes have no Pi credentials/model. An offline start can therefore return nonzero
and leave the container running without announcing readiness. That is expected for this
transport-only phase; do not treat it as a completed provider/startup test.

Allow initialization time before curl. Expected: both applications initialize without downloads,
Paperclip completes embedded PostgreSQL startup/migrations, and the two UI host listeners bind only
`127.0.0.1`. A 200 response alone is not acceptance. Open
the Pi WebUI link from `crowsl list` and `http://127.0.0.1:13100/` in the **Windows browser**:
assets must load and interactive requests/streaming transports must connect. Check that neither
endpoint is reachable from a second machine. Do not expose these unauthenticated local interfaces.

### 3. Exercise application behavior

- **Pi WebUI:** confirm the browser opens the mounted workspace and lists its files offline. For provider tests,
  review a restricted preset with `crowsl network profiles show --profile PRESET`, then explicitly select it with
  `crowsl network set audit-web --profile PRESET`; confirm restart only if actual container settings require it.
  Review the resulting `crowsl network show audit-web` rules. Run `crowsl shell audit-web`
  and authenticate with Pi's `/login`. Test the provider's manual-code fallback if the
  OAuth callback cannot reach the container. Send a minimal prompt in the browser, switch model
  and reasoning level in the same chat, and verify both replies' recorded settings. Observe streaming,
  cancel a request, and have Pi edit only a disposable workspace file. Verify the edit in Windows.
- **Paperclip controller:** create a test company/project and a Process agent. Set `cwd` to
  `/workspace`, command to `/usr/local/bin/node`, and args to
  `["-e", "require('node:fs').writeFileSync('/workspace/crowsl-smoke.txt', 'ok\\n')"]`.
  Trigger a run and verify successful completion, run logs and the file on Windows. This tests
  controller-to-process execution only, **not a coding-agent adapter or native Runner acceptance**.
- **Paperclip Pi-local execution:** use the bundled `pi` with `pi_local`, an explicit provider/model,
  `/workspace` and `runner: legacy`, matching CroWSL's initial-agent preparation. Select the matching
  restricted preset with `crowsl network set audit-paper --profile PRESET`; that command authorizes
  the requested rules and separately asks about restart if the running container is incompatible.
  In `crowsl shell audit-paper`, authenticate and select a model; verify Pi state is stored under
  `/paperclip/.pi`. Record `pi --version`, required domains and runner selection. Rerun
  `crowsl start audit-paper`, then run a minimal task plus cancellation. Confirm actual Pi invocation
  and completion in logs, not just controller health. Native Runner and remote sandbox execution are
  separate, unvalidated scopes; this test must not claim their acceptance.
  Other adapters with missing CLI prerequisites are **BLOCKED**, never PASS.
- For each restricted application, inspect `crowsl doctor network NAME --blocked`.
  Investigate unexpected requests rather than adding wildcard domains or bypassing TLS.

### 4. Verify persistence, shutdown and isolation

Stop/start both instances. Sessions/auth and Paperclip company/run data must survive; database
migrations must not loop. Repeat after `crowsl restart NAME`, which preserves named volumes.
Verify UI sockets/listeners go away on stop and no agent/relay process is left running. Gracefully
stop before a WSL restart; instances must remain stopped until an explicit `crowsl start`.

Run `crowsl doctor security NAME` for each configuration. For restricted networking, supply the
independently controlled allowed/bad-certificate endpoints described in [diagnostics](../../diagnostics.md).
Missing required live observations mean UNKNOWN/BLOCKED, not PASS. Provider SDK/CLI traffic must
actually use the proxy and mounted CA bundle; successful curl traffic alone does not prove this.

Record each result separately: build, boot/database, Windows UI, auth, streaming/cancel, process
adapter, chosen coding adapter and runner mode, persistence and security. Pi WebUI's offline WSL
checks do not validate its online workflow. Keep Paperclip experimental until its relevant
end-to-end checks pass. Do not delete the test instances or their persistent volumes as part of this
checklist.

### Workspace alias acceptance

Use disposable nested projects. Open the Pi WebUI link CroWSL prints, start a chat, and check
that its title shows the flat alias name. Open that saved chat from `?cwd=%2Fworkspace` and
verify the chat URL and alias-based title match. Restart before reopening and confirm the
same chat can still read the original workspace. Switch the instance to a different project
with the same final folder name and restart. Confirm the old alias is absent and the old chat
cannot continue against the new project. Test a global root change with and without
`--keep-aliases`; only use the flag in the case where the projects were actually moved.

### Pi-first startup acceptance

Use separate fresh disposable online instances for the startup tests below; the transport tests
above may already have initialized their volumes. Choose a restricted provider preset deliberately.

- On a fresh Pi Web/Paperclip volume, start without first opening the Pi shell. Confirm the missing
  credential message and `[Y/n]` offer; authenticate and select a model in the Pi shell, exit, and
  verify the recheck precedes the application readiness wait and browser URL.
- Decline setup, exit without logging in, or omit model selection: the instance stays running,
  setup/doctor commands appear and no ready/UI announcement is made. Repeat with `--yes` and
  `--non-interactive`: neither may attach a shell; the latter must never prompt.
- Interrupt waiting, deny the provider network, or use expired credentials. Local configuration
  presence must not claim provider access is verified, and no live probe may consume model quota.
- Fresh Paperclip: confirm the initial company/agent uses `pi_local`, `runner: legacy` at creation,
  `/workspace`, and the selected Pi model. No Codex login should be necessary. Run an explicit
  minimal Copilot task, cancellation and restart-persistence test.
- Repeat start and interrupt bootstrap before approval: no duplicate companies/agents should appear.
  Existing companies, non-Pi agents and user-edited model configuration must remain unchanged.
- Use `crowsl shell NAME` / `--terminal` while the browser app is unhealthy: repair access must
  not wait for the browser or recursively offer the Pi shell.

## Recording results

Create a dated result in `evidence/` only after performing the checks. Include:

- CroWSL commit/version, recipe pins and image IDs; OS/WSL, Podman/systemd versions and architecture.
- Date, exact commands, sanitized logs or artifact references, and observed results per check.
- PASS/FAIL/UNKNOWN/BLOCKED or NOT RUN, with reasons and the exact provider/adapter/runner scope.
- Persistence, cancellation, network/TLS and external-exposure observations separately from UI health.

Never record tokens, OAuth URLs, private certificates or workspace contents. A source audit or mocked
suite does not complete this checklist. Update the readiness summary only to match recorded evidence;
record real provider login/request evidence in `config/network/validation.json` when applicable.
