"""Run the orchestrator end to end against a throwaway workspace.

Usage (from the repository root):

    uv run --locked python scripts/dev/sandbox.py list
    uv run --locked python scripts/dev/sandbox.py run <scenario> [--out DIR]

Each scenario builds a central repository and member repositories, installs
the step and the workflows through the real ``specify`` CLI, runs the
workflow with a fake agent (tests/fixtures/fake-agent.sh), and writes
``evidence.json``: per-member results, the orchestration page's Status
column, the agent calls, the verification report and scenario-specific
files. Paths are normalized to ``<workspace>``, so the evidence is stable and
tests/test_sandbox.py compares it with tests/golden/sandbox/<scenario>.json.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
FAKE_AGENT = PACKAGE_ROOT / "tests" / "fixtures" / "fake-agent.sh"
FEATURE = "specs/001-demo"
RUN_ID = "sandbox"

_CHECK = "\n## Verification\n\n- check: `true`\n"
_DEFAULT_TASKS = {
    "s3": "- [ ] T001 create the bucket\n" + _CHECK,
    "lambda": "- [ ] T001 write the handler\n" + _CHECK,
}
_DEFAULT_MEMBERS: list[dict[str, Any]] = [
    {"id": "s3", "path": "repo-s3"},
    {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
]


@dataclass(frozen=True)
class Scenario:
    """One reproducible run; ``exercises`` is the feature-map entry."""

    exercises: str
    workflow: str = "multirepo"
    inputs: tuple[str, ...] = ()
    tasks: dict[str, str] = field(default_factory=lambda: dict(_DEFAULT_TASKS))
    extra_members: tuple[dict[str, Any], ...] = ()
    sentinels: dict[str, tuple[str, ...]] = field(default_factory=dict)
    watch: tuple[str, ...] = ()
    settle: float = 0.0
    integration: str = "claude"


SCENARIOS: dict[str, Scenario] = {
    "happy": Scenario("dependency waves, dispatch, objective verification (s3 then lambda)"),
    "agent-fails": Scenario(
        "a failed dispatch fails the member; stop_on_failure halts before the next wave",
        sentinels={"s3": ("fail-agent",)},
    ),
    "verify-retry": Scenario(
        "verify_retries: a failed check re-dispatches the agent with a feedback file",
        inputs=("verify_retries=1",),
        tasks={**_DEFAULT_TASKS, "lambda": "- [ ] T001 write the handler\n\n## Verification\n\n- fixed: `test -f fixed`\n"},
        sentinels={"lambda": ("fix-on-feedback",)},
    ),
    "incomplete": Scenario(
        "checks pass but the agent left tasks open: the member is incomplete, not done",
        sentinels={"s3": ("leave-open",)},
    ),
    "timeout": Scenario(
        "dispatch_timeout: the watchdog kills the hung agent and its children",
        inputs=("dispatch_timeout=2",),
        sentinels={"s3": ("hang-agent",)},
        watch=("repo-s3/late-write",),
        settle=3.0,
    ),
    "denied": Scenario(
        "on_permission_denied: an agent reporting a denied tool call is killed at once and fails",
        inputs=("dispatch_timeout=60",),
        sentinels={"s3": ("deny-agent",)},
        integration="devin",
    ),
    "verify-only": Scenario(
        "a contract-check member runs only its checks, after its producer; no agent",
        tasks={
            **_DEFAULT_TASKS,
            "contract-check": '## Verification\n\n- spec: `test -f "$SPECIFY_FEATURE_DIRECTORY/spec.md"`\n',
        },
        extra_members=({"id": "contract-check", "path": "repo-contracts", "depends_on": ["s3"], "plain": True},),
    ),
    "held": Scenario(
        "ready: false holds a member back, together with its dependents",
        tasks={**_DEFAULT_TASKS, "s3": "---\nready: false\n---\n" + _DEFAULT_TASKS["s3"]},
    ),
    "missing-skip": Scenario(
        "missing: skip dispatches the ready members and reports the absent clone",
        inputs=("missing=skip",),
        tasks={**_DEFAULT_TASKS, "glue": "- [ ] T001 write the job\n" + _CHECK},
        extra_members=({"id": "glue", "path": "repo-glue", "absent": True},),
    ),
    "check": Scenario("multirepo-check: readiness report and waves, nothing dispatched", workflow="multirepo-check"),
    "input-typo": Scenario(
        "strict settings: a mistyped input fails the step before any dispatch",
        inputs=("dry_run=ture",),
    ),
}

_STEP_ID = {"multirepo": "implement", "multirepo-check": "check"}


def _specify(*args: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["specify", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=300, check=False
    )


def _build(root: Path, scenario: Scenario) -> Path:
    central = root / "central"
    (central / ".specify").mkdir(parents=True)
    members = [*_DEFAULT_MEMBERS, *scenario.extra_members]
    manifest = {
        "schema_version": "1.0",
        "workspace": {"id": "sandbox", "name": "Sandbox"},
        "members": [
            {key: value for key, value in member.items() if key not in ("plain", "absent")}
            | {"path": f"../{member['path']}", "tasks_file": f"tasks/{member['id']}.md"}
            for member in members
        ],
    }
    (central / ".specify" / "workspace.yml").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    for member in members:
        if member.get("absent"):
            continue
        repo = root / member["path"]
        repo.mkdir(parents=True, exist_ok=True)
        if not member.get("plain"):
            (repo / ".specify").mkdir(exist_ok=True)
            (repo / ".specify" / "integration.json").write_text(
                json.dumps({"integration": scenario.integration}), encoding="utf-8"
            )
            skill = repo / f".{scenario.integration}" / "skills" / "speckit-multirepo-implement"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Implement\n", encoding="utf-8")
        for sentinel in scenario.sentinels.get(member["id"], ()):
            (repo / sentinel).write_text("", encoding="utf-8")

    feature = central / FEATURE
    (feature / "tasks").mkdir(parents=True)
    (feature / "spec.md").write_text("# Spec\n", encoding="utf-8")
    rows = "".join(f"| {m['id']} | tasks/{m['id']}.md | pending |\n" for m in members if m["id"] in scenario.tasks)
    (feature / "tasks.md").write_text(
        "# Orchestration\n\n| Member | Tasks | Status |\n|---|---|---|\n" + rows, encoding="utf-8"
    )
    for member_id, body in scenario.tasks.items():
        (feature / "tasks" / f"{member_id}.md").write_text(body, encoding="utf-8")
    return central


def _install(central: Path) -> None:
    commands = [
        ("workflow", "step", "add", "multirepo-implement", "--dev", str(PACKAGE_ROOT / "step" / "multirepo_implement")),
        *(("workflow", "add", str(PACKAGE_ROOT / "workflow" / name), "--dev")
          for name in ("multirepo", "multirepo-check", "multirepo-bootstrap")),
    ]
    for command in commands:
        result = _specify(*command, cwd=central)
        if result.returncode != 0:
            raise SystemExit(f"error: specify {' '.join(command)} failed:\n{result.stdout}{result.stderr}")


def _page_statuses(tasks_md: Path) -> dict[str, str]:
    rows = [line.split("|")[1:-1] for line in tasks_md.read_text(encoding="utf-8").splitlines() if line.startswith("| ")]
    return {cells[0].strip(): cells[2].strip() for cells in rows[1:]}


def _agent_calls(log: Path) -> list[dict[str, str]]:
    if not log.exists():
        return []
    records = [dict(line.split("=", 1) for line in block.strip().splitlines())
               for block in log.read_text(encoding="utf-8").split("---\n") if block.strip()]
    return [{"member": Path(record["cwd"]).name, "args": record["args"]} for record in records]


def _member_result(result: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {
        key: result[key] for key in ("repo", "status", "attempts", "exit_code", "timed_out", "blocked", "mode", "error", "reason")
        if key in result
    }
    verification = result.get("verification")
    if verification:
        kept["verification"] = {
            "status": verification["status"],
            **({"open_tasks": verification["open_tasks"]} if "open_tasks" in verification else {}),
            "checks": [{key: check[key] for key in ("name", "status", "exit_code", "expected_exit")}
                       for check in verification["commands"]],
        }
    return kept


def _normalize(value: Any, root: Path) -> Any:
    text = json.dumps(value).replace(str(root.resolve()), "<workspace>").replace(str(root), "<workspace>")
    return json.loads(text)


def run(name: str, out: Path) -> dict[str, Any]:
    """Run scenario *name* in *out* (created, must not exist) and return its evidence."""
    scenario = SCENARIOS[name]
    out.mkdir(parents=True)
    central = _build(out, scenario)
    _install(central)

    log = out / "agent-calls.log"
    env = {**os.environ, "SPECKIT_INTEGRATION_CLAUDE_EXECUTABLE": str(FAKE_AGENT),
           "SPECKIT_INTEGRATION_DEVIN_EXECUTABLE": str(FAKE_AGENT),
           "FAKE_AGENT_LOG": str(log), "SPECKIT_WORKFLOW_RUN_ID": RUN_ID}
    inputs = ["confirm=approve", "review=approve"] if scenario.workflow == "multirepo" else []
    inputs += [f"feature={FEATURE}", *scenario.inputs]
    completed = _specify("workflow", "run", scenario.workflow, *(arg for i in inputs for arg in ("-i", i)),
                         cwd=central, env=env)
    time.sleep(scenario.settle)

    state = json.loads((central / ".specify" / "workflows" / "runs" / RUN_ID / "state.json").read_text(encoding="utf-8"))
    step = state["step_results"].get(_STEP_ID[scenario.workflow], {})
    output = step.get("output") or {}
    report = central / FEATURE / "verification" / "report.md"
    evidence = {
        "scenario": name,
        "exercises": scenario.exercises,
        "command": f"specify workflow run {scenario.workflow} " + " ".join(f"-i {i}" for i in inputs),
        "exit_code": completed.returncode,
        "run_status": state["status"],
        "step": {
            "status": step.get("status"),
            "error": step.get("error"),
            **{key: output[key] for key in ("waves", "failed", "missing", "not_ready", "stopped_after_wave",
                                             "verification", "verification_summary") if key in output},
            "results": [_member_result(result) for result in output.get("results", [])],
            **({"members": [{key: m[key] for key in ("repo", "status", "participant") if key in m}
                            for m in output["members"]]} if output.get("dry_run") else {}),
        },
        "orchestration_page": _page_statuses(central / FEATURE / "tasks.md"),
        "agent_calls": _agent_calls(log),
        "files": {path: (out / path).exists() for path in scenario.watch},
        "report_md": report.read_text(encoding="utf-8") if report.exists() else None,
    }
    evidence = _normalize(evidence, out)
    (out / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def _summary(evidence: dict[str, Any], out: Path) -> str:
    lines = [
        f"scenario   {evidence['scenario']} — {evidence['exercises']}",
        f"command    {evidence['command']}",
        f"run        {evidence['run_status']} (exit {evidence['exit_code']})",
    ]
    if evidence["step"].get("error"):
        lines.append(f"error      {evidence['step']['error']}")
    results = evidence["step"]["results"]
    if results:
        lines.append(f"{'member':<16}{'result':<12}{'verification':<14}{'attempts':<10}page")
        for result in results:
            lines.append(
                f"{result['repo']:<16}{result['status']:<12}"
                f"{result.get('verification', {}).get('status', '—'):<14}{result.get('attempts', '—')!s:<10}"
                f"{evidence['orchestration_page'].get(result['repo'], '—')}"
            )
    lines.append(f"agent      {len(evidence['agent_calls'])} call(s)")
    for path, exists in evidence["files"].items():
        lines.append(f"file       {path}: {'present' if exists else 'absent'}")
    lines.append(f"evidence   {out / 'evidence.json'}")
    lines.append(f"workspace  {out}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="list the scenarios and what each exercises")
    run_parser = commands.add_parser("run", help="run one scenario and write evidence.json")
    run_parser.add_argument("scenario", choices=sorted(SCENARIOS))
    run_parser.add_argument("--out", type=Path, help="directory to create (default: a new temp dir)")
    args = parser.parse_args(argv)

    if args.action == "list":
        width = max(map(len, SCENARIOS))
        for name, scenario in SCENARIOS.items():
            print(f"{name:<{width}}  {scenario.exercises}")
        return 0
    out = args.out or Path(tempfile.mkdtemp(prefix=f"multirepo-sandbox-{args.scenario}-")) / "run"
    print(_summary(run(args.scenario, out), out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
