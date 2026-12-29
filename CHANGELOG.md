# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `multirepo-check` reports `command-missing` if the configured command
  is not installed in the member directory or an ancestor through its Git
  root. Feature-scoped checks apply only to participating members with
  assigned tasks, including completed tasks. Members without assigned tasks
  or verification are not dispatched. A missing command stops the run before
  dispatch and the error explains how to install it.
- `speckit.multirepo.orchestrate --subagent` dispatches member agents in the
  host session while the workflow prepares governance and verifies each wave.
- Implementation dispatches write per-member logs and structured progress
  events, which the chat orchestrator polls and the HTML verification report
  lists as drill-down sources.

- While a dispatched agent runs, its output is appended live to the dispatch
  log and `events.jsonl` receives `task_done`, `heartbeat` and `idle` events
  (`idle_warning`, default 300 s).
- `on_permission_denied` (default `fail`): when the `devin` CLI reports a
  denied tool call, the agent is killed at once and the member fails with
  `blocked: true` instead of running until it gives up or times out.

### Changed

- A member dispatched through the CLI whose agent exits 0 but leaves tasks
  open is now `incomplete` (failed) even without a `## Verification` section;
  it used to be `completed`.
- Sequential dispatches now pipe the agent's output through the orchestrator
  (still shown live), so the agent no longer sees a terminal on stdout/stderr.
- `speckit.multirepo.implement` now requires workers to execute tasks directly
  in headless mode without delegating implementation. Mandatory extension hooks
  still run as part of the command protocol.
- Workspace audit takes its readiness results from `multirepo-check`,
  with manual checks as a fallback when the workflow is not installed
  or the active feature points to a missing directory.
- The implementation step writes both verification reports, including
  `verification/report.html`, on initial execution and when retried by
  `specify workflow resume`. The chat orchestrator reports the HTML
  path instead of generating the file.
- The help command reads the installed README for command and
  troubleshooting guidance.

### Removed

- The chat orchestrator's `--report-only` mode; resuming a failed
  implementation now refreshes the HTML automatically.

## [1.2.0] - 2026-12-16

Versions 1.0.1 and 1.1.0 were prepared but never published; their changes
ship in this release.

### Added

- Beta prereleases: every push to `develop` that passes CI publishes
  `vX.Y.Z-beta.N` (install with `install.sh ... --release vX.Y.Z-beta.N`); the
  five most recent are kept.

### Changed

- Static validation uses the same parsers: literal strings are checked too
  (`dry_run: "ture"` is now rejected up front), and `max_concurrency`,
  `dispatch_timeout` and `verify_retries` must be integers (`1.5` is rejected
  instead of being truncated).
- The step's source directory is now `step/multirepo_implement` (a valid
  Python package name, so linters and type checkers can analyze it). The step
  type, its installed directory (`.specify/workflows/steps/multirepo-implement`)
  and the release asset (`step-multirepo-implement-<tag>.zip`) are unchanged;
  only manual `--dev` installs from a clone use the new path.

### Fixed

- A step setting whose `{{ … }}` expression resolved to an unrecognized value
  silently fell back to its default: `-i dry_run=ture` dispatched every member
  for real, `missing=skpi` ran as `error`, `dispatch_timeout=abc` as `3600`,
  `verify_retries=-1` as `0`. Every setting now goes through one strict parser
  (`step/multirepo_implement/settings.py`), and an unparseable value fails the
  step before any dispatch, naming the setting, the value and its expression.
- An open task written with extra spacing after the bullet (`-  [ ] T002`)
  was reported as `]` in the `incomplete` error and the retry feedback. Task
  files are now read through a single grammar
  (`step/multirepo_implement/tasks.py`), covered by property-based tests.
- The README's step reference omitted the `model` and `bootstrap` settings,
  the `incomplete` verification status, and the `command`, `workspace`,
  `stopped_after_wave` and `dry_run` output keys. Statuses and per-member
  result shapes are now typed (`step/multirepo_implement/contract.py`), and
  tests fail when the README, the step docstring or the orchestrate command
  drift from them.

### Security

- `scripts/python/check_prerequisites.py` now runs Spec Kit's core script
  in-process with `runpy.run_path` instead of re-spawning the interpreter via
  `subprocess.run`, so `sys.argv` no longer reaches a subprocess sink. Arguments
  and exit codes are unchanged.
- Input validation before every subprocess call (CWE-78), centralized in
  `step/multirepo_implement/validation.py`:
  - bootstrap: a member `url` must be `https://`, `http://`, `ssh://`,
    `file://`, scp-like `[user@]host:path` or a local path; a leading `-`
    (git option injection), other schemes and remote helpers (`ext::`) are
    refused. The resolved member `path` must stay inside the central
    repository's parent directory. Invalid members fail the bootstrap with
    `refusing to clone: ...` before git runs;
  - `git check-ignore` never receives a path starting with `-` or holding `..`;
  - the step's `command` must be a bare command name and `model` a plain
    identifier (no paths, whitespace or shell metacharacters), checked at
    `validate`, after expression resolution and again at dispatch;
  - verification runs only `[<absolute sh>, "-c", <command>]`; the command
    must be non-empty, without control characters, and not start with `-`;
  - the bootstrap dry run applies the same validation, reporting refused
    members as `failed` instead of `would-clone`.
- `.extensionignore`: `specify extension add` now installs only the runtime
  files (`extension.yml`, `commands/`, `scripts/`, `README.md`, `LICENSE`,
  `config-template.yml`) into `.specify/extensions/multirepo/`. `tests/`,
  `step/`, `workflow/`, `docs/` and install tooling no longer land in member
  repositories (the step and workflows still install via
  `specify workflow (step) add`).

### Upgrade

- Re-run the same `install.sh` command you used originally on the central
  repository and on each member (`--release v1.2.0`). Manifests and
  configuration stay valid; a manifest member whose `url` or `path` was
  accepted before but is now rejected by the new validation fails with a
  `refusing to clone:` error instead of being cloned.

## [1.0.0] - 2026-11-23

First stable release. Requires Spec Kit ≥ 1.1.0. Extension id `multirepo`: every
agent command is `speckit.multirepo.<name>` (skill `speckit-multirepo-<name>`);
the workflows are `multirepo`, `multirepo-check` and `multirepo-bootstrap`,
and the custom step type is `multirepo-implement`.

### Fixed

- The commands' `scripts:` front matter names `scripts/bash/check-prerequisites.sh`
  (and the PowerShell and Python variants), which Spec Kit resolves inside the
  installed extension, but the package did not ship them: the first step of
  `/speckit.multirepo.tasks`, `.implement` and `.help` exited 127. The package
  now ships thin wrappers that delegate to the project's core scripts in
  `.specify/scripts/`.
- A member whose Verification commands all pass while its task file still has
  open `- [ ]` tasks is no longer reported `verified`: its verification status
  and Status column become `incomplete`, the step fails for it, and a retry
  (`verify_retries`) gets feedback listing the open tasks.
- `/speckit.multirepo.tasks` re-runs reset a member to `pending` when its task
  file gets new open tasks (a re-split, converge gaps, review findings), instead
  of keeping `verified`.
- The `after_tasks` hook is mandatory (`optional: false`): the core tasks
  command rewrites `tasks.md` and drops the orchestration table, which only the
  split rebuilds. In a repository without `.specify/workspace.yml` (a member)
  the split ends without changing anything.
- `- [ ]` lines inside HTML comments or fenced code blocks of a member task
  file are examples, not open tasks.
- The Python prerequisite wrapper returns the core script's exit code on
  Windows too; the PowerShell wrapper finds the core script in paths with
  `[ ]`.

### Changed (tests)

- The fake agents of the test suite check off the dispatched member's tasks,
  as a real agent does (`leave_open` / a `leave-open` sentinel keeps them open).

### Added

- **Workspace manifest** (`.specify/workspace.yml`): central specs repository
  plus member repositories, with `depends_on` ordering, optional per-member
  `constitution`, `url` (bootstrap remote) and domain topology; mono-repo
  layouts supported
- **`multirepo-implement` workflow step**: dispatches each member in
  dependency waves (Kahn), with `dispatch_timeout`, `missing`
  (`error` | `skip`), `skip_completed`, `stop_on_failure` and `dry_run`
- **Objective verification (router / worker)**: member task files end with a
  `## Verification` section whose shell checks decide, by exit code, whether
  a member is done; `verify_retries` re-dispatches with
  `verification/<member>.feedback.md`; results in `verification/report.md`
  and `verification/<member>.log`; verification-only members for cross-repo
  contract checks; `ready: false` holds a member and its dependents
- **Governance bundles**: the workspace, member/type and member-local
  constitution layers combined into `<feature>/governance/<member>.md` per
  dispatch, with fail-fast validation; `install.sh member` keeps a
  governance section in the member's `AGENTS.md`
- **Workflows**: `multirepo` (confirm gate → dispatch + verification →
  review gate), `multirepo-check` (readiness and topology dry run) and
  `multirepo-bootstrap` (clone missing members from their `url`)
- **Agent commands**:
  - `speckit.multirepo.orchestrate` (central, router side): implementation +
    validation of a feature already split into `tasks/<member>.md` —
    everything after `tasks` — from the agent chat. Takes the feature
    directory (default: the active feature), `--auto` (pre-approves the
    gates) and `--report-only`; aborts when the per-member task files are
    missing or `multirepo-check` reports `no-dispatch` / `no-integration` /
    `unknown-integration` / `constitution-missing`; runs `multirepo` in the
    background, relays its gates, and writes
    `<feature>/verification/report.html` — a standalone executive summary
    (inline CSS, no dependencies): verified/total, per-member table,
    *Requires attention* with expected vs actual exit per failing check, and
    the source files for drill-down
  - `speckit.multirepo.tasks` (central): splits the feature's tasks per
    member (also offered through the `after_tasks` hook)
  - `speckit.multirepo.implement` (member, worker side): headless-friendly
    implementation that runs the task file's Verification checks
  - `speckit.multirepo.workspace` (central): scaffolds and checks the
    workspace manifest
  - `speckit.multirepo.domain` (central): maps the domain topology
  - `speckit.multirepo.reverse` (central): baseline specs for existing code
  - `speckit.multirepo.help`: orientation, including "Who runs what, where"
- `install.sh` (central | member) with `--dev` and `--release` modes, in-place
  upgrades by re-running it, and `SPECIFY_BIN`

### Upgrade from 0.x

0.x used the id `multi-repo` for the extension, workflows and step. Upgrade
the central repository and every member together, after finishing paused 0.x
runs (they cannot be resumed afterwards), by re-running `install.sh`. It
installs and checks 1.0.0 first; only then does it remove the `multi-repo`
extension, carry `multi-repo-config.yml` over to `multirepo-config.yml` (backed
up in `.specify/multirepo-migration/` until then; an edited
`multirepo-config.yml` is kept) and, on the central repository, save the 0.x
workflow definitions to `.specify/multirepo-migration/workflows/` and remove
the `multi-repo*` workflows and the `multi-repo-implement`
step. See README → Upgrading an existing workspace.
