# CroWSL console design

Use this spec for human-facing terminal output and line-based interaction in `crowsl`,
the Windows installer, and the PowerShell test runner. Apply the
[CLI interaction conventions](cli-conventions.md) for command syntax, indentation, prompt
defaults, and authorization. The transcripts use illustrative values.

## Design principles

| Principle | Console rule |
| --- | --- |
| Consistency and standards | Use the same terms, action verbs, and prompt patterns across Bash and PowerShell. Preserve literal command names, option spellings, and shell conventions. |
| Error prevention | Validate choices before side effects. Show the target and consequence before asking for approval. Default disruptive, destructive, or optional live actions to No. |
| Recognition rather than recall | Show available choices, current values, accepted keys, and the relevant command or configuration key at the decision point. Explain why an unavailable action is unavailable when that helps the user proceed. |
| Aesthetic and minimalist design | Keep the result and next action at normal verbosity. Move raw subprocess logs and implementation details to verbose output or a report when available. Omit repeated notices, decorative borders, and routine banners. |
| Hierarchy and emphasis | Lead with the outcome or blocker. Put the next action directly below it and put evidence or secondary details last. Use short headings only when they help navigate multiple blocks. |
| Alignment and balance | Use a shared left edge, two-space indentation for supporting rows, and spaces for columns. Keep both sides of a table readable. Switch to stacked label/value lines when columns would squeeze useful values. |
| White space, repetition, and rhythm | Keep related lines together. Use one blank line between blocks. Repeat the same label/value, check-result, or menu pattern within a workflow so the user can scan it. |
| Unity | Give one workflow a coherent order and vocabulary even when different components produce its output. Keep native tool output identifiable and avoid printing the same failure again at every layer. |
| Contrast and color | Keep essential text readable in the terminal's normal foreground. Use labels and position for hierarchy and status. Add color only as a secondary cue. |

CroWSL adapts Nielsen's usability heuristics to setup and recovery. Visual hierarchy, balance,
contrast, and grouping translate to text order and spacing in a terminal.
[Nielsen Norman Group usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/) ·
[Nielsen Norman Group visual design principles](https://www.nngroup.com/articles/principles-visual-design/) ·
[GOV.UK Design System spacing](https://design-system.service.gov.uk/styles/spacing/)

## Layout and rendering

- Start single-result commands with a plain sentence or the requested value. On longer
  screens, use sentence-case headings and put the most useful block first. Keep headings,
  notices, errors, and prompts flush left. Indent supporting rows and standalone example
  commands by two spaces.
- Aim for about 80 columns for authored text and review at about 60 columns. Wrap prose
  at word boundaries and align continuations with the text they extend. Put long paths or
  commands on their own lines. Preserve complete values, their quoting, and copy/paste
  usability. Allow the terminal to wrap a long literal visually.
- Use a simple list for one field per item, a table for comparable rows with short values,
  and stacked fields for long values. Keep columns local to their block. Help keeps its
  existing description column from the [CLI conventions](cli-conventions.md).
- Plain text is the baseline. Use ASCII for structural characters such as list markers
  and choice keys. Preserve the actual characters in user values. Keep output append-only
  by default so scrollback, transcripts, and assistive technology carry the same information.
  For slow operations, print meaningful milestones. Use counts only when the total is known.
- Before potentially long or quiet work, immediately print a message naming the operation
  with an active progress word (for example, `Preparing`, `Copying`, or `Processing`) and
  ending in `...`. Add meaningful stage messages where useful, without excessive repetition.
  Describe the actual work and keep messages useful in non-interactive logs.
- When adding color, use the host palette and leave its background alone. Reserve red for
  errors or failed checks, yellow for warnings or blockers, and green for a completed check.
  Keep the label visible in plain text. Verify legibility on light and dark themes, and avoid
  dim text for details users need. Disable CroWSL color for redirected output, hosts without
  color support, `TERM=dumb`, or a nonempty `NO_COLOR`. Check capability per output stream.
  [W3C use of color](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html) ·
  [W3C contrast guidance](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) ·
  [NO_COLOR convention](https://no-color.org/)

### Application name and version

- Start entry screens and workflows that install or test a release with one plain line
  containing the app name, version, and workflow when useful. This applies to the Windows
  installer, test runner, WSL login, CLI overview, and top-level help. Include the version
  in diagnostic reports when it helps identify the environment. Put the heading before the
  first choice or progress message, followed by one blank line.
- Read the version from the files that supply the workflow. The Windows installer shows
  the version from its selected `-Source`. The test runner shows its own version and
  identifies the test package separately when selected. For updates, distinguish the
  incoming version from the version already installed. Omit an unavailable version from
  the heading. Include the confirmed version in the outcome when installation or upgrade
  changed it.
- Keep routine commands such as `start`, `stop`, and `list` focused on their result.
  Keep version headings out of machine-readable output. `crowsl version` prints the
  version value alone.

## Message patterns

| Situation | Present it this way |
| --- | --- |
| Completed action | Say what changed and name the target. Add one next action if the workflow continues. |
| Progress | Name the current stage and target. Print a new line when the stage changes or the user needs to act. Keep noisy tool output available through existing verbose or log paths. |
| Warning | Use `Warning:` for a condition the user needs to know about when proceeding. Say what it affects. |
| Command error | Use `Error:` in plain text, or the host's equivalent error rendering. Name the failed action or invalid field and the actual problem. Give a concrete correction or a diagnostic command when one exists. |
| Unavailable choice | Group missing prerequisites by the action that resolves them. Lead with what the user can do now. If some choices are available, show the selectable menu first and put blocked choices in one compact block before the prompt. If none are available, give the next setup step and return without prompting. |
| Diagnostic results | Use one evidence-based result per check. Keep result, subject, and any reason in a predictable order. Show the scope of the run and the report path when a report was written. |

Use `PASS` for a check that ran and met its criteria, `FAIL` for a check that ran and
found a failure, and `SKIP` or the report's existing `NOT RUN` for checks that did not
run. Explain the reason for any unrun check. Use `UNKNOWN` when the evidence cannot
establish the outcome and preserve the check's failure semantics and existing report
contract. A saved network policy, a running instance, available Pi credentials, and
verified provider access are distinct facts. Say which one the command established.

Use sentence case and plain verbs. Name the specific edit, as in
`Set ubuntuImage to the path of your Ubuntu WSL2 export`. Put optional background after the fix.
Keep expected validation failures concise. Retain useful diagnostics and keep secrets out of
console output and saved reports.
[GOV.UK Design System error messages](https://design-system.service.gov.uk/components/error-message/)

## Interaction and output streams

- Use ordinary line prompts and numbered menus. Show one numbered choice per line. Use
  `0) Back` in a submenu and `0) Exit` when leaving the workflow. State whether multiple
  values are accepted and show the separator. Keep numbering stable during retries.
- Put the actual Enter default in brackets. Use `[Y/n]` or `[y/N]` for yes/no prompts.
  When Enter goes back, says no, or exits, make that behavior visible. Keep example values
  on their own line when an example could be mistaken for a default. After invalid input,
  show the accepted values and repeat the prompt with the preceding selections intact.
- Before a consequential prompt, show what will happen and where. Offer an existing dry-run
  command when it helps the user inspect the effect. Follow the authorization rules for
  `--yes`, `--non-interactive`, `--start`, and the runner's `-AllowWsl`. Before opening the
  Pi shell or another full-screen tool, give the instructions for completing the task
  and returning to CroWSL.
- Prompt only when interaction is allowed and the host has usable terminal input and
  output for the prompt. Scripted paths should return a meaningful exit status and name
  the required flag, parameter, or config key when input is missing. Keep Ctrl+C and
  explicit cancellation usable. A cancellation is a separate outcome from a failed check.
- In Bash, use stdout for requested results, especially structured data. Send errors,
  incidental warnings, and progress to stderr. In PowerShell, keep intended pipeline
  objects on the Success stream. Use the Error and Warning streams where appropriate,
  Information or host output for console notices, and Verbose for requested diagnostic detail.
  Preserve existing pipeline and report formats when updating human-facing prose. Keep
  machine-readable output free of headings, prompts, and escape sequences.
  [Command Line Interface Guidelines](https://clig.dev/) ·
  [Microsoft PowerShell output streams](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_output_streams)

Git's `clean --dry-run` gives users a way to inspect affected paths before deleting them.
Use the same preview-first pattern where CroWSL already supports it, such as
`crowsl template clean --dry-run`.
[Git clean documentation](https://git-scm.com/docs/git-clean)

### Shared routines

- In Bash, use `log` for result lines, `notice` for progress and guidance, `warn` for
  warnings, and `fail` for terminating errors. Use `ask_value` for free text,
  `select_choice` for numbered selections, and `confirm_action` for confirmations
  that accept `--yes`. Use `read_confirmation` after checking terminal availability
  when the action requires a separate answer, such as opening the Pi shell.
  [Bash helpers](../../lib/common.sh)
- In the PowerShell runner, use `Select-CroWSLTestItem` for menus and
  `Read-CroWSLTestConfirmation` for No-by-default confirmation. These routines put
  prompts and feedback on the console and return only the selected value.
  [PowerShell runner helpers](../../tests/CroWSL.TestCatalog.ps1)

## CroWSL word list

| Use | Meaning and usage |
| --- | --- |
| CroWSL / `crowsl` | Use **CroWSL** in prose and lowercase `crowsl` in commands. |
| Pi shell | Always use **Pi shell** for the interactive Pi session opened by `crowsl shell`. Use “Open the Pi shell” in help, onboarding, and recovery. Use **Bash shell** for `crowsl shell --terminal` and **WSL shell** for a shell in the WSL distribution. |
| Pi Terminal, Pi WebUI, Paperclip | Use these display names in menus and summaries. Keep CLI values literal where users type them, such as `-Variant pi-web` in PowerShell. |
| CroWSL instance | The named agent environment, for example `dev`. Use **instance** thereafter and **container** when discussing the Podman container specifically. |
| WSL distribution | The Ubuntu environment registered with WSL. Include its registered name when the action targets one. |
| agent image / Ubuntu WSL2 export / finished template | An agent image is built or used by Podman. An Ubuntu WSL2 export supplies the runner's plain Ubuntu input. A finished template contains a prepared CroWSL setup. |
| CroWSL package / source checkout | The package is the packaged release or candidate. The source checkout contains the development tree and source tests. |
| Windows workspace root folder / instance workspace folder / project folder / `/workspace` | Use **Windows workspace root folder** for the selected Windows directory, **instance workspace folder** for the chosen project inside it, and `/workspace` for the path inside the agent container. |
| network preset / network profile | Use **network preset** when asking users to choose a bundled option. Use **network profile** when discussing the instance selection or the identifier supplied to `--profile` or `-Profile`. Keep **saved** and **applied** explicit when they can differ. |
| set up / start / open / sign in | **Set up** prepares CroWSL or an instance. **Start** starts an instance. **Open** attaches the Pi shell or opens a browser. **Sign in** is the user action inside Pi. Keep the literal Pi command `/login`. |
| first setup / First crow | Use **first setup** for the user workflow with `crowsl crow`. **First crow** is the acceptance-runner stage name. Match stage names between the menu, guides, and report presentation. |

## CroWSL examples

### Windows installer

```text
CroWSL 0.3.0 installer

WSL distribution
Choose a dedicated Ubuntu WSL2 distribution for CroWSL.
CroWSL changes Windows integration settings in the selected distribution.
```

### First run of the PowerShell test runner

When a test distribution has just created its config and has no usable Ubuntu export,
finished template, or paused run, consolidate the shared blockers. This example assumes
the bundled CroWSL package is already available.

```text
CroWSL 0.3.0 test runner

No tests are available with the current inputs.

Tests that start from Ubuntu
  Config created: C:\WSL\tests\test-config.json
  ubuntuImage  Set to the path of a plain Ubuntu WSL2 export.
  ubuntuUser   Set to the non-root Linux user in that export.

After setting the inputs for your test, rerun from the tests folder:
  .\Invoke-CroWSLTests.ps1

Other test inputs
  Source tests
    Set sourceDirectory or supply a matching checkout with -Source.
  Existing setup / final template, Logged-in setup, Upgrade
    Place a finished template in templatesDirectory:
    C:\wsl\templates
  Resume login checks
    Start Logged-in setup to create a paused login run.
```

If a prerequisite is already satisfied, leave it out of the fix. When the Ubuntu export
path is set but the file is missing, print the configured path and name the key to edit.
Keep alternate paths such as `-Distro` with the stage they apply to. See the
[WSL acceptance guide](validation/wsl-acceptance.md) for prerequisites.

### Choose an agent variant

```text
Agent variants
  1) Pi Terminal
  2) Pi WebUI
  3) Paperclip (experimental)
  0) Exit

Choose one or more numbers separated by commas [1]:
```

### Hand off to the Pi shell

```text
Instance dev is running. Pi sign-in is required.

In the Pi shell, enter /login to sign in and /model to select a model.
Exit the Pi shell to return to CroWSL.

Open the Pi shell now? [Y/n]:
```

When the action cannot be offered interactively, show the available command.

```text
Open the Pi shell in a terminal:
  crowsl shell dev
```

### Report a diagnostic result

```text
Diagnostics for instance dev
  PASS  Selected workspace is visible to Podman
  SKIP  Running container checks (instance dev is stopped)

Start the instance before checking its running configuration:
  crowsl start dev
```

Use a positive result only for the check that produced it. Put the next command in
the same block as the explanation when a user needs to correct a single input.

```text
Error: Instance 'work' was not found.
List available instances:
  crowsl list
```

## Review console changes

- Check the first line, the next action, and consistent vocabulary against a real example.
- Review the normal result, missing inputs, invalid input, cancellation, and any partial
  result affected by the change. Verify that defaults and confirmations match the behavior.
- Check an ordinary terminal and a narrow, plain-text transcript. If color is used, also
  check light and dark themes, `NO_COLOR`, and redirected output. Verify that paths and
  commands are copyable and that pipeline data and exit status still match the command contract.
- Reuse the command's existing output and prompt helpers where they fit. Keep transcripts in
  reviews or focused tests when needed to verify behavior. Follow the repository validation
  rules for live Windows/WSL, Podman, and systemd checks.
