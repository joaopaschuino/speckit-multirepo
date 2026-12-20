---
description: Run implementation and objective validation of an already-split feature across the workspace members from the agent chat (run in the central specs repository — router side)
scripts:
  sh: scripts/bash/check-prerequisites.sh --json --paths-only
  ps: scripts/powershell/check-prerequisites.ps1 -Json -PathsOnly
  py: scripts/python/check_prerequisites.py --json --paths-only
---

> **Central repository command (router).** This command runs in the **central specs repository** and drives the `multirepo` workflow that dispatches each member's agent and verifies its work. It is **not** `speckit.multirepo.implement`, which is the **worker-side** command that runs *inside a member repository* (usually dispatched headlessly by this workflow). Never run this command in a member repository.

## User Input

```text
$ARGUMENTS
```

**Removed option:** If the arguments contain a `--report-only` token, **STOP**
without running any workflow, even if `--auto` is also present. Explain that
the implementation step now writes `verification/report.html` whenever it
runs, including when a resume retries implementation. If the report exists
for the requested feature (or the active feature if none was specified),
give its absolute path. Do not dispatch or resume anything to find it.

Accepted forms (tokens in any order):

- `<feature-dir>` — the feature to orchestrate, a path under `specs/` (relative to the repo root, e.g. `specs/001-orders`, or absolute). Default: the active feature.
- `--auto` — non-interactive mode: the workflow's gates (`confirm`, `review`) are pre-approved and nothing is asked; the final report is still written and shown.
- Any other text is a note from the user (for example "only report, the review is mine"); honor it when it does not contradict the rules below.

## Purpose

This is the chat entry point for **everything after `tasks`**: implementation and validation of a feature whose tasks were already split per member by `speckit.multirepo.tasks`. It wraps the terminal workflows — `multirepo-check` (pre-flight) and `multirepo` (dispatch + verification) — so the user does not have to drive them by hand, relays the workflow's gates to the user, and finishes with an executive HTML summary for human review.

Scope rules that apply in every mode:

- **No spec, plan, or tasks generation.** This command never runs `speckit.specify`, `speckit.plan`, `speckit.tasks`, or `speckit.multirepo.tasks`, and never edits `spec.md`, `plan.md`, `tasks.md`, or `tasks/<member>.md`. When something is missing, it stops and names the command to run.
- **Validation is the workflow's, not yours.** Whether a member is done is decided by the exit codes of its `## Verification` checks, run by the orchestrator step (with `verify_retries` re-dispatches and `verification/<member>.feedback.md`). Never re-run checks yourself to "confirm", never mark a member verified from an agent's own report, and never edit member repositories.
- **Write scope.** This command writes only the run capture files `orchestrate.json` / `orchestrate.log` under `<feature>/verification/`. The reports (`report.md`, `report.html`), `<member>.log`, `<member>.dispatch.log`, `<member>.feedback.md` and `events.jsonl` belong to the workflow step.

## Step 1 — Resolve the feature

1. Confirm this is the central repository: `.specify/workspace.yml` must exist. If it does not, **STOP** with: `No workspace manifest at .specify/workspace.yml — run this command in the central specs repository (see /speckit.multirepo.workspace).`
2. If `$ARGUMENTS` names a feature directory, use it. Otherwise run `{SCRIPT}` from the repo root and take FEATURE_DIR from its JSON output. If neither yields a directory, **STOP** and ask the user for the feature path (with `--auto`: stop with the error).
3. Let FEATURE_DIR be the absolute path and FEATURE_REL its path relative to the repo root (POSIX separators) — the workflow input uses FEATURE_REL. FEATURE_DIR must exist.

## Step 2 — Precondition: per-member task files exist

Read `.specify/workspace.yml` (member `id`, `tasks_file` — default `tasks/<id>.md`). The feature is ready for orchestration only when **at least one** member's task file exists under FEATURE_DIR (these are the product of `speckit.multirepo.tasks`).

If none exists, **STOP without running anything**:

```text
No per-member task files in <FEATURE_REL>/tasks/ — this feature has not been split yet.
Run speckit.multirepo.tasks in this central repository first (after speckit.tasks), review the tasks/<member>.md files, then run this command again.
```

List the members that will participate (those with a task file), the members without one (not participating), and — for each participating file — whether it has a `## Verification` section. A participating member with no verification section will finish as `completed`, never `verified`: warn the user (it is not an error).

## Step 3 — Pre-flight: `multirepo-check`

Run from the repo root:

```sh
specify workflow run multirepo-check -i feature=<FEATURE_REL> --json
```

The JSON on stdout is the run outcome (`run_id`, `status`, `error`); the step's output is persisted in the run state: read `.specify/workflows/runs/<run_id>/state.json` and take `.step_results.check.output` (`members` — one entry per declared member, keyed by `repo`, with `status`, `reason`, `participant` — plus `waves`, `not_ready`, `missing`). Consider only the members the implementation would dispatch: participating (`participant: true`) and not held (no `ready: false`). A held member is excluded by the workflow before its configuration or local presence is checked, so its status never blocks the run — it is only reported (see `not_ready` below).

- **Configuration errors — abort.** When any participant has status `no-dispatch`, `no-integration`, `unknown-integration`, `command-missing`, or `constitution-missing`, **do not dispatch**. Report a diagnostic table (member, status, `reason`) and the fix for each:
  - `no-integration` / `unknown-integration` → the member's `.specify/integration.json` or the manifest's `integration` field (re-run `specify init --here --integration <agent>` in the member, or fix the manifest);
  - `no-dispatch` → the member's integration has no headless CLI dispatch; pick an integration that supports it;
  - `command-missing` → the configured command is not registered for the member's integration; for the default command, install or re-register multirepo in the member with `specify extension add`;
  - `constitution-missing` → the `constitution` file declared in the manifest does not exist in the central repository.
  Then **STOP**.
- **Locally absent members** (`not-cloned`, `not-initialized`) → the default `missing: error` would abort the run. Report them with the fix for each: `not-cloned` → `specify workflow run multirepo-bootstrap` (clones members with a manifest `url`); `not-initialized` → the checkout exists but is not a Spec Kit project, so bootstrap does not touch it — run `specify init --here --integration <agent>` in that member, then install the extension there (`install.sh member <path>`). Interactively, offer to continue with `-i missing=skip` (only the ready members are dispatched) and wait for the answer; with `--auto`, **STOP** — never skip members silently.
- `not_ready` members (held by `ready: false`, with `held_reason`) are reported and are not an error — whatever their status, they are neither configuration errors nor locally absent for this run.
- Show the dispatch plan: the waves (in order) and the participating members of each.

If the check itself fails (non-zero exit, unparseable JSON), report its error and **STOP**.

## Step 4 — Run `multirepo` and poll its output

Dispatches are long: each member may take up to `dispatch_timeout` seconds (default 3600) per dispatch, plus every verification command, times `1 + verify_retries` attempts. Never block on the command with a short tool timeout and never assume a quiet terminal means a hung run.

1. **Confirm gate.** Interactively, show the plan from Step 3 and ask the user to approve the dispatch (this is the workflow's `confirm` gate); a rejection ends the command with nothing dispatched. With `--auto`, it is approved.
2. **Start the run in the background**, capturing stdout (the final JSON) and stderr (the live stream of the member agents) separately. Pass `-i confirm=approve` (the user already decided in 1). Interactively, leave `review` unset so the review gate pauses for the user; with `--auto`, pass `-i review=approve` too. Forward the user's own `verify_retries`, `dispatch_timeout`, or `missing=skip` choice as `-i key=value` when they gave one.

   Before launching, note the current end of `verification/events.jsonl` if it exists; the workflow appends events across runs.

   ```sh
   mkdir -p <FEATURE_DIR>/verification
   specify workflow run multirepo -i feature=<FEATURE_REL> -i confirm=approve [-i review=approve] [-i …] --json \
     < /dev/null > <FEATURE_DIR>/verification/orchestrate.json 2> <FEATURE_DIR>/verification/orchestrate.log &
   ```

   Always redirect stdin from `/dev/null`: the workflow pauses the `review` gate only when stdin is not a TTY, and a background job in a job-controlled shell may still inherit the terminal.

3. **Poll** until the process exits: every 30–60 s, read the new lines of `orchestrate.log` and `verification/events.jsonl`, and check the Status column of `<FEATURE_DIR>/tasks.md` (`dispatched` → `verified` / `completed` / `failed` / `incomplete`). For members with Status `dispatched` in this run, also read the tail of `verification/<member>.dispatch.log` if present. Captured output is appended only when an attempt ends; use the events to tell which members are still running, even when a log has no new output. Give the user a short update summarizing what each agent is doing (wave/member, dispatch or verification attempt and its state), not raw logs. Keep polling for as long as the run is alive; only consider it stuck when no new log output, event or Status change appeared for longer than `dispatch_timeout` — then report it and ask the user whether to keep waiting (with `--auto`: keep waiting; the step's own watchdog kills a dispatch that exceeds `dispatch_timeout`).
4. **Read the outcome.** `orchestrate.json` holds the run outcome: `run_id`, `status` (`completed` / `paused` / `failed` / `aborted`), `gate` (when paused: `step_id`, `message`, `options`), and `error`. The implement step's output is in the run state, `.specify/workflows/runs/<run_id>/state.json` → `.step_results.implement.output` (`results` per member — `repo`, `status`, `attempts`, `error`, `exit_code`, `timed_out`, `dispatch_log`, `verification` — plus `verification`, `verification_summary`, `verification_report`, `verification_report_html`, `failed`, `missing`, `not_ready`, `waves`, `stopped_after_wave`). If stdout is not valid JSON, report the tail of `orchestrate.log` and **STOP**.
5. **Relay gates.** When `status` is `paused` with `gate.step_id == "review"`: show the `verification_summary` and the report path from `verification_report_html` (or `verification_report` if HTML is unavailable), and ask the user to approve or reject — the same choice the terminal gate offers. Then continue the run:

   ```sh
   specify workflow resume <run_id> -i review=<approve|reject> --json \
     < /dev/null > <FEATURE_DIR>/verification/orchestrate.json 2>> <FEATURE_DIR>/verification/orchestrate.log
   ```

   (any other paused gate: relay its `gate.message` and `gate.options` the same way, passing the gate's verdict input on resume). With `--auto` no gate pauses; if one does anyway, resume it with `approve` and say so in the report.

A dispatch failure is a normal outcome, not a crash: the step writes the reports and the per-member verification files before returning, and the run can be resumed after the failing member is fixed. Do not resume a failed run on your own — whether to fix and resume is the user's decision.

## Step 6 — Report to the user

Answer in the user's language, briefly:

- The final status and `<verified>/<total> members verified`, then one line per member (status, attempts, failed checks).
- **The absolute path of `<FEATURE_DIR>/verification/report.html`**, as returned in `verification_report_html`, whenever the step wrote it. Its footer lists `verification/<member>.dispatch.log` and `verification/events.jsonl` when available for drill-down. If HTML is unavailable, say so and show `verification_report` if present.
- Next step, by outcome:
  - all verified, run `completed` → review the members' diffs and open their PRs (each member's change is a pure implementation diff);
  - a member `failed` → fix it in that member repository (the report's *Requires attention* section and `verification/<member>.feedback.md` say what broke), then resume with `specify workflow resume <run_id>` or run this command again. The implementation step skips members whose task files are fully checked off and whose checks still pass (`skip_completed`) and refreshes both reports when it re-runs;
  - `missing` / `not-ready` members → `multirepo-bootstrap`, or remove `ready: false` and run again;
  - review rejected (`aborted`) → the dispatched code stays in the members; nothing was merged.
