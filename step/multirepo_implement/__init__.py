"""Multi-repo implement step — dispatch feature implementation to members.

Runs in the **central specs repository** (``context.project_root``). For each
participating member of the workspace it dispatches the member's implement
command headlessly, with the member repository as the agent's working
directory and the central feature directory exported through
``SPECIFY_FEATURE_DIRECTORY``. Members run in dependency waves computed from
``.specify/workspace.yml``.

Configuration (all fields optional)::

    - id: implement
      type: multirepo-implement
      feature: "specs/001-my-feature"   # default: active feature
      repos: [s3, lambda]               # default: members with tasks or verification
      command: speckit.multirepo.implement
      max_concurrency: 1                # per-wave parallelism (stream=False)
      dispatch_timeout: 3600            # seconds, every dispatch and check
      skip_completed: true              # skip members with all tasks checked
      persist_feature: false            # write feature.json in members
      stop_on_failure: true             # halt before the next wave on failure
      dry_run: false                    # report member readiness, dispatch nothing
      bootstrap: false                  # clone absent members from their url instead
      missing: error                    # error | skip for locally-absent members
      verify_retries: 0                 # re-dispatches after a failed verification
      model: ""                         # model for every dispatched agent (default: the integration's)
      dispatch: cli                     # external: caller dispatches; the step verifies
      phase: all                        # external previews: bundles or skip_completed precheck
      through_wave:                     # external only: last wave to verify (zero-based)

**Objective verification.** After a member's dispatch, the commands listed in
the ``## Verification`` section of its task file run in the member repository
(POSIX ``sh``, ``cwd`` = member repo, feature axis exported). The member is
``completed`` only when every command exits with its expected code; the
per-member ``verification`` result is ``verified``, ``failed``, or
``skipped`` (no section, or the dispatch itself failed). With
``verify_retries: N`` a failed verification re-dispatches the member's agent
up to N more times, with a feedback file (failing checks and their output)
appended to the command arguments. A task file with a Verification section
and no task checkboxes is a *verification-only* member (for example a
contract check): no agent is dispatched, only the commands run, and only the
member path has to exist.

With ``dispatch: external`` the caller runs the agents; the step verifies
each reached member at most once per run. ``phase: bundles`` only prepares
governance paths, without running checks or updating the status page or
verification report.

``dispatch_timeout`` bounds every agent dispatch — captured (parallel) and
streamed (sequential) alike — and every verification command.

The step keeps the Status column of the orchestration page
(``<feature>/tasks.md``) current: ``dispatched`` before an agent runs, then
``verified`` / ``completed`` / ``failed``. A task file whose YAML front matter
sets ``ready: false`` is held back (``status: not-ready``), together with
every participant that depends on it, so a feature can be dispatched in
subsets.

``dry_run: true`` turns the step into a read-only workspace report: every
declared member is classified (ready / not-cloned / not-initialized /
no-integration / unknown-integration / no-dispatch / command-missing /
constitution-missing),
participation and waves are computed, and nothing is dispatched. Each member
entry also carries its ``domain`` and ``communicates_with`` when declared, and
``topology`` holds a Mermaid flowchart of the whole workspace (domains,
dependency and communication edges). The ``multirepo-check`` workflow wraps
this mode as a workspace doctor. With a feature, members without task
checkboxes or verification do not participate. Command installation is
checked for participants with open or completed tasks; without a feature,
the workspace doctor checks the command for all participants.

``bootstrap: true`` turns the step into the workspace bootstrap: every
declared member whose ``path`` does not exist and that has a ``url`` is
cloned (``git clone <url> <path>``), members already present are skipped,
absent members without a ``url`` are reported, and paths of cloned members
inside the central repository are added to its ``.gitignore``. Combined with
``dry_run: true`` it only reports what it would clone. No feature directory
is needed and nothing is dispatched. The ``multirepo-bootstrap`` workflow
wraps this mode.

``missing: skip`` supports teams where each member of the team has cloned
only part of the workspace: participants that are not cloned locally (or not
initialized) are recorded as ``status: missing`` in the results and the
ready members are dispatched. Configuration errors (no integration,
unknown integration, no dispatch support, missing command or constitution
file) still fail the run in both modes.

Members may also declare a shared ``constitution`` file (stored in the
central repository, e.g. ``constitutions/lambda.md``) in
``.specify/workspace.yml``; it is validated to exist before any dispatch.

Before dispatching a member, the step assembles a **governance bundle** —
one Markdown file per member under ``<feature>/governance/<member>.md``
containing every constitution layer that exists (workspace, member/type,
member-local), each under a labeled heading. The bundle's absolute path is
appended to the dispatched command arguments, so the member's agent reads
one authoritative file instead of resolving layer paths itself.

The step is stateless/thread-safe (shared instance): all per-run state comes
from ``config``/``context``, and process-wide environment variables are set
once before any dispatch and restored in a ``finally`` block.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from specify_cli.integrations.base import IntegrationBase
from specify_cli.workflows.base import StepBase, StepContext, StepResult, StepStatus
from specify_cli.workflows.expressions import evaluate_expression

from .workspace import (
    Member,
    Workspace,
    WorkspaceError,
    load_workspace,
    read_feature_directory,
    topology_mermaid,
    workspace_waves,
)
from .bootstrap import BootstrapError, bootstrap_workspace, git_toplevel, origin_url
from .contract import (
    MemberEntry,
    MemberResult,
    PageStatus,
    Readiness,
    ReadinessStatus,
    VerificationOutcome,
    VerificationStatus,
)
from .report_html import write_report_html
from .settings import SETTINGS, SettingError, is_expression
from .tasks import all_tasks_done, has_task_checkboxes, is_marked_ready, open_task_ids
from .validation import UnsafeArgumentError, validate_command_name, validate_model_name
from .verification import (
    VERIFICATION_DIR,
    _STATUS_LOCK,
    kill_process_tree,
    parse_verification,
    run_verification,
    update_orchestration_status,
    write_feedback,
    write_report,
)

#: Workspace-layer constitution, relative to the central project root.
WORKSPACE_CONSTITUTION_RELPATH = Path(".specify") / "memory" / "constitution.md"

#: Member-local constitution, relative to the member project root.
LOCAL_CONSTITUTION_RELPATH = Path(".specify") / "memory" / "constitution.md"

#: First heading of the unmodified `specify init` constitution template. A
#: layer still carrying it defines no rules and is reported as absent, so
#: placeholder text like ``[PRINCIPLE_1_NAME]`` never reaches a dispatched
#: agent as if it were governance.
_TEMPLATE_MARKER = "# [PROJECT_NAME] Constitution"

#: Per-member governance bundles are assembled here, relative to the feature dir.
GOVERNANCE_DIR = "governance"


def _emit_event(events_path: Path, **fields: Any) -> None:
    message = fields["event"].replace("_", " ")
    detail: str | None
    if fields["event"] == "dispatch_finished":
        detail = "timed out" if fields["timed_out"] else f"exit {fields['exit_code']}"
    else:
        detail = fields.get("status")
    suffix = f" ({detail})" if detail is not None else ""
    with _STATUS_LOCK:
        with suppress(OSError), events_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": time.time(), **fields}) + "\n")
        print(
            f"[{fields['member']}] wave {fields['wave']} {message} (attempt {fields['attempt']}){suffix}",
            file=sys.stderr,
            flush=True,
        )

#: Bundle headings, keyed by the layer names used in ``read_governance_layers``.
_LAYER_LABELS = {
    "workspace": "Workspace constitution",
    "member": "Member/type constitution",
    "local": "Local constitution (lives in the member repository)",
}

_ABSENT_LAYER = "_Not present — nothing defined at this layer._"

_KNOWN_CONFIG_KEYS = {"id", "type", *SETTINGS}

#: Statuses that mean "this teammate's machine lacks the member locally".
_LOCALLY_MISSING_STATUSES: tuple[ReadinessStatus, ...] = ("not-cloned", "not-initialized")

#: Statuses that mean the workspace configuration itself is wrong.
_CONFIG_ERROR_STATUSES: tuple[ReadinessStatus, ...] = (
    "no-integration",
    "unknown-integration",
    "no-dispatch",
    "command-missing",
    "constitution-missing",
)


def _command_search_roots(project_root: Path) -> Iterator[Path]:
    yield project_root
    git_root = git_toplevel(project_root)
    if git_root is None or git_root == project_root or not project_root.is_relative_to(git_root):
        return
    for parent in project_root.parents:
        yield parent
        if parent == git_root:
            return


def _command_installed(integration: IntegrationBase, project_root: Path, command: str) -> bool:
    registrar = integration.registrar_config or {}
    directory = registrar.get("dir")
    suffix = registrar.get("extension")
    if not directory or not suffix:
        return False

    stem = command.removeprefix("speckit.")
    if suffix != "/SKILL.md" and integration.is_skills_mode(project_root=project_root):
        directory = (integration.config or {}).get("folder") or ".agents"
        directory = Path(directory) / "skills"
        suffix = "/SKILL.md"

    if suffix == "/SKILL.md":
        name = "speckit-" + stem.replace(".", "-")
    else:
        name = "speckit." + stem
        formatter = registrar.get("format_name")
        if formatter is not None:
            name = formatter(name)

    if registrar.get("home_scoped"):
        if not (project_root / registrar["detect_dir"]).is_dir():
            return False
        parts = stem.split(".")
        if len(parts) > 1:
            manifest = project_root / ".specify" / "extensions" / parts[0] / "extension.yml"
            if not manifest.is_file():
                return False
    directory = Path(directory).expanduser()
    roots = (project_root,) if directory.is_absolute() else _command_search_roots(project_root)
    for root in roots:
        destination = root / directory
        if not destination.exists() and (legacy := registrar.get("legacy_dir")):
            destination = root / legacy
        if (destination / f"{name}{suffix}").is_file():
            return True
    return False


class MultiRepoImplementStep(StepBase):
    """Dispatch a centrally-specified feature to workspace members."""

    type_key = "multirepo-implement"

    # -- validation ---------------------------------------------------------

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = super().validate(config)
        step_id = repr(config.get("id", "?"))

        unknown = set(config) - _KNOWN_CONFIG_KEYS
        if unknown:
            errors.append(
                f"Multi-repo-implement step {step_id}: unknown fields: "
                f"{sorted(unknown)}. Allowed: {sorted(_KNOWN_CONFIG_KEYS - {'id', 'type'})}."
            )

        for field, parse in SETTINGS.items():
            value = config.get(field)
            if is_expression(value):
                continue
            try:
                parse(value)
            except SettingError as exc:
                errors.append(f"Multi-repo-implement step {step_id}: '{field}' {exc}.")

        for field, validator in (("command", validate_command_name), ("model", validate_model_name)):
            value = config.get(field)
            if isinstance(value, str) and value.strip() and not is_expression(value):
                try:
                    validator(value.strip())
                except UnsafeArgumentError as exc:
                    errors.append(f"Multi-repo-implement step {step_id}: {exc}.")

        return errors

    # -- execution ----------------------------------------------------------

    def execute(self, config: dict[str, Any], context: StepContext) -> StepResult:
        try:
            settings = self._resolve_settings(config, context)
        except SettingError as exc:
            return StepResult(
                status=StepStatus.FAILED,
                output={},
                error=f"Multi-repo-implement step {config.get('id', '?')!r}: {exc}.",
            )

        output: dict[str, Any] = {"command": settings["command"]}
        external = settings["dispatch"] == "external"
        bundles_only = settings["phase"] == "bundles"
        precheck = settings["phase"] == "precheck"
        preview = bundles_only or precheck
        through_wave = settings["through_wave"]
        if not external and (preview or through_wave is not None):
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error="'phase' values other than 'all' and 'through_wave' require 'dispatch=external'.",
            )
        if preview:
            # A preview must not replace the last verification report.
            output["dry_run"] = True

        # Expressions resolve at run time: re-check what reaches dispatch.
        try:
            validate_command_name(settings["command"])
            if settings["model"] is not None:
                validate_model_name(settings["model"])
        except UnsafeArgumentError as exc:
            return StepResult(status=StepStatus.FAILED, output=output, error=str(exc))

        # 1. Workspace manifest.
        try:
            workspace = load_workspace(Path(context.project_root or os.getcwd()))
        except WorkspaceError as exc:
            return StepResult(status=StepStatus.FAILED, output=output, error=str(exc))
        output["workspace"] = workspace.id

        if settings["bootstrap"]:
            return self._bootstrap(workspace, settings["dry_run"], output)

        # 2. Central feature directory. Optional for dry runs: a workspace
        # check without an active feature reports the whole workspace.
        feature_raw = settings["feature"] or read_feature_directory_safe(workspace.root)
        feature_dir: Path | None = None
        if feature_raw:
            feature_dir = Path(feature_raw)
            if not feature_dir.is_absolute():
                feature_dir = workspace.root / feature_dir
            feature_dir = feature_dir.resolve()
            if not feature_dir.is_dir():
                return StepResult(
                    status=StepStatus.FAILED,
                    output=output,
                    error=f"Feature directory not found: {feature_dir}",
                )
            output["feature"] = str(feature_dir)
        elif not settings["dry_run"]:
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=(
                    "No feature directory. Set the step's 'feature' setting "
                    "or record an active feature in the central repository."
                ),
            )

        # 3. Select members (all declared members on a feature-less
        # dry run — the workspace-level readiness report).
        candidates = self._candidate_members(workspace, settings, feature_dir)

        # Task files drive verification-only members and ``ready: false``
        # holds; both need the feature directory.
        task_texts = {
            member.id: self._read_tasks(feature_dir / member.tasks_file)
            for member in candidates
            if feature_dir is not None
        }
        held = self._held_members(workspace, candidates, task_texts)
        members_with_tasks = {
            member_id for member_id, text in task_texts.items() if has_task_checkboxes(text)
        }
        verify_only = {
            member_id
            for member_id, text in task_texts.items()
            if member_id not in members_with_tasks and parse_verification(text) is not None
        }
        participants = [
            member for member in candidates
            if feature_dir is None or member.id in members_with_tasks or member.id in verify_only
        ]
        if not participants and not held and not settings["dry_run"]:
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=(
                    "No workspace members participate in this feature. Add tasks or a "
                    "Verification section to a selected member's task file "
                    "(run /speckit.multirepo.tasks in the central repository)."
                ),
            )
        # 4. Member readiness classification (filesystem + integration).
        if settings["dry_run"]:
            classify_scope = list(workspace.members)
        else:
            classify_scope = [m for m in participants if m.id not in held]

        participant_ids = {member.id for member in participants}
        report = self._classify_members(
            classify_scope,
            workspace.root,
            settings["command"],
            command_check_ids=participant_ids if feature_dir is None else members_with_tasks,
            verify_only=verify_only,
            external=external,
        )
        output["members"] = []
        for member in classify_scope:
            classified = report[member.id]
            entry: MemberEntry = {
                "repo": member.id,
                "path": str(member.path),
                "tasks_file": member.tasks_file,
                "status": classified["status"],
            }
            if classified["reason"]:
                entry["reason"] = classified["reason"]
            if classified["integration"]:
                entry["integration"] = classified["integration"]
            if member.url:
                entry["url"] = member.url
            elif settings["dry_run"]:
                suggested = origin_url(member.path)
                if suggested:
                    entry["suggested_url"] = suggested
            if member.constitution:
                entry["constitution"] = str(member.constitution)
            if member.domain:
                entry["domain"] = member.domain
            if member.communicates_with:
                entry["communicates_with"] = list(member.communicates_with)
            if member.id in verify_only:
                entry["verify_only"] = True
            if member.id in held:
                entry["ready"] = False
                entry["held_reason"] = held[member.id]
            if settings["dry_run"]:
                entry["participant"] = member.id in participant_ids
            output["members"].append(entry)

        config_errors = {
            member.id: report[member.id]["reason"]
            for member in classify_scope
            if report[member.id]["status"] in _CONFIG_ERROR_STATUSES
        }
        locally_missing = [
            member
            for member in classify_scope
            if report[member.id]["status"] in _LOCALLY_MISSING_STATUSES
        ]

        # 5. Dry run: report readiness and waves, dispatch nothing.
        if settings["dry_run"] or feature_dir is None:
            ready_ids = [
                member.id
                for member in participants
                if report[member.id]["status"] == "ready" and member.id not in held
            ]
            output["dry_run"] = True
            output["waves"] = workspace_waves(workspace, ready_ids)
            output["topology"] = topology_mermaid(workspace)
            output["results"] = []
            output["failed"] = []
            output["missing"] = [member.id for member in locally_missing]
            output["not_ready"] = sorted(held)
            output["verification"] = {}
            output["verification_summary"] = "dry run: nothing dispatched or verified"
            output["verification_report"] = ""
            output["verification_report_html"] = ""
            return StepResult(status=StepStatus.COMPLETED, output=output)

        # Configuration errors abort in every mode: they are manifest/setup
        # mistakes, not a teammate's missing clone.
        if config_errors:
            details = "; ".join(f"{mid}: {err}" for mid, err in sorted(config_errors.items()))
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=f"Member validation failed. {details}",
            )

        # Locally-absent participants: the default aborts before any
        # dispatch; "skip" records them and dispatches the ready members.
        if locally_missing and settings["missing"] != "skip":
            details = "; ".join(
                f"{member.id}: {report[member.id]['reason']}" for member in locally_missing
            )
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=f"Member validation failed. {details}",
            )

        # 6. Dependency waves over the ready members.
        ready = [
            member
            for member in participants
            if member.id not in held and report[member.id]["status"] == "ready"
        ]
        integration_keys = {
            member.id: report[member.id]["integration"] for member in ready
        }
        waves = workspace_waves(workspace, [member.id for member in ready])
        output["waves"] = waves
        output["missing"] = [member.id for member in locally_missing]
        output["not_ready"] = sorted(held)
        if precheck and through_wave is not None and through_wave >= len(waves):
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=(
                    f"No wave at index {through_wave} for precheck: "
                    f"{len(waves)} ready wave(s) (zero-based)."
                ),
            )

        # 7. Dispatch, wave by wave, with the feature axis exported.
        results: list[MemberResult] = []
        failed: list[str] = []
        stopped_after_wave: int | None = None
        env_token = self._apply_feature_env(feature_dir, settings["persist_feature"])
        try:
            for wave_index, wave in enumerate(waves):
                if through_wave is not None and wave_index > through_wave:
                    break
                if precheck and through_wave is not None and wave_index != through_wave:
                    continue
                wave_members = [m for m in ready if m.id in wave]
                for member, result in self._dispatch_wave(
                    wave_members,
                    wave_index,
                    settings,
                    feature_dir,
                    integration_keys,
                    workspace.root,
                    verify_only,
                ):
                    results.append(result)
                    if result["status"] == "failed":
                        failed.append(member.id)
                if failed and settings["stop_on_failure"]:
                    stopped_after_wave = wave_index
                    break
        finally:
            self._restore_feature_env(env_token)

        for member in locally_missing:
            results.append(
                {
                    "repo": member.id,
                    "wave": None,
                    "tasks_file": member.tasks_file,
                    "integration": None,
                    "constitution": str(member.constitution) if member.constitution else None,
                    "governance": None,
                    "status": "missing",
                    "reason": report[member.id]["reason"] or "",
                    "exit_code": None,
                }
            )
        for member in candidates:
            if member.id in held:
                results.append(
                    {
                        "repo": member.id,
                        "wave": None,
                        "tasks_file": member.tasks_file,
                        "integration": None,
                        "constitution": str(member.constitution) if member.constitution else None,
                        "governance": None,
                        "status": "not-ready",
                        "reason": held[member.id],
                        "exit_code": None,
                    }
                )

        output["results"] = results
        output["failed"] = failed
        output["stopped_after_wave"] = stopped_after_wave
        verification = {r["repo"]: v["status"] for r in results if (v := r.get("verification"))}
        output["verification"] = verification
        output["verification_summary"] = (
            "bundle preview: nothing dispatched or verified" if bundles_only
            else self._verification_summary(verification)
        )
        output["verification_report"] = ""
        output["verification_report_html"] = ""
        if not preview:
            try:
                output["verification_report"] = str(
                    write_report(feature_dir / VERIFICATION_DIR / "report.md", feature_dir, results)
                )
            except OSError:
                pass
            try:
                output["verification_report_html"] = str(
                    write_report_html(
                        feature_dir / VERIFICATION_DIR / "report.html",
                        feature_dir,
                        results,
                        waves,
                        stopped_after_wave,
                        context.run_id,
                    )
                )
            except OSError:
                pass

        if failed:
            summary = ", ".join(
                f"{r['repo']} ({self._failure_label(r)})"
                for r in results
                if r["status"] == "failed"
            )
            operation = (
                "bundle preparation(s)" if bundles_only
                else "verification(s)" if external
                else "dispatch(es)"
            )
            return StepResult(
                status=StepStatus.FAILED,
                output=output,
                error=f"{len(failed)} member {operation} failed: {summary}.",
            )
        return StepResult(status=StepStatus.COMPLETED, output=output)

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _bootstrap(workspace: Workspace, dry_run: bool, output: dict[str, Any]) -> StepResult:
        output["bootstrap"] = True
        output["dry_run"] = dry_run
        try:
            output.update(bootstrap_workspace(workspace, dry_run=dry_run))
        except BootstrapError as exc:
            output.update(exc.result)
            return StepResult(status=StepStatus.FAILED, output=output, error=str(exc))
        return StepResult(status=StepStatus.COMPLETED, output=output)

    @staticmethod
    def _resolve_settings(config: dict[str, Any], context: StepContext) -> dict[str, Any]:
        """Evaluate expressions and parse every setting; raise on any bad value."""
        settings: dict[str, Any] = {}
        errors: list[str] = []
        for field, parse in SETTINGS.items():
            raw = config.get(field)
            value = evaluate_expression(raw, context) if is_expression(raw) else raw
            try:
                settings[field] = parse(value)
            except SettingError as exc:
                source = f" (from {raw!r})" if is_expression(raw) else ""
                errors.append(f"'{field}' {exc}{source}")
        if errors:
            raise SettingError("; ".join(errors))
        return settings

    @staticmethod
    def _read_tasks(tasks_path: Path) -> str:
        try:
            return tasks_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""

    @staticmethod
    def _held_members(
        workspace: Workspace,
        candidates: list[Member],
        task_texts: dict[str, str],
    ) -> dict[str, str]:
        """Members held back by ``ready: false``, with the reason.

        A member whose task file front matter sets ``ready: false`` is held,
        and so is every candidate depending on it, directly or through
        another held candidate — a consumer or contract check never runs
        ahead of a producer that was deliberately left out.
        """
        candidate_ids = {member.id for member in candidates}
        held = {
            member.id: "task file front matter sets 'ready: false'"
            for member in candidates
            if not is_marked_ready(task_texts.get(member.id, ""))
        }
        graph = {member.id: member.depends_on for member in workspace.members}
        changed = True
        while changed:
            changed = False
            for member in candidates:
                if member.id in held:
                    continue
                blockers = sorted(
                    dep for dep in graph[member.id] if dep in held and dep in candidate_ids
                )
                if blockers:
                    held[member.id] = f"depends on not-ready member(s): {', '.join(blockers)}"
                    changed = True
        return held

    @staticmethod
    def _verification_summary(verification: dict[str, VerificationStatus]) -> str:
        if not verification:
            return "no member was verified"
        groups: dict[str, list[str]] = {}
        for member_id, status in verification.items():
            groups.setdefault(status, []).append(member_id)
        return "; ".join(
            f"{status}: {', '.join(groups[status])}"
            for status in ("verified", "incomplete", "failed", "skipped")
            if status in groups
        )

    @staticmethod
    def _failure_label(result: MemberResult) -> str:
        if result.get("timed_out"):
            return "timed out"
        verification = result.get("verification")
        if verification is not None and verification["status"] == "failed":
            failing = [c["name"] for c in verification["commands"] if c["status"] != "passed"]
            return f"verification failed: {', '.join(failing)}"
        if verification is not None and verification["status"] == "incomplete":
            return f"{len(verification.get('open_tasks', []))} task(s) still open"
        return f"exit {result['exit_code']}"

    @staticmethod
    def _candidate_members(
        workspace: Workspace,
        settings: dict[str, Any],
        feature_dir: Path | None,
    ) -> list[Member]:
        if settings["repos"] is not None:
            return [m for m in workspace.members if m.id in set(settings["repos"])]
        if feature_dir is None:
            # No active feature (feature-less dry run): report the whole
            # declared workspace.
            return list(workspace.members)
        # Auto-detection starts with members that have a local feature task file.
        return [m for m in workspace.members if (feature_dir / m.tasks_file).is_file()]

    @staticmethod
    def _classify_members(
        members: list[Member],
        workspace_root: Path,
        command: str,
        *,
        command_check_ids: set[str],
        verify_only: set[str] | frozenset[str] = frozenset(),
        external: bool = False,
    ) -> dict[str, Readiness]:
        """Classify each member's dispatch readiness.

        Returns ``{member_id: {"status", "integration", "reason"}}`` with
        statuses ``ready``, ``not-cloned``, ``not-initialized``,
        ``no-integration``, ``unknown-integration``, ``no-dispatch``,
        ``command-missing``, and ``constitution-missing``. ``ready`` entries
        carry the resolved integration key; every other entry carries an
        actionable reason.
        Verification-only members dispatch no agent, so only their path has
        to exist (it may be a plain repository, e.g. a contracts repo).
        External dispatch needs a Spec Kit project and governance, but no
        headless integration.
        """
        from specify_cli.integration_state import (
            default_integration_key,
            try_read_integration_json,
        )
        from specify_cli.integrations import get_integration

        report: dict[str, Readiness] = {}
        for member in members:
            entry: Readiness = {"status": "ready", "integration": None, "reason": None}

            if not member.path.is_dir():
                entry["status"] = "not-cloned"
                entry["reason"] = f"member path not found: {member.path}" + (
                    f"; clone it from {member.url} with 'specify workflow run multirepo-bootstrap'"
                    if member.url
                    else ""
                )
                report[member.id] = entry
                continue
            if member.id in verify_only:
                report[member.id] = entry
                continue
            if not (member.path / ".specify").is_dir():
                entry["status"] = "not-initialized"
                entry["reason"] = (
                    f"{member.path} is not a Spec Kit project (no .specify/); "
                    "run 'specify init' in the member repository first"
                )
                report[member.id] = entry
                continue
            if member.constitution is not None and not member.constitution.is_file():
                entry["status"] = "constitution-missing"
                entry["reason"] = (
                    f"workspace constitution file not found: {member.constitution} "
                    "(the member's 'constitution' in workspace.yml must point to "
                    "an existing file in the central repository)"
                )
                report[member.id] = entry
                continue
            try:
                read_governance_layers(member, workspace_root)
            except WorkspaceError as exc:
                entry["status"] = "constitution-missing"
                entry["reason"] = str(exc)
                report[member.id] = entry
                continue

            if external:
                report[member.id] = entry
                continue

            key = member.integration
            if not key:
                state, _error = try_read_integration_json(member.path)
                key = default_integration_key(state) if state else None
            if not key:
                entry["status"] = "no-integration"
                entry["reason"] = (
                    "no integration configured; run 'specify init' in the "
                    "member repository or set 'integration' in workspace.yml"
                )
                report[member.id] = entry
                continue

            impl = get_integration(key)
            if impl is None:
                entry["status"] = "unknown-integration"
                entry["reason"] = f"unknown integration {key!r}"
                report[member.id] = entry
                continue
            if impl.build_exec_args("__speckit_multirepo_probe__") is None:
                entry["status"] = "no-dispatch"
                entry["reason"] = (
                    f"integration {key!r} does not support non-interactive "
                    "CLI dispatch"
                )
                report[member.id] = entry
                continue

            entry["integration"] = key
            if member.id in command_check_ids and not _command_installed(impl, member.path, command):
                entry["status"] = "command-missing"
                reason = f"command {command!r} is not installed for integration {key!r} in {member.path}"
                if command.removeprefix("speckit.").startswith("multirepo."):
                    reason += (
                        "; install or re-register the multirepo extension in the member repository "
                        "with 'specify extension add multirepo --from <extension-zip-url>' "
                        "(use --force if already installed)"
                    )
                else:
                    reason += (
                        "; install the configured command in the member repository "
                        "(for extension commands, use 'specify extension add')"
                    )
                entry["reason"] = reason
            report[member.id] = entry
        return report

    def _dispatch_wave(
        self,
        wave_members: list[Member],
        wave_index: int,
        settings: dict[str, Any],
        feature_dir: Path,
        integration_keys: dict[str, str | None],
        workspace_root: Path,
        verify_only: set[str],
    ) -> list[tuple[Member, MemberResult]]:
        concurrency = settings["max_concurrency"]
        if concurrency > 1 and len(wave_members) > 1:
            with ThreadPoolExecutor(max_workers=min(concurrency, len(wave_members))) as pool:
                futures = [
                    (
                        member,
                        pool.submit(
                            self._dispatch_member,
                            member,
                            wave_index,
                            settings,
                            feature_dir,
                            integration_keys,
                            workspace_root,
                            verify_only,
                        ),
                    )
                    for member in wave_members
                ]
                return [(member, future.result()) for member, future in futures]
        return [
            (
                member,
                self._dispatch_member(
                    member,
                    wave_index,
                    settings,
                    feature_dir,
                    integration_keys,
                    workspace_root,
                    verify_only,
                ),
            )
            for member in wave_members
        ]

    def _dispatch_member(
        self,
        member: Member,
        wave_index: int,
        settings: dict[str, Any],
        feature_dir: Path,
        integration_keys: dict[str, str | None],
        workspace_root: Path,
        verify_only: set[str],
    ) -> MemberResult:
        from specify_cli.integrations import get_integration

        key = integration_keys.get(member.id) or ""
        result: MemberResult = {
            "repo": member.id,
            "wave": wave_index,
            "tasks_file": member.tasks_file,
            "integration": key or None,
            "constitution": str(member.constitution) if member.constitution else None,
            "governance": None,
            "status": "failed",
            "exit_code": None,
            "attempts": 0,
            "verification": None,
        }
        tasks_path = feature_dir / member.tasks_file
        orchestration_page = feature_dir / "tasks.md"
        commands = parse_verification(self._read_tasks(tasks_path)) or []
        verification_dir = feature_dir / VERIFICATION_DIR
        log_path = verification_dir / f"{member.id}.log"
        feedback_path = verification_dir / f"{member.id}.feedback.md"
        dispatch_log_path = verification_dir / f"{member.id}.dispatch.log"
        events_path = verification_dir / "events.jsonl"
        runs = 0
        external = settings["dispatch"] == "external"
        bundles_only = settings["phase"] == "bundles"
        precheck = settings["phase"] == "precheck"
        if external:
            result["dispatch"] = "external"

        def set_status(status: PageStatus) -> None:
            if not precheck:
                update_orchestration_status(orchestration_page, member.id, status)

        def prepare_bundle() -> Path | None:
            try:
                bundle = write_governance_bundle(member, workspace_root, feature_dir)
            except (OSError, WorkspaceError) as exc:
                result["error"] = f"governance bundle failed: {exc}"
                return None
            result["governance"] = str(bundle)
            return bundle

        def emit(event: str, attempt: int, **fields: Any) -> None:
            if not precheck:
                _emit_event(
                    events_path, member=member.id, wave=wave_index, event=event, attempt=attempt, **fields
                )

        def finish(status: PageStatus) -> MemberResult:
            set_status(status)
            if result["status"] != "skipped":
                emit(
                    "member_finished",
                    result.get("attempts") or runs,
                    status="incomplete" if status == "incomplete" else result["status"],
                )
            return result

        def verify(label: str, *, require_completed_tasks: bool = False) -> VerificationOutcome:
            nonlocal runs
            runs += 1
            emit("verification_started", runs, label=label)
            outcome = run_verification(
                commands,
                cwd=member.path,
                timeout=settings["dispatch_timeout"],
                log_path=None if precheck else log_path,
                attempt=runs,
                label=label,
            )
            if require_completed_tasks and outcome["status"] == "verified":
                # Passing checks are not enough while the agent left tasks open.
                open_tasks = self._open_tasks(tasks_path)
                if open_tasks:
                    outcome["status"] = "incomplete"
                    outcome["open_tasks"] = open_tasks
            if not precheck:
                outcome["log"] = str(log_path)
            outcome["runs"] = runs
            result["verification"] = outcome
            emit("verification_finished", runs, label=label, status=outcome["status"])
            return outcome

        def not_verified(reason: str) -> VerificationOutcome:
            return {"status": "skipped", "reason": reason, "commands": []}

        if bundles_only:
            if member.id in verify_only:
                result["mode"] = "verify-only"
                result["status"] = "skipped"
            elif prepare_bundle() is not None:
                result["status"] = "completed"
            return result

        if not precheck and (commands or (external and member.id not in verify_only)):
            try:
                if commands:
                    verification_dir.mkdir(parents=True, exist_ok=True)
                    log_path.write_text(f"# Verification log — {member.id}\n", encoding="utf-8")
                feedback_path.unlink(missing_ok=True)
            except OSError as exc:
                result["error"] = f"cannot prepare verification log: {exc}"
                return finish("failed")

        if not precheck:
            with suppress(OSError):
                verification_dir.mkdir(parents=True, exist_ok=True)
                events_path.touch(exist_ok=True)

        # Verification-only member (e.g. a contract check): no agent, just
        # the objective checks.
        if member.id in verify_only:
            result["mode"] = "verify-only"
            if precheck:
                result["status"] = "skipped"
                return result
            if not commands:
                # An empty section proves nothing: never report it verified.
                result["status"] = "skipped"
                result["exit_code"] = 0
                result["verification"] = not_verified("'## Verification' lists no command")
                return finish("skipped")
            outcome = verify("verification-only member")
            result["status"] = "completed" if outcome["status"] == "verified" else "failed"
            if external and result["status"] == "failed":
                write_feedback(feedback_path, member.id, member.tasks_file, outcome, log_path)
            return finish(outcome["status"])

        if external and not precheck and prepare_bundle() is None:
            return finish("failed")

        feedback: Path | None = None
        checked_off = settings["skip_completed"] and self._tasks_completed(tasks_path)
        if checked_off and (precheck or not external or not commands):
            if not commands:
                result["status"] = "skipped"
                result["exit_code"] = 0
                result["verification"] = not_verified("no '## Verification' section")
                return finish("completed")
            # Checked-off tasks are the agent's claim; the checks decide.
            outcome = verify("pre-check of a checked-off task file")
            if outcome["status"] == "verified":
                result["status"] = "skipped"
                result["exit_code"] = 0
                return finish("verified")
            if not precheck:
                feedback = write_feedback(
                    feedback_path, member.id, member.tasks_file, outcome, log_path
                )
        if precheck:
            result["status"] = "completed"
            return result

        impl = None
        bundle = None
        if not external:
            impl = get_integration(key)
            if impl is None:
                result["error"] = "integration vanished between validation and dispatch"
                return finish("failed")
            bundle = prepare_bundle()
            if bundle is None:
                return finish("failed")
            try:
                verification_dir.mkdir(parents=True, exist_ok=True)
                dispatch_log_path.write_text(f"# Dispatch log — {member.id}\n", encoding="utf-8")
            except OSError as exc:
                result["error"] = f"cannot prepare dispatch log: {exc}"
                return finish("failed")
            result["dispatch_log"] = str(dispatch_log_path)

        max_attempts = 1 + (settings["verify_retries"] if commands and not external else 0)
        for attempt in range(1, max_attempts + 1):
            result["attempts"] = attempt
            if not (external and checked_off):
                set_status("dispatched")
            if external:
                result["exit_code"] = 0
            else:
                assert impl is not None and bundle is not None
                args = f"{member.tasks_file} {bundle}"
                if feedback is not None:
                    args = f"{args} {feedback}"
                emit("dispatch_started", attempt)
                dispatched = self._run_dispatch(impl, settings, member, args, result, dispatch_log_path)
                emit(
                    "dispatch_finished",
                    attempt,
                    exit_code=result["exit_code"],
                    timed_out=result.get("timed_out", False),
                )
                if not dispatched:
                    result["status"] = "failed"
                    if commands:
                        result["verification"] = not_verified("dispatch failed")
                    return finish("failed")
            if not commands:
                open_tasks = self._open_tasks(tasks_path) if external else []
                if not open_tasks:
                    result["status"] = "completed"
                    result["verification"] = not_verified("no '## Verification' section")
                    return finish("completed")
                outcome = {
                    "status": "incomplete",
                    "commands": [],
                    "open_tasks": open_tasks,
                    "label": "after external dispatch",
                }
                result["verification"] = outcome
            else:
                outcome = verify(
                    "after external dispatch" if external else f"after dispatch {attempt}",
                    require_completed_tasks=True,
                )
            if outcome["status"] == "verified":
                if external and checked_off:
                    result["status"] = "skipped"
                    result["attempts"] = 0
                else:
                    result["status"] = "completed"
                return finish("verified")
            feedback = write_feedback(
                feedback_path, member.id, member.tasks_file, outcome, log_path if commands else None
            )

        result["status"] = "failed"
        attempt_label = "one external verification" if external else f"{result['attempts']} dispatch(es)"
        open_tasks = outcome.get("open_tasks", [])
        if outcome["status"] == "incomplete":
            prefix = "checks passed but " if commands else ""
            result["error"] = (
                f"{prefix}{len(open_tasks)} task(s) are still open after "
                f"{attempt_label}: {', '.join(open_tasks[:5])}"
                f"{' …' if len(open_tasks) > 5 else ''} (tasks file: {member.tasks_file})"
            )
            return finish("incomplete")
        failing = [c["name"] for c in outcome["commands"] if c["status"] != "passed"]
        result["error"] = (
            f"verification failed after {attempt_label}: "
            f"{', '.join(failing)} (log: {log_path})"
        )
        return finish("failed")

    @staticmethod
    def _run_dispatch(
        impl: Any,
        settings: dict[str, Any],
        member: Member,
        args: str,
        result: MemberResult,
        dispatch_log_path: Path,
    ) -> bool:
        """Dispatch the member's agent once; record exit code/error in *result*."""
        # Sequential waves stream agent output live; parallel waves capture
        # (interleaved streams would be unreadable). Both are bounded by
        # dispatch_timeout: captured dispatches natively, streamed ones by
        # the watchdog (the core does not time-bound streamed dispatches).
        stream = settings["max_concurrency"] <= 1
        timeout = settings["dispatch_timeout"]
        started = datetime.now(UTC).isoformat()
        result["exit_code"] = None
        result.pop("error", None)
        result.pop("timed_out", None)
        dispatch: dict[str, Any] = {}
        try:
            command = validate_command_name(settings["command"])
            model = validate_model_name(settings["model"]) if settings["model"] is not None else None
            with streaming_watchdog(timeout if stream else None):
                dispatch = impl.dispatch_command(
                    command,
                    args=args,
                    project_root=member.path,
                    model=model,
                    timeout=timeout,
                    stream=stream,
                )
        except subprocess.TimeoutExpired as exc:
            dispatch.update(timed_out=True, stdout=exc.stdout, stderr=exc.stderr)
        except Exception as exc:  # noqa: BLE001 -- aggregate per member
            result["error"] = f"{type(exc).__name__}: {exc}"

        exit_code = dispatch.get("exit_code")
        result["exit_code"] = exit_code
        if dispatch.get("timed_out"):
            result["timed_out"] = True
            result["error"] = f"dispatch timed out after {timeout}s (dispatch_timeout)"
        elif exit_code != 0 and (stderr := (dispatch.get("stderr") or "").strip()):
            result["error"] = stderr.splitlines()[-1]

        try:
            with dispatch_log_path.open("a", encoding="utf-8") as log:
                log.write(
                    f"\n### attempt {result.get('attempts', 0)}\n"
                    f"{started} · wave {result['wave']}\n"
                    f"Command: {settings['command']} {args}\n"
                )
                if result.get("timed_out") or (not dispatch and result.get("error")):
                    log.write(f"[{result['error']}]\n")
                for stream_name in ("stdout", "stderr"):
                    output = dispatch.get(stream_name) or ""
                    if isinstance(output, bytes):
                        output = output.decode("utf-8", errors="replace")
                    log.write(f"=== {stream_name}\n")
                    log.write(output if not output or output.endswith("\n") else output + "\n")
        except OSError as exc:
            result.setdefault("error", f"cannot write dispatch log: {exc}")
            return False
        return exit_code == 0 and not result.get("timed_out", False)

    @staticmethod
    def _open_tasks(tasks_path: Path) -> list[str]:
        """Open ``- [ ]`` task lines of the member task file (empty when unreadable)."""
        try:
            text = tasks_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return []
        return open_task_ids(text)

    @staticmethod
    def _tasks_completed(tasks_path: Path) -> bool:
        """True when the member task file exists and every checkbox is checked."""
        try:
            text = tasks_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return False
        return all_tasks_done(text)

    @staticmethod
    def _apply_feature_env(feature_dir: Path, persist_feature: bool) -> dict[str, str | None]:
        """Export the feature axis for dispatched agents; return restore token."""
        token = {
            "SPECIFY_FEATURE_DIRECTORY": os.environ.get("SPECIFY_FEATURE_DIRECTORY"),
            "SPECIFY_FEATURE_NO_PERSIST": os.environ.get("SPECIFY_FEATURE_NO_PERSIST"),
        }
        os.environ["SPECIFY_FEATURE_DIRECTORY"] = str(feature_dir)
        if persist_feature:
            os.environ.pop("SPECIFY_FEATURE_NO_PERSIST", None)
        else:
            os.environ["SPECIFY_FEATURE_NO_PERSIST"] = "1"
        return token

    @staticmethod
    def _restore_feature_env(token: dict[str, str | None]) -> None:
        for key, previous in token.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


@contextmanager
def streaming_watchdog(timeout: float | None) -> Iterator[None]:
    """Bound streamed agent dispatches by *timeout* seconds.

    The core runs streamed dispatches with ``subprocess.run(...)`` and no
    timeout (the user can Ctrl+C), which leaves an unattended sequential
    run unbounded. While active, the timeout-less ``subprocess.run`` calls
    made **by the current thread** are replaced by :func:`run_with_watchdog`:
    the agent stays in the orchestrator's process group (terminal, Ctrl+C,
    Ctrl+Z and hang-up behave as without the watchdog), and when *timeout*
    elapses its process tree — descendants first, then the agent — is killed
    and ``subprocess.TimeoutExpired`` is raised to the step. Calls from other
    threads, and calls that already carry a timeout, are left untouched.
    """
    if timeout is None:
        yield
        return
    original = subprocess.run
    owner = threading.get_ident()

    def guarded_run(*popenargs: Any, **kwargs: Any) -> Any:
        if threading.get_ident() == owner and kwargs.get("timeout") is None:
            return run_with_watchdog(*popenargs, timeout=timeout, **kwargs)
        return original(*popenargs, **kwargs)

    subprocess.run = guarded_run
    try:
        yield
    finally:
        subprocess.run = original


def run_with_watchdog(
    *popenargs: Any, timeout: float, **kwargs: Any
) -> subprocess.CompletedProcess:
    """``subprocess.run`` equivalent that kills the whole process tree.

    ``subprocess.run`` kills only its direct child on timeout, so a build or
    test process the agent spawned would keep writing to the member
    repository after the member is marked failed. Here, on timeout (or an
    interrupt such as Ctrl+C), the child's descendants are killed first,
    then the child (see :func:`kill_process_tree`).
    """
    kwargs.pop("timeout", None)
    stdin_data = kwargs.pop("input", None)
    check = kwargs.pop("check", False)
    if kwargs.pop("capture_output", False):
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    if stdin_data is not None:
        kwargs["stdin"] = subprocess.PIPE
    with subprocess.Popen(*popenargs, **kwargs) as proc:
        try:
            stdout, stderr = proc.communicate(stdin_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc)
            proc.wait()
            raise subprocess.TimeoutExpired(proc.args, timeout) from None
        except BaseException:
            kill_process_tree(proc)
            proc.wait()
            raise
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, proc.args, stdout, stderr)
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def read_feature_directory_safe(project_root: Path) -> str:
    """read_feature_directory that returns '' instead of raising."""
    try:
        return read_feature_directory(project_root)
    except WorkspaceError:
        return ""


def read_governance_layers(member: Member, workspace_root: Path) -> dict[str, str | None]:
    """Read every constitution layer that exists for *member*.

    Returns ``{"workspace": ..., "member": ..., "local": ...}`` with ``None``
    for layers that are not present (or still the unmodified ``specify init``
    template). Raises :class:`WorkspaceError` when a layer exists but cannot
    be read: the orchestrator refuses to dispatch an agent whose governance
    it cannot deliver.
    """
    sources = {
        "workspace": workspace_root / WORKSPACE_CONSTITUTION_RELPATH,
        "member": member.constitution,
        "local": member.path / LOCAL_CONSTITUTION_RELPATH,
    }
    layers: dict[str, str | None] = {}
    for layer, path in sources.items():
        if path is None or not path.is_file():
            layers[layer] = None
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise WorkspaceError(
                f"Cannot read the {layer} constitution for member "
                f"{member.id!r}: {path}: {exc}"
            ) from exc
        layers[layer] = None if _TEMPLATE_MARKER in content else content
    return layers


def write_governance_bundle(
    member: Member, workspace_root: Path, feature_dir: Path
) -> Path:
    """Assemble the member's constitution layers into one bundle file.

    Writes ``<feature_dir>/governance/<member>.md`` (created on demand) and
    returns its absolute path. Every existing layer is embedded under a
    labeled heading; absent layers are marked as such so the dispatched agent
    can name which layers applied. Per-member files keep concurrent waves
    from racing on shared state.
    """
    layers = read_governance_layers(member, workspace_root)

    def relpath(path: Path, base: Path) -> str:
        try:
            return str(path.relative_to(base))
        except ValueError:
            return str(path)

    lines = [
        f"# Governance bundle — {member.id}",
        "",
        "Assembled by the multirepo orchestrator at dispatch time. Every layer",
        "below applies to this member's implementation; when layers conflict, the",
        "most restrictive rule wins (each layer narrows the one above, never",
        "loosens it).",
    ]
    for index, layer in enumerate(("workspace", "member", "local"), start=1):
        content = layers[layer]
        if layer == "workspace":
            source = relpath(
                workspace_root / WORKSPACE_CONSTITUTION_RELPATH, workspace_root
            )
        elif layer == "member":
            source = (
                relpath(member.constitution, workspace_root)
                if member.constitution is not None
                else "not declared in workspace.yml"
            )
        else:
            source = relpath(
                member.path / LOCAL_CONSTITUTION_RELPATH, member.path
            )
        lines.extend(
            [
                "",
                f"## Layer {index} — {_LAYER_LABELS[layer]} (`{source}`)",
                "",
                content.strip() if content else _ABSENT_LAYER,
            ]
        )

    bundle_dir = feature_dir / GOVERNANCE_DIR
    bundle_dir.mkdir(parents=True, exist_ok=True)
    bundle = bundle_dir / f"{member.id}.md"
    try:
        bundle.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise WorkspaceError(
            f"Cannot write the governance bundle for member {member.id!r}: "
            f"{bundle}: {exc}"
        ) from exc
    return bundle
