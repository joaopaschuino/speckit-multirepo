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
the implementation step writes `verification/report.html` on implementation
and verification runs, including when a resume retries implementation. If the report exists
for the requested feature (or the active feature if none was specified),
give its absolute path. Do not dispatch or resume anything to find it.

Accepted forms (tokens in any order):

- `<feature-dir>` — the feature to orchestrate, a path under `specs/` (relative to the repo root, e.g. `specs/001-orders`, or absolute). Default: the active feature.
- `--auto` — non-interactive mode: the workflow's gates (`confirm`, `review`) are pre-approved and nothing is asked; the final report is still written and shown.
- `--subagent` — dispatch member agents in this session using the host's subagent mechanism; the workflow still prepares governance and verifies. Incompatible with `--report-only`; reject that combination before running anything.
- Any other text is a note from the user (for example "only report, the review is mine"); honor it when it does not contradict the rules below.

## Purpose

This is the chat entry point for **everything after `tasks`**: implementation and validation of a feature whose tasks were already split per member by `speckit.multirepo.tasks`. It wraps the terminal workflows — `multirepo-check` (pre-flight) and `multirepo` (dispatch + verification) — so the user does not have to drive them by hand, relays the workflow's gates to the user, and finishes with an executive HTML summary for human review.

Scope rules that apply in every mode:

- **No spec, plan, or tasks generation.** This command never runs `speckit.specify`, `speckit.plan`, `speckit.tasks`, or `speckit.multirepo.tasks`, and never edits `spec.md`, `plan.md`, or `tasks/<member>.md` itself. It only edits the existing Status cells in `tasks.md` to record an external dispatch. When something is missing, it stops and names the command to run.
- **Validation is the workflow's, not yours.** Whether a member is done is decided by the exit codes of its `## Verification` checks, run by the orchestrator step (with `verify_retries` re-dispatches and `verification/<member>.feedback.md`). Never re-run checks yourself to "confirm", never mark a member verified from an agent's own report, and never edit member repositories.
- **Write scope.** Aside from those Status cells, this command writes only the run capture files `orchestrate.json` / `orchestrate.log` under `<feature>/verification/`. The reports (`report.md`, `report.html`), `<member>.log`, `<member>.dispatch.log`, `<member>.feedback.md` and `events.jsonl` belong to the workflow step.

Before following Steps 1–3, check whether the host can launch and await in-session subagents whose changes land in the member checkouts the workflow verifies. If `--subagent` was requested but the host cannot do this, warn the user and use the normal flow, including its ordinary pre-flight. Otherwise, in subagent mode add `-i dispatch=external` to the Step 3 check so it evaluates readiness without requiring a headless integration or command registration.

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

List the members with a task file as candidates, and use Step 3 to determine actual participation. Warn that a participating member without a `## Verification` section can finish as `completed`, never `verified`.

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

## Step 4 — Dispatch and verify

**Confirm gate (both modes).** Interactively, show the plan from Step 3 and ask the user to approve the dispatch (this is the workflow's `confirm` gate); a rejection ends the command with nothing dispatched. With `--auto`, it is approved.

### With `--subagent`

1. From the central repository, run the bundle preview before launching any agents:

   ```sh
   specify workflow run multirepo -i feature=<FEATURE_REL> -i dispatch=external -i phase=bundles -i confirm=approve -i review=approve [-i missing=skip] --json < /dev/null
   ```

   Forward an agreed `missing=skip` to every run in this mode. Read the preview run's `state.json` → `.step_results.implement.output.results` for each member's `governance` path, and use its `waves` and `members` (including member checkout paths) as the dispatch plan. If preparation fails or the plan differs from the approved pre-flight, do not dispatch. A bundle preview does not replace the verification report.

2. Follow the waves in order. Before dispatching a wave, let the workflow decide which members to skip:

   ```sh
   specify workflow run multirepo -i feature=<FEATURE_REL> -i dispatch=external -i phase=precheck -i through_wave=<ZERO_BASED_WAVE_INDEX> -i confirm=approve -i review=approve [-i dispatch_timeout=…] [-i missing=skip] --json < /dev/null
   ```

   Read this run's `state.json` → `.step_results.implement.output.results`. Do not launch subagents for results with `status: skipped` or members marked `verify_only` (the workflow runs their contract checks after the wave). The precheck uses the step's `skip_completed` decision: checked-off tasks and passing objective checks, when any are configured. Do not infer completion from the Status cells, which may be stale. A failed objective precheck makes the member eligible for dispatch; include its failed check details from the result in the prompt. If the precheck run itself fails or does not return results for the wave, stop rather than guessing which members to launch.

   For each remaining ready participant, launch a subagent in its member checkout using the host's subagent tool. Pass the absolute member checkout, the absolute feature directory (set `SPECIFY_FEATURE_DIRECTORY` to it and `SPECIFY_FEATURE_NO_PERSIST=1` when running worker commands), the member's task path from the manifest relative to that feature, and the governance bundle's absolute path. Have the subagent follow the worker-side `speckit.multirepo.implement` instructions non-interactively, with the relative task path and the bundle as arguments; supply the worker instructions if the host cannot load the command by name. The subagent implements only that slice and checks off completed tasks in its own central task file. It must not edit the central Status table, write verification artifacts, or change another member. As each member is launched, update only its Status cell in the central `tasks.md` to `dispatched`. Members in one wave may run in parallel; wait for every launched subagent to settle before verifying. If the host fails to launch a member, report the failure and stop rather than treating it as dispatched. A subagent's report is not verification.

3. After each wave, verify the dispatched prefix, never the later waves. From the central repository run:

   ```sh
   specify workflow run multirepo -i feature=<FEATURE_REL> -i dispatch=external -i through_wave=<ZERO_BASED_WAVE_INDEX> -i confirm=approve [-i review=approve] [-i dispatch_timeout=…] [-i missing=skip] --json \
     < /dev/null > <FEATURE_DIR>/verification/orchestrate.json 2> <FEATURE_DIR>/verification/orchestrate.log
   ```

   Create the capture directory first. For intermediate waves pass `-i review=approve` so only the last run asks for review; on the last wave leave `review` unset unless `--auto`. If there are no ready waves, run once without `through_wave` so missing and held members still get a report. Read the JSON and the corresponding `state.json` → `.step_results.implement.output.results` after every run, even on a non-zero exit. Check the run outcome before proceeding. The prefix includes earlier waves so the workflow's current report covers all members reached so far.

4. If verification is `failed` or `incomplete`, dispatch only the affected implementation members with launches left, in dependency order and using `verification/<member>.feedback.md` as additional context, then repeat verification for the same prefix. Track launches yourself: `verify_retries` (default 0) is the number of **additional** launches per member, not a count of verification runs. If a previously skipped member now fails, its first launch does not consume a retry. Do not launch agents for verification-only members or retry an invalid run/missing workflow result as if it were a failed check. Do not advance to the next wave until the current prefix succeeds. If a failure cannot be retried or retries run out, stop dispatching and report the latest failed run.

5. On the final run, relay any review gate as described below under **Relay gates**, then report the outcome.

### Normal background dispatch

Dispatches are long: each member may take up to `dispatch_timeout` seconds (default 3600) per dispatch, plus every verification command, times `1 + verify_retries` attempts. Never block on the command with a short tool timeout and never assume a quiet terminal means a hung run.

1. **Start the run in the background**, capturing stdout (the final JSON) and stderr (the live stream of the member agents) separately. Pass `-i confirm=approve` (the user already decided at the confirm gate). Interactively, leave `review` unset so the review gate pauses for the user; with `--auto`, pass `-i review=approve` too. Forward the user's own `verify_retries`, `dispatch_timeout`, `on_permission_denied`, `idle_warning`, or `missing=skip` choice as `-i key=value` when they gave one.

   Before launching, note the current end of `verification/events.jsonl` if it exists; the workflow appends events across runs.

   ```sh
   mkdir -p <FEATURE_DIR>/verification
   specify workflow run multirepo -i feature=<FEATURE_REL> -i confirm=approve [-i review=approve] [-i …] --json \
     < /dev/null > <FEATURE_DIR>/verification/orchestrate.json 2> <FEATURE_DIR>/verification/orchestrate.log &
   ```

   Always redirect stdin from `/dev/null`: the workflow pauses the `review` gate only when stdin is not a TTY, and a background job in a job-controlled shell may still inherit the terminal.

2. **Poll** until the process exits: every 30–60 s, read the new lines of `orchestrate.log` and `verification/events.jsonl`, and check the Status column of `<FEATURE_DIR>/tasks.md` (`dispatched` → `verified` / `completed` / `failed` / `incomplete`). For members with Status `dispatched` in this run, also read the tail of `verification/<member>.dispatch.log` if present. Agent output is appended to it live. Tell the user right away about these events: `blocked` (the agent was killed because a tool call was denied; no need to wait for the rest of the run to explain the fix, which is in the member's `error`), `permission_denied` (it went on), and `idle` (no output or file change for `idle_warning` seconds — it may be stuck or in a long build). Use `task_done` and `heartbeat` to report progress. Give the user a short update summarizing what each agent is doing (wave/member, dispatch or verification attempt and its state), not raw logs. Keep polling for as long as the run is alive; only consider it stuck when no new log output, event or Status change appeared for longer than `dispatch_timeout` — then report it and ask the user whether to keep waiting (with `--auto`: keep waiting; the step's own watchdog kills a dispatch that exceeds `dispatch_timeout`).
3. **Read the outcome.** `orchestrate.json` holds the run outcome: `run_id`, `status` (`completed` / `paused` / `failed` / `aborted`), `gate` (when paused: `step_id`, `message`, `options`), and `error`. The implement step's output is in the run state, `.specify/workflows/runs/<run_id>/state.json` → `.step_results.implement.output` (`results` per member — `repo`, `status`, `attempts`, `error`, `exit_code`, `timed_out`, `blocked`, `dispatch_log`, `verification` — plus `verification`, `verification_summary`, `verification_report`, `verification_report_html`, `failed`, `missing`, `not_ready`, `waves`, `stopped_after_wave`). If stdout is not valid JSON, report the tail of `orchestrate.log` and **STOP**.

**Relay gates.** When `status` is `paused` with `gate.step_id == "review"`: show the `verification_summary` and the report path from `verification_report_html` (or `verification_report` if HTML is unavailable), and ask the user to approve or reject — the same choice the terminal gate offers. Then continue the run:

   ```sh
   specify workflow resume <run_id> -i review=<approve|reject> --json \
     < /dev/null > <FEATURE_DIR>/verification/orchestrate.json 2>> <FEATURE_DIR>/verification/orchestrate.log
   ```

   (any other paused gate: relay its `gate.message` and `gate.options` the same way, passing the gate's verdict input on resume). With `--auto` no gate pauses; if one does anyway, resume it with `approve` and say so in the report.

A failed run is a normal outcome, not a crash: the step writes the reports and the per-member verification files before returning. Except for the subagent retries described above, do not resume or retry a failed run on your own — whether to fix and resume is the user's decision.

## Step 6 — Report to the user

Answer in the user's language, briefly:

- The final status and `<verified>/<total> members verified`, then one line per member (status, attempts, failed checks).
- **The absolute path of `<FEATURE_DIR>/verification/report.html`**, as returned in `verification_report_html`, whenever the step wrote it. Its footer lists `verification/<member>.dispatch.log` and `verification/events.jsonl` when available for drill-down. If HTML is unavailable, say so and show `verification_report` if present.
- Next step, by outcome:
  - all verified, run `completed` → review the members' diffs and open their PRs (each member's change is a pure implementation diff);
  - a member `failed` → fix it in that member repository (the report's *Requires attention* section and `verification/<member>.feedback.md` say what broke), then run this command again. In CLI mode you can also use `specify workflow resume <run_id>`; in subagent mode rerun the chat command so it can launch any remaining waves. The workflow skips members whose task files are fully checked off and whose checks still pass (`skip_completed`) and refreshes both reports when it re-runs;
  - `missing` / `not-ready` members → `multirepo-bootstrap`, or remove `ready: false` and run again;
  - review rejected (`aborted`) → the dispatched code stays in the members; nothing was merged.
