# CLI interaction conventions

These conventions apply to contributions from humans and coding assistants.
Use the [console design spec](console-design.md) for message patterns, terminal layout,
accessibility, and CroWSL terminology across Bash and PowerShell.

- Global `--yes` answers command confirmations; `--non-interactive` prevents prompts. Accept these before
  or after commands, but preserve literal arguments following `--`. Do not repeat global options per command.
- Keep configuration under `network` and diagnostics under `doctor`; request logs belong to `doctor network`.
- Use named options for configuration choices (`--profile`, `--image`, `--path`). Missing required choices prompt
  only in a terminal; optional settings keep defaults/current values. Resolve omitted existing instance names
  consistently: auto-select one, offer a menu for several, fail clearly in scripts when ambiguous. With no
  instances, plain `doctor` checks the installation and points to `crow`.
- Make optional technical settings automatic when a safe choice is available; do not make users
  recover from collisions with defaults. Browser instance creation selects an available local UI port
  without prompting; `--ui-port` is an explicit override. Every new instance also selects a stable,
  available preview port; `--preview-port` overrides it. Preserve saved ports on reconfiguration.
- Keep `install --source DIR` and template cleanup under Advanced help. Installation copies local application
  files; it is not onboarding or an online updater. Do not maintain redundant `init`/`doctor check` aliases.
- Global confirmation never guesses required names/paths or implicitly starts a new agent. Scripts need `--start`.
- `create` asks `[Y/n]` before starting a new instance in an interactive terminal. Use `--start` to request
  startup in scripts, or `--no-start` to suppress the question. `--yes` does not answer this optional prompt.
- Explicit network set/reload saves and applies the requested rules and reports additions/removals.
  Keep the internal snapshot-expansion guard for automatic paths; do not add a public approval step.
- Compare actual container network mode, proxy mounts and environment before suggesting restart.
  Confirm disruption of running agents separately; preserve volumes and never start stopped/missing agents implicitly.
- Use `[Y/n]` or `[y/N]` for confirmations, uppercase for the Enter default. Label lettered choices as
  `(C)ontinue / (N)ew name / (E)xit [c/n/E]:`. Keep free-text examples separate from defaults.
- Indentation conveys structure, not message type. Keep prompts, headings, standalone notices, warnings,
  and errors left-aligned. Indent menu choices, list items, and supporting details beneath a parent by two
  spaces; align wrapped continuations with the text they continue. Message prefixes do not add indentation.
- Use one blank line between status, instructions, and the following prompt or menu. Keep related lines
  together within each block. Put instructions for using and exiting a full-screen tool before asking
  whether to launch it, so users can read them before the tool takes over the terminal.
- End multi-line, human-readable completion output with one blank line before returning to the shell prompt.
- Keep help descriptions aligned at column 30 (one-based); long signatures get a separate description line.
- Record profile validation evidence in `config/network/validation.json`. The standard OpenAI preset has no status suffix; online profiles without recorded
  validation otherwise remain experimental. Never mark a profile
  checked based only on mocks/TLS probes. For runtime links, store the project URL once in `config/project.json`.
