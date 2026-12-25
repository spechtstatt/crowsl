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
changes intended for the repository, follow the applicable issue-based or milestone-based
workflow. Track subsequent application changes in an issue before implementation.

Choose the workflow based on the requested scope. Use issue-based work for an
individual issue unless milestone-based work is requested. Use milestone-based
work when working through a milestone. For an exempt change without an issue,
use a descriptive branch and pull request, or the existing milestone branch
when working through that milestone. Ask if the intended scope is unclear.

### Issue-based work

1. Create a branch from `main` named `issue-<number>-<short-title>`.
2. Implement, review and verify the change. Commit and push the branch.
3. Open a pull request to `main`. Include the issue number and a short description
   in the title, a closing reference such as `Closes #123` in the description,
   and the verification results and any limitations.
4. Once the push and PR creation succeed, remove the worktree if it is clean and
   contains no other work that must be preserved.

### Milestone-based work

1. Reuse the existing branch for the milestone. If none exists, create
   `milestones/<milestone-name>` from `main`. Work in a dedicated worktree.
2. Implement each issue directly on the milestone branch. Review and verify each
   change, create a descriptive commit, and push the branch after completing it.
3. If an issue would benefit from separate review or parallel development, create
   an issue branch from the milestone branch and open a PR targeting the milestone
   branch. Merge it only after required checks and approvals pass.
4. Once an issue's changes are merged and pushed to the milestone branch, add the
   `in milestone branch` label. Keep the issue open until its changes reach `main`.
   Remove the label if the changes are reverted or the issue is deferred. If the
   label cannot be applied, report that limitation.
5. When the intended issues are completed or explicitly deferred, verify the
   combined milestone branch and open a PR to `main`. Name the PR after the
   milestone, link to the milestone page, and include a closing reference for each
   completed issue, such as `Closes #123`. Report verification results and limits.
6. After the PR is created, remove the worktree if it is clean and contains no
   other work that must be preserved.

Do not merge a PR into `main` without explicit authorization. If required checks
fail, approvals are missing, or a decision is needed, leave the PR open and
describe what remains.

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
