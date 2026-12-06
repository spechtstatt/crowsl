# Start, stop and register an agent

## First setup

`crowsl crow` is guided first-time sandbox setup, not an application updater. It is safe
to rerun and preserves existing instances, settings and data. The former `init` alias is
not exposed. Install/update application files with the Windows installer; the Advanced
`install --source DIR` command is the local-file installation backend for contributors.


Interactive setup shows examples for instance names and Windows workspace paths.
If a name already exists, choose **Continue**, **New name**, or **Exit** (the default).
Continue preserves the instance's settings and data; configuration changes use the
dedicated configuration commands, not re-running setup with different flags.

For a new instance, select Pi Terminal (recommended), Pi WebUI, or experimental Paperclip.
`--image` skips selection; `--profile` supplies the network choice. Existing instances retain their image.
Scripted creation requires an explicit image rather than silently choosing Pi.

Workspace and project folders must already exist. A proposed Windows root is checked
using a temporary read-only mount before changing the managed mount configuration.
Interactive invalid paths are requested again; explicit invalid command-line paths fail
instead of prompting. The project prompt shows the selected root: enter e.g. `Project A`
for `C:\My Projects\Project A`, or `.` for the whole root. Spaces need no quotation marks
at prompts (quote paths when passing them as shell arguments). Paths escaping the root,
including symlinks outside it, remain rejected. Real drvfs preflight still needs WSL validation.

Run `crowsl crow` inside WSL as your normal Linux user. Once a new instance is configured successfully,
interactive setup asks `Start instance NAME now? [Y/n]:`. Answering yes starts the container and its required
services, not a terminal shell. Answering no leaves it configured for a later `crowsl start NAME`.

The command prints only the everyday commands: `crowsl start NAME`, `crowsl stop NAME` and `crowsl shell NAME`.
If only one instance exists, its name may be omitted; multiple instances prompt for selection in a terminal or
require a name in scripts. Browser URLs are printed by the start action, including when setup starts an instance.
Detailed troubleshooting/WSL guidance belongs to `crowsl doctor`, not the initial setup summary.

There is **no agent boot autostart**. Starting now is a one-time action, not permission to start on the next boot.
Old persisted autostart settings are ignored. Re-running setup regenerates managed Quadlets without a boot target
and reloads systemd only when that definition changed; it does not stop/replace an existing running instance.
This cannot override unrelated host-level startup automation created outside CroWSL.

### Create an instance directly

`crowsl create` uses the same manual-start policy. In an interactive terminal, it asks
`Start instance NAME now? [Y/n]:` after creating the instance. Press Enter or answer yes to start it;
answer no to leave it stopped. Use `--start` to start after creation in a script, or `--no-start`
to suppress the prompt. Without a terminal, creation does not start unless `--start` is supplied.
Global `--yes` does not answer this optional startup question.

### Scripted setup

- Without a terminal, setup does not ask the start question and does not start an instance implicitly.
- `--start` explicitly requests a start after successful setup, including for an existing selected instance.
- `--no-start` suppresses the question/start even in an interactive terminal.
- `--yes` is a global option for command confirmations, not required values or new-agent startup.
- Interactive dependency installation defaults to Yes (`[Y/n]`); scripts still need
  `--yes`. Instance removal and pruning/trust removal confirmations default to No.
- `--runtime-only --start` and conflicting start flags are rejected before runtime setup.
- Repeated setup of an existing instance prints guidance but does not offer another implicit start.

A normal explicit start is idempotent when the instance is already running; it does not restart it,
but still checks readiness. Start and restart show a warm-up notice and wait up to 120 seconds
for readiness after systemd starts the container. Paperclip must report `status: ok` from `/api/health`;
Pi Web must answer its workspace API through the local UI forwarding. Pi Terminal checks that the
container can execute commands and that Pi is installed. These readiness probes do not make model requests.

Before the readiness wait, bundled Pi images inspect the instance-local Pi configuration using the
installed Pi SDK. Credentials must apply to the selected provider and an explicit model must
be selected. This is a local configuration check, **not** proof of token validity or network access;
no model request or OAuth refresh is performed. Missing credentials or model selection offers to
open the **Pi shell** for `/login` and `/model`. After the user exits, CroWSL rechecks setup before
starting the 120-second UI wait. Declining or incomplete setup leaves the instance running, returns
a nonzero status, and prints `crowsl shell NAME` and `crowsl doctor NAME`, not a ready/UI announcement.
Unknown inspection failures are reported as unknown, not as missing credentials.

The Pi-shell offer requires an interactive terminal. `--non-interactive` never prompts, and `--yes`
never implicitly attaches a shell. Explicit `crowsl shell NAME` and `--terminal` remain repair paths:
they start the container without setup prompts or waiting for a possibly broken browser application.
After configuring Pi through an explicit shell command, rerun `crowsl start NAME` to complete browser
readiness and initial Paperclip preparation.

On success, CroWSL prints the application name and browser URL (for browser images). On timeout,
it explains that the instance remains running, marks the URL as available once ready, and suggests
`crowsl doctor NAME`. Timeout/failure returns a nonzero exit status. Ctrl+C cancels waiting without
stopping the instance. A service that stops or fails during the wait is reported separately.

## Apply instance configuration changes

After changing an instance's image, workspace or other container settings with
`crowsl configure NAME`, run `crowsl restart NAME`. Restart regenerates the service
definition, stops the instance, removes its old container and starts a fresh one.
It also starts a previously stopped instance.

Restart preserves shared workspace files and persistent volumes, including credentials,
sessions, application data and managed development SDKs. Running processes, in-memory
work and changes stored only in the container's writable layer are lost.
Restart does not rebuild images or upgrade CroWSL; use `crowsl upgrade` for installed-release
updates. Use `delete` followed by `create` only when deliberately resetting saved data.

### Pi workspace aliases

`/workspace` remains the canonical container mount and the default for shells and scripts.
Supported bundled Pi images can expose a project-specific alias under `/pi/<number>/<project>`;
the alias points to the same mounted project. CroWSL creates and checks it before starting Pi.
The agegr Pi WebUI launch link uses the alias for new chats. Clients can also use `/workspace`
or ignore the alias. Older images without alias support continue to use `/workspace` until upgraded.

Alias components are derived from the project path relative to the configured Windows workspace
root. The persistent WSL root registry reuses an existing root identity by its normalized path,
so returning to the same root keeps its aliases. For example, `ClientA/ScriptRig` under root `0`
becomes `/pi/0/ClientA~ScriptRig`. Within a project component, `~` is encoded as
`+7E`, and each other character that is unsafe in a path component is encoded as `+XX` using its
byte value in uppercase hexadecimal. This keeps separators and special characters unambiguous.
Starting the same project again recreates the same alias. Switching projects changes the alias;
chats saved with the previous alias cannot use it to start work in the new project. Chats saved
under `/workspace` are unaffected by aliases and could open against another project if the
instance's mount changes. Use a separate instance to keep those chats tied to their project.

On startup CroWSL checks that the selected project is writable from WSL by creating and removing a
temporary file. It also checks that Podman can see the workspace mount.

Changing to a previously unused Windows workspace root normally creates a new root identity, even if a project
has the same relative path under the new root. When **moving the same projects** without changing
their relative paths, stop the instances and use:

```bash
crowsl workspace set --path 'E:\Projects' --keep-aliases
```

Then start the instances through CroWSL to apply the updated mount. `--keep-aliases` deliberately
reuses the old root identity across the global root change; use it only when the same projects were
moved and their relative paths stayed the same. Both paths retain that identity when revisited.

## Provider and agent registration

```bash
crowsl shell dev              # Open the Pi shell; --terminal opens a Bash shell
```

The command starts the selected instance if needed. Run `/login` in Pi and select your provider.
Use `/model` to select a default model if needed. This is CroWSL's intended provider setup for
Pi Terminal, Pi WebUI, and Paperclip's bundled Pi local agent. Sign in to the same instance you
intend to use in the browser. Each instance keeps its own credentials in persistent Pi state.
Keep credentials out of image recipes and workspace files.

Use `crowsl doctor` for troubleshooting and see the [current validation status](status.md)
for browser integration coverage. Optional Paperclip adapters manage their own credentials.

For browser images, `crowsl start dev` starts the server/UI forwarding and, once agent setup is
complete, prints the local endpoint; no terminal attachment is required on subsequent starts.
The readiness wait accounts for application initialization after the container starts.

## WSL is a separate lifecycle

From Windows PowerShell (substitute your distribution name):

```powershell
wsl -d Ubuntu
```

Inside WSL, stop instances gracefully before terminating the distribution:

```bash
crowsl stop dev
# Or, to stop every configured CroWSL instance:
crowsl stop --all
```

Then, from Windows PowerShell:

```powershell
wsl --terminate Ubuntu
```

Termination ends running processes; it does not suspend/checkpoint the agent. Workspaces and named volumes
persist, but in-memory work is not automatically resumed. CroWSL does not configure Windows-login startup or
terminate WSL from Linux. The supporting proxy may start with the WSL user manager; agent instances remain manual.
Closing a terminal is not a reliable way to stop instances or guarantee WSL stays alive indefinitely.

## Delete an instance

```bash
crowsl delete dev
```

After confirmation, this permanently deletes the container, instance configuration and network
additions, generated services, and all three instance-owned volumes (`crowsl-dev-pi`,
`crowsl-dev-paperclip`, `crowsl-dev-dev`) when present, including data from earlier image selections.
Credentials, sessions, installed SDKs/caches and Paperclip database/configuration/files are lost.
Shared workspace files, images, global settings/policies and custom mounted data are not deleted.
Creating another instance with that name starts with fresh managed volumes after successful deletion.
Scripts must supply global `--yes`; `--non-interactive` alone does not authorize deletion.
The former `remove` command is replaced by `delete`; there is no data-preserving alias.

Deletion stops on container/volume errors and keeps the instance definition for retry. Some volumes
may already have been deleted if a later deletion fails; this operation is not transactional.
Volumes still used by another container are not forcibly deleted. Previously orphaned volumes from
instances already removed by older versions need separate manual review.
