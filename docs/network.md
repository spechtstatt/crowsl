# Control network access

During setup, select the service Pi connects to, independently of the agent image:

| Provider | Network preset |
| --- | --- |
| OpenAI (including ChatGPT/Codex login) | `openai` |
| Anthropic | `anthropic` |
| Google Gemini | `google` |
| GitHub Copilot | `github-copilot` |
| OpenRouter | `openrouter` |

These names follow [Pi's provider identifiers](https://github.com/earendil-works/pi/blob/v1.5.2/packages/ai/src/types.ts).
The `openai` network preset covers both Pi's `openai` and `openai-codex` providers;
network presets group destinations by service, not authentication method.
`cursor` remains available as an additional, application-specific preset; it is not a Pi provider.
Other Pi providers need a user-defined preset; this is not Pi's complete provider catalog.
Use `offline` for no outbound access; `common-agents` deliberately combines all six shipped online presets.

## Profile validation status

`crowsl network profiles show [--profile PROFILE]` inspects network profiles; omit
`--profile` to choose interactively. The OpenAI preset is a standard bundled option and
is displayed as `openai`. Other online profiles without recorded validation, including
user-defined ones, are marked experimental with `*`.
Checked profiles display `(checked)` and their validation evidence when inspected or selected;
that is not a security guarantee. `offline` has no provider connectivity to validate.

When selecting an experimental profile, including with `--profile`, CroWSL shows the log
command, the instance's custom-domain file, the rule-application command, and the issue
report link. Only add intended hostnames after reviewing denied requests; do not copy
tokens, full OAuth URLs, or private information into reports.

Maintainers record validation centrally in `config/network/validation.json`: `null`
means no evidence is recorded there; a nonempty string must reference actual target-validation evidence
(tested version, login/request flow, platform and scope). Mocked tests or successful
TLS probes alone do not qualify. The standard OpenAI preset is displayed without a status suffix;
its existing validation has not been recorded in this file. The repository URL lives only in `config/project.json`;
runtime issue-report links are derived from it. This display metadata does not change
the domain allowlist, active snapshots, or permissions.

```bash
crowsl network show dev
crowsl doctor network --blocked -f
```

Need another destination? Add its hostname to:

```text
~/.config/crowsl/network/instances/dev.domains
```

Then explicitly apply the updated policy:

```bash
crowsl network reload dev
```

Rules allow **HTTPS destinations by hostname**, not individual URL paths. Exact names and explicit wildcard
subdomains are supported; private-address destinations and direct-IP connections are not.
Do not add broad exceptions just to silence a blocked request.

## Editing allowlists

CroWSL creates empty user-editable files during setup. Edit the appropriate file under
`~/.config/crowsl/network/` (or `$XDG_CONFIG_HOME/crowsl/network/` when configured):

| Rules for | File |
| --- | --- |
| Every instance | `global.domains` |
| Shared additional rules | `common.domains` |
| One bundled image (`pi`, `pi-web` or `paperclip`) | `images/IMAGE.domains` |
| One network preset | `presets/PROFILE.domains` |
| One instance | `instances/NAME.domains` |

Preset and instance files are created when selected or created. Files start empty; CroWSL does
not copy standard rules into user files. Standard managed defaults live under
`/opt/crowsl/config/network/` and are updated by the application installer. Add custom rules
to the user files so managed defaults remain separate. Use `crowsl network show NAME` or
`crowsl network profiles show --profile PROFILE` to see the paths currently used.
If an installer reports a locally modified file from the former managed `config/networks/`
directory, CroWSL preserves and continues reading it; its path remains visible until you
review and resolve that installer conflict.

An application update migrates legacy user preset files from `profiles/` to `presets/`.
It backs up affected files under `$XDG_CONFIG_HOME/crowsl/upgrades/backups/migrations/`
(or `~/.config/crowsl/upgrades/backups/migrations/` by default) before
moving or merging them. Duplicate domain rules are removed while comments are retained where
possible. If a file cannot be safely merged, the update reports the file and keeps the original
rules in place for recovery. Migration does not change active policy snapshots; explicitly
run `crowsl network reload NAME` to apply edited or migrated rules.

Effective rules combine **common + image + selected network preset + instance additions**.
All bundled images additionally allow the exact hostname `pi.dev` for their Pi runtime requests,
independently of the provider preset (not in `offline` mode). This does not allow
subdomains. After installing updated definitions, existing instances need an explicit
`crowsl network reload NAME` to activate this addition; ordinary starts do not expand access.

### Shared development downloads

`config/network/common.domains` supplies a development baseline for every online preset:
Node/npm/Bun/Deno, Python/PyPI/uv, JVM/Maven/Gradle, .NET/NuGet, Go and Rust/crates,
plus shared source/release and HTTPS system repository hosts. These are hostname rules,
not path restrictions. GitHub and Google Storage can serve arbitrary user content;
registries may also accept uploads. No wildcard cloud/CDN access is included.
Playwright browser downloads allow the exact `cdn.playwright.dev` hostname and its
older-build redirect host `playwright.download.prss.microsoft.com`; newer Chrome for
Testing downloads redirect to the already allowed exact `storage.googleapis.com` host.
The rules apply to those hosts generally, not only to Playwright download paths.

New online instances receive this baseline by default. Existing active snapshots stay
unchanged until an explicit `crowsl network reload NAME` (or `network set`). `offline`
remains empty. This does not grant sudo or make system package installation available
inside the container. The WSL host's APT traffic is outside the instance policy.

See [development environments](../images/development/README.md) for SDK installation,
persistent storage, trust/proxy configuration and opt-in validation. The baseline is
not a claim that every ecosystem or framework download has been live-tested.

Domain allowlisting is not TLS inspection or data-loss prevention: an allowed service can receive data.

## Setting and applying profiles

Configuration choices use named options: `network set [NAME] [--profile PROFILE]` and
`network profiles show [--profile PROFILE]`. Omitted required profile choices prompt in a terminal;
scripts must supply them. Omitted instance names select the only existing instance or
show a menu for several; ambiguous script invocations fail without making changes.
Optional settings retain defaults/current values rather than prompting indiscriminately.
Request-log diagnostics live under `crowsl doctor network [NAME]`, not `network`.


`crowsl network set dev --profile openai` validates, saves and activates the selected profile.
`crowsl network reload dev` re-reads and activates the currently configured profile,
including custom-domain edits and updated application defaults. These explicit commands
express permission to apply the requested rules; there is no extra `--approve` step.
Both report counts of added and removed domains. Inspect resulting rules with
`crowsl network show dev`, which also reports pending differences between current
definitions and applied rules, and gives whitelist file locations. Profile inspection
shows profile-only domains and rule files, not common, image or instance additions.
Use the instance additions file to change only one instance; shared/profile files affect
other instances when their rules are explicitly reloaded. Missing optional rule files
are labelled. If the proxy is inactive, `show` labels prepared rules as unverified
rather than claiming they are actively enforced. Both show commands are read-only.
A changed policy may reconnect existing proxy requests; it does not itself restart agents.

CroWSL compares the actual container's network mode, proxy mounts and environment, not
just profile names or whether a Quadlet file changed. Compatible containers stay running.
An incompatible running container requires a separate `[y/N]` restart confirmation.
Global `--yes` answers that confirmation; in noninteractive mode without it, the policy
is applied but the command reports pending container changes and exits unsuccessfully.
Run the printed `crowsl restart NAME` command when ready. A stopped incompatible container
is removed without deleting its volumes; its replacement starts only on a later manual start.
A missing container is not started by setting/reloading a profile.

Application installation only updates definitions and reports changes; it does not reload
instance policies. Ordinary starts use prepared snapshots rather than silently incorporating
new domains. Review release notes and explicitly reload when ready. Repeating a completed
set/reload does not unnecessarily restart containers or require additional confirmation.

For connectivity troubleshooting, see [diagnostics](diagnostics.md).

## Renamed presets

The development presets `codex`, `claude`, `gemini` and `copilot` are now named
`openai`, `anthropic`, `google` and `github-copilot`, respectively. Only their names
changed in that rename; the domain inventories were unchanged.
Existing instance settings and active policies are not automatically rewritten.
For an older development setup, explicitly select the corresponding new preset:

```bash
crowsl network set dev --profile openai
```

If legacy custom rules remain under `~/.config/crowsl/network/profiles/`, finish the reported
network preset migration with `crowsl upgrade`, then review the corresponding file under
`presets/` before switching. Instance-specific domain files are unaffected.
