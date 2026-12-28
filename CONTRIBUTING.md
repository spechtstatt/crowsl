# Contributing to CroWSL

CroWSL is alpha software targeting Ubuntu WSL2 with rootless Podman and systemd user Quadlets.
Read the [README](README.md), [architecture](docs/architecture.md) and
[current readiness](docs/status.md) before substantial changes. Source availability does not mean
all integrations are validated or supported. AI-assisted contributions need the same review and evidence
as any other change. Coding assistants should also read [AGENTS.md](AGENTS.md).

## Branch and issue workflow

Create or identify a GitHub issue before implementing changes to the CroWSL
application. Documentation, assets, and similar non-application changes may
proceed without an issue. Changes that also affect application behavior still
require one.

**Investigation-only issues:** Issues may track research, design, feasibility studies or
proofs of concept without being assigned to a milestone. Define the expected outcome and
record findings, evidence and limitations in the issue or another agreed location. When no
repository changes are intended for integration, no branch, commit, pull request or merge is
required. Preserve any experimental or uncommitted work. If the investigation results in
changes intended for the repository, assign the work to an open milestone and follow the
milestone workflow below. Track application changes in an issue before implementation.

CroWSL changes flow through an open GitHub milestone. Do not start implementation
until its issue is assigned to an open milestone. An issue may be investigated
without an integration branch only when the work will not produce changes for the
repository; any resulting repository change must enter the milestone workflow.

### Issue-backed changes

1. Reuse the existing branch for the milestone. If none exists, create
   `milestones/<milestone-name>` from `main`, and work in its dedicated worktree.
   Do not create an issue branch or an issue pull request.
2. Implement, review and verify each change on the milestone branch. Commit and
   push the completed change directly to that branch, with a descriptive commit
   message that references the issue where useful.
3. After the commit reaches the milestone branch, apply the `in milestone branch`
   label. Keep the issue open until the milestone reaches `main`; remove the label
   if the work is reverted or deferred. Report if the label cannot be applied.

### Issue-less config, documentation and asset changes

Small changes limited to configuration, Markdown documentation or assets may omit
an issue only when they are scoped to the upcoming open milestone. Make and verify
them directly on the milestone branch, then commit and push them there. Changes
that affect application behavior or cross into other areas require an issue
assigned to the milestone.

### Completing a milestone

When its planned issues are complete or explicitly deferred, verify the combined
milestone branch and open one pull request to `main`. This is the only pull request
required for milestone work. Name it after the milestone, link to its milestone
page, include a closing reference for each completed issue, and report verification
results and limitations. Issues close when this pull request reaches `main`. Do not
merge it without explicit authorization. If checks fail, approvals are missing, or
a decision is needed, leave it open and describe what remains.

## Development workflow

1. Follow the branch and issue workflow above. Keep changes focused; do not edit generated `dist/`
   output as a substitute for its source. Never commit credentials, certificates, runtime data or caches.
2. Add focused failure, upgrade and repeated-execution tests where relevant. Use temporary files and
   PATH stubs for host-safe orchestration tests, without redesigning production code solely for mocks.
3. Choose validation proportional to the change. For small, localized changes, run the relevant
   focused tests and syntax checks; for example, `python3 -m unittest discover -s tests -p
   'test_instances.py'` for instance behavior. Run the full suite for broad or cross-cutting changes
   and before releases. State explicitly when it was not run. The full standard-library suite and
   Bash syntax checks require no pip packages:

   ```bash
   bash tests/run.sh
   git diff --check
   ```

   PowerShell-dependent tests skip when `pwsh` is unavailable. Report skips and missing tools,
   not just successes. Live Windows/WSL, Podman and systemd checks are explicit opt-ins; never
   mutate the development host or broaden permissions simply to make a test pass.
4. Build a candidate package when changing installed files or documentation:

   ```bash
   python3 scripts/package.py
   ```

   The installation manifest is the canonical runtime file list; packaging adds the Windows bootstrap
   and checksums. Inspect the generated tree/archive. Contributor docs and validation records stay
   in the source repository; image-level development instructions are intentional runtime files.
5. Review the diff, staged files and test results. Commit coherent, verified units with descriptive
   messages. Describe behavior changes, test results and outstanding
   target checks. Do not claim a working integration from scaffolds or mocked tests alone.

## Implementation principles

- Bash orchestrates; Python's standard library handles proxy/policy/structured parsing; PowerShell
  handles Windows. Keep cohesive Bash responsibilities in `lib/*.sh`; sourcing must not mutate state.
- Prefer simple existing paths over wrappers, duplicate validators and compatibility aliases. Preserve
  supported persisted formats deliberately, but remove superseded internal paths after refactors.
- Validate before mutation; use atomic replacement where appropriate and make setup repeatable.
- Keep diagnostics read-only except scoped temporary probes with guaranteed cleanup. Cleanup/pruning
  acts only on identified owned resources, supports dry-run and requires explicit destructive intent.
- Preserve instances, auth, workspace data, user policy additions and image selections. Never silently
  broaden permissions, reset unknown state or delete volumes during installation/onboarding/pruning.
- Security-sensitive changes must preserve the [architecture boundaries](docs/architecture.md),
  [network authorization semantics](docs/network.md) and [upgrade contract](docs/upgrades.md).
- Follow the [CLI conventions](docs/development/cli-conventions.md) and
  [console design spec](docs/development/console-design.md). Required unknown/failed live
  security observations must not become PASS. Keep Pi WebUI's offline evidence separate from
  its pending online checks. Paperclip stays experimental without real workflow checks.

## Technical and maintainer references

- [Pi-based image contract](docs/development/image-contract.md) covers required integration behavior,
  Git identity precedence and persistence, and the checklist for adding an application image.
- [WSL acceptance runner](docs/development/validation/wsl-acceptance.md) covers the test
  distribution, disposable WSL fixtures, first setup, template restore, login and upgrades.

- [Installer implementation](docs/development/installer.md) — manifest, ownership and failure recovery.
- [Distribution boundaries](docs/development/distributions.md) — where host-specific code belongs.
- [Browser-image acceptance](docs/development/validation/browser-images.md) — opt-in target procedure
  and dated evidence requirements.
- [Publication and releases](docs/development/releasing.md) — public-history/privacy review, licensing,
  security-reporting setup, release validation and GitHub configuration.

The validation directory contains dated evidence. Source audits are not proof of target execution.

## Editor setup

Open the repository root in VS Code or code-server. Shared `.vscode/` tasks run tests/packaging.
Python debugging uses optional `ms-python.debugpy`; Bash debugging uses optional `rogalmic.bash-debug`
and expects a Linux/WSL editor host. Select the intended interpreter; these extensions are not
application dependencies. Python debugging does not step into Bash subprocesses. Interactive debugger
sessions have not been validated here; command-line workflows are the portable baseline.

## Keeping documentation useful

- `README.md` introduces the product; `docs/index.md` routes users to maintained operator guides.
- `docs/development/` and this file serve contributors and maintainers, not installed runtime behavior.
- `AGENTS.md` contains repository-assistant instructions. `images/development/AGENTS.md` is different:
  it is shipped inside agent images and describes their restricted development environment.
- Give each fact one canonical topic home and link to it. Keep current contracts distinct from dated
  evidence; do not append task-by-task implementation narration to `docs/status.md`.
- Evidence needs date, commit/version, environment, commands, scope and results. Do not fabricate missing
  provenance. Keep only historically useful evidence in Git; obsolete task plans can stay in Git history.
- Update links and the runtime manifest together when reorganizing. Do not add contributor-only files
  to the runtime manifest just to satisfy links; link to the source repository where needed.
