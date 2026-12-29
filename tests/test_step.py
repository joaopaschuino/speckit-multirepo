"""Tests for the multirepo-implement workflow step."""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest

from conftest import (
    FakeIntegration,
    make_feature,
    make_member,
    write_workspace,
)

S3 = "repo-s3"
LAMBDA = "repo-lambda"
GLUE = "repo-glue"
TASK = "- [ ] T001 implement\n"


@pytest.fixture()
def workspace_setup(tmp_path):
    """Central repo + s3/lambda members (lambda depends on s3) + feature."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3"},
            {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
            {"id": "glue", "path": "repo-glue"},  # not part of the feature
        ],
    )
    members = {
        "s3": make_member(tmp_path, "s3"),
        "lambda": make_member(tmp_path, "lambda"),
        "glue": make_member(tmp_path, "glue"),
    }
    feature = make_feature(central, task_files={"s3": TASK, "lambda": TASK})
    return central, members, feature


def patch_integration(monkeypatch, calls, fail_repos=None, leave_open=None):
    """Point get_integration at a FakeIntegration.

    The step imports get_integration lazily inside its methods, so patching
    the source module attribute covers every call site. FakeIntegration keys
    failure by the member directory basename (repo-<id>).
    """
    import specify_cli.integrations as integrations_module

    fake = FakeIntegration(calls, fail_repos, leave_open)
    monkeypatch.setattr(integrations_module, "get_integration", lambda key: fake)


def make_context(step_module, project_root, inputs=None):
    return step_module.StepContext(project_root=str(project_root), inputs=inputs or {})


def test_execute_dispatches_in_waves(workspace_setup, step_module, monkeypatch, dispatch_calls, capsys):
    central, members, feature = workspace_setup
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)
    (central / ".specify" / "feature.json").write_text(
        json.dumps({"feature_directory": "specs/001-demo"}), encoding="utf-8"
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "implement", "type": "multirepo-implement"}, make_context(step_module, central)
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert result.output["workspace"] == "platform"
    assert result.output["feature"] == str(feature)
    assert result.output["waves"] == [["s3"], ["lambda"]]
    assert result.output["failed"] == []
    assert [c["member"] for c in dispatch_calls] == [S3, LAMBDA]  # dependency order
    for call in dispatch_calls:
        assert call["command"] == "speckit.multirepo.implement"
        assert call["project_root"] == str(members[call["member"].removeprefix("repo-")])
        assert call["args"].startswith("tasks/")
        assert call["stream"] is True  # sequential waves stream live output
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["s3"]["wave"] == 0
    assert per_repo["lambda"]["wave"] == 1
    assert "glue" not in per_repo  # auto-detection: no tasks file in feature
    for member in per_repo:
        path = feature / "verification" / f"{member}.dispatch.log"
        assert per_repo[member]["dispatch_log"] == str(path)
        log = path.read_text(encoding="utf-8")
        assert log.startswith(f"# Dispatch log — {member}\n")
        assert "### attempt 1" in log
        assert log.endswith("=== stdout\n=== stderr\n")
    assert "[s3] wave 0 dispatch finished (attempt 1) (exit 0)" in capsys.readouterr().err


def test_execute_feature_from_config_and_env(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls)

    # Explicit 'feature' setting wins over the environment.
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", "/nonexistent/from-env")
    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )
    assert result.status == step_module.StepStatus.COMPLETED

    # Environment fallback with an absolute central feature path.
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", str(central / "specs" / "001-demo"))
    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement"}, make_context(step_module, central)
    )
    assert result.status == step_module.StepStatus.COMPLETED


def test_execute_exports_feature_env_and_restores(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, _members, _feature = workspace_setup
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", "/pre-existing")
    monkeypatch.delenv("SPECIFY_FEATURE_NO_PERSIST", raising=False)
    captured = {}

    class EnvCapture(FakeIntegration):
        def dispatch_command(self, command_name, args="", *, project_root=None, **kwargs):
            captured[str(project_root)] = (
                os.environ.get("SPECIFY_FEATURE_DIRECTORY"),
                os.environ.get("SPECIFY_FEATURE_NO_PERSIST"),
            )
            return super().dispatch_command(
                command_name, args, project_root=project_root, **kwargs
            )

    import specify_cli.integrations as integrations_module

    monkeypatch.setattr(
        integrations_module, "get_integration", lambda key: EnvCapture(dispatch_calls)
    )

    step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    for env in captured.values():
        assert env[0] == str(central / "specs" / "001-demo")
        assert env[1] == "1"  # no-persist by default
    # Original values restored after the step.
    assert os.environ["SPECIFY_FEATURE_DIRECTORY"] == "/pre-existing"
    assert "SPECIFY_FEATURE_NO_PERSIST" not in os.environ


def test_execute_persist_feature_removes_no_persist(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, _members, _feature = workspace_setup
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)
    monkeypatch.setenv("SPECIFY_FEATURE_NO_PERSIST", "1")
    captured = {}

    class EnvCapture(FakeIntegration):
        def dispatch_command(self, command_name, args="", *, project_root=None, **kwargs):
            captured[str(project_root)] = os.environ.get("SPECIFY_FEATURE_NO_PERSIST")
            return super().dispatch_command(
                command_name, args, project_root=project_root, **kwargs
            )

    import specify_cli.integrations as integrations_module

    monkeypatch.setattr(
        integrations_module, "get_integration", lambda key: EnvCapture(dispatch_calls)
    )

    step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "persist_feature": True,
        },
        make_context(step_module, central),
    )

    assert set(captured.values()) == {None}  # removed for dispatch...
    assert os.environ.get("SPECIFY_FEATURE_NO_PERSIST") == "1"  # ...and restored after


def test_execute_repos_subset(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo", "repos": ["lambda"]},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert [c["member"] for c in dispatch_calls] == [LAMBDA]
    assert result.output["waves"] == [["lambda"]]  # s3 dropped from subgraph


def test_execute_skip_completed(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, feature = workspace_setup
    (feature / "tasks" / "lambda.md").write_text(
        "- [x] done task\n- [X] also done\n", encoding="utf-8"
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert [c["member"] for c in dispatch_calls] == [S3]  # lambda skipped
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["lambda"]["status"] == "skipped"


def test_execute_stop_on_failure(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls, fail_repos={S3: 1})

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert [c["member"] for c in dispatch_calls] == [S3]  # lambda never dispatched
    assert result.output["failed"] == ["s3"]
    assert result.output["stopped_after_wave"] == 0
    assert "1 member dispatch(es) failed: s3 (exit 1)" in (result.error or "")
    html = (feature / "verification" / "report.html").read_text(encoding="utf-8")
    assert "0/2 members verified" in html
    assert "not dispatched" in html
    assert "<h3>lambda</h3><p>stopped after wave 1 failed</p>" in html


def test_execute_continue_on_failure(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls, fail_repos={S3: 1})

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "stop_on_failure": False,
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert [c["member"] for c in dispatch_calls] == [S3, LAMBDA]  # lambda still ran
    assert result.output["stopped_after_wave"] is None
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["lambda"]["status"] == "completed"
    assert per_repo["s3"]["status"] == "failed"
    assert per_repo["s3"]["error"] == "boom"


def test_execute_parallel_wave_uses_captured_dispatch(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, _members, feature = workspace_setup
    for member in ("s3", "glue"):
        (feature / "tasks" / f"{member}.md").write_text(verified_tasks("unit: `true`"), encoding="utf-8")
    barrier = Barrier(2, timeout=5)

    def captured_dispatch(root, _args, _kwargs):
        barrier.wait()
        return {"exit_code": 0, "stdout": f"{root.name} stdout", "stderr": f"{root.name} stderr\n"}

    patch_scripted(monkeypatch, dispatch_calls, {S3: captured_dispatch, GLUE: captured_dispatch})

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "repos": ["s3", "glue"],  # independent => same wave
            "max_concurrency": 2,
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert result.output["waves"] == [["glue", "s3"]]
    assert sorted(c["member"] for c in dispatch_calls) == sorted([GLUE, S3])
    assert all(c["stream"] is False for c in dispatch_calls)  # captured under timeout
    events_path = feature / "verification" / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert len(events) == 12  # including one task_done per member
    assert [event["event"] for event in events[:2]] == ["dispatch_started", "dispatch_started"]
    assert all(event["wave"] == 0 and event["attempt"] == 1 and event["ts"] > 0 for event in events)
    html = Path(result.output["verification_report_html"]).read_text(encoding="utf-8")
    assert "<code>verification/events.jsonl</code>" in html
    for entry in result.output["results"]:
        member = entry["repo"]
        member_events = [event for event in events if event["member"] == member]
        assert [event["event"] for event in member_events] == [
            "dispatch_started", "task_done", "dispatch_finished",
            "verification_started", "verification_finished", "member_finished",
        ]
        assert member_events[2]["exit_code"] == 0
        assert member_events[2]["timed_out"] is False
        assert member_events[4]["status"] == "verified"
        assert member_events[5]["status"] == "completed"
        path = feature / "verification" / f"{member}.dispatch.log"
        assert entry["dispatch_log"] == str(path)
        log = path.read_text(encoding="utf-8")
        assert log.startswith(f"# Dispatch log — {member}\n\n### attempt 1\n")
        assert f"wave 0\nCommand: speckit.multirepo.implement tasks/{member}.md " in log
        assert f"=== stdout\nrepo-{member} stdout\n=== stderr\nrepo-{member} stderr\n" in log
        assert f"<code>verification/{member}.dispatch.log</code>" in html


def test_execute_invalid_member_blocks_all(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, members, _feature = workspace_setup
    # Break the s3 member: no integration configured anywhere.
    (members["s3"] / ".specify" / "integration.json").unlink()
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []  # validated before any dispatch
    assert "Member validation failed" in (result.error or "")
    assert "s3" in (result.error or "")


def test_execute_unknown_repo_in_config(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo", "repos": ["ghost"]},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []
    assert "No workspace members participate" in (result.error or "")


def test_execute_no_feature(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement"}, make_context(step_module, central)
    )

    assert result.status == step_module.StepStatus.FAILED
    assert "No feature directory" in (result.error or "")


def test_execute_no_participants(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, _feature = workspace_setup
    empty_feature = make_feature(central, slug="002-empty", task_files={})
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": str(empty_feature)},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert "No workspace members participate" in (result.error or "")


def test_execute_missing_workspace(tmp_path, step_module, monkeypatch, dispatch_calls):
    patch_integration(monkeypatch, dispatch_calls)
    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement"}, make_context(step_module, tmp_path)
    )
    assert result.status == step_module.StepStatus.FAILED
    assert "workspace manifest" in (result.error or "").lower()


def test_execute_member_constitution_in_args(tmp_path, step_module, monkeypatch, dispatch_calls):
    """Every dispatch receives its governance bundle as the second token."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"},
            {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
        ],
    )
    make_member(tmp_path, "s3")
    make_member(tmp_path, "lambda")
    make_feature(central, task_files={"s3": TASK, "lambda": TASK})
    constitution = central / "constitutions" / "s3.md"
    constitution.parent.mkdir()
    constitution.write_text("# s3 type rules\n", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    governance = central / "specs" / "001-demo" / "governance"
    by_args = {c["member"]: c for c in dispatch_calls}
    assert by_args[S3]["args"] == f"tasks/s3.md {governance / 's3.md'}"
    # The bundle protocol is uniform: dispatched even without a configured
    # constitution, so the agent never has to guess which layers exist.
    assert by_args[LAMBDA]["args"] == f"tasks/lambda.md {governance / 'lambda.md'}"
    assert "# s3 type rules" in (governance / "s3.md").read_text(encoding="utf-8")
    lambda_text = (governance / "lambda.md").read_text(encoding="utf-8")
    assert "Layer 2" in lambda_text
    assert "Not present" in lambda_text
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["s3"]["constitution"] == str(constitution)
    assert per_repo["s3"]["governance"] == str(governance / "s3.md")
    assert per_repo["lambda"]["constitution"] is None
    assert per_repo["lambda"]["governance"] == str(governance / "lambda.md")


def test_execute_parallel_members_get_their_own_constitution(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """Concurrent waves each receive their own bundle (args, not shared env)."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"},
            {"id": "glue", "path": "repo-glue", "constitution": "constitutions/glue.md"},
        ],
    )
    make_member(tmp_path, "s3")
    make_member(tmp_path, "glue")
    make_feature(central, task_files={"s3": TASK, "glue": TASK})
    constitutions = central / "constitutions"
    constitutions.mkdir()
    (constitutions / "s3.md").write_text("# s3\n", encoding="utf-8")
    (constitutions / "glue.md").write_text("# glue\n", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "max_concurrency": 2,
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    by_args = {c["member"]: c for c in dispatch_calls}
    assert by_args[S3]["args"].endswith("governance/s3.md")
    assert by_args[GLUE]["args"].endswith("governance/glue.md")
    governance = central / "specs" / "001-demo" / "governance"
    assert "# s3" in (governance / "s3.md").read_text(encoding="utf-8")
    assert "# glue" in (governance / "glue.md").read_text(encoding="utf-8")


def test_execute_governance_bundle_assembles_all_layers(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """Workspace, member/type, and local layers all land in the bundle."""
    central = write_workspace(
        tmp_path,
        members=[{"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"}],
    )
    member = make_member(tmp_path, "s3")
    make_feature(central, task_files={"s3": TASK})
    memory = central / ".specify" / "memory"
    memory.mkdir(parents=True)
    (memory / "constitution.md").write_text("# workspace rules\n", encoding="utf-8")
    constitution = central / "constitutions" / "s3.md"
    constitution.parent.mkdir()
    constitution.write_text("# s3 type rules\n", encoding="utf-8")
    local_memory = member / ".specify" / "memory"
    local_memory.mkdir(parents=True)
    (local_memory / "constitution.md").write_text("# s3 local rules\n", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    bundle = central / "specs" / "001-demo" / "governance" / "s3.md"
    text = bundle.read_text(encoding="utf-8")
    assert "## Layer 1 — Workspace constitution" in text
    assert "# workspace rules" in text
    assert "## Layer 2 — Member/type constitution" in text
    assert "# s3 type rules" in text
    assert "## Layer 3 — Local constitution" in text
    assert "# s3 local rules" in text
    # The dispatch received the bundle, not the raw constitution path.
    assert dispatch_calls[0]["args"] == f"tasks/s3.md {bundle}"


def test_execute_governance_bundle_without_any_layers(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """No constitutions anywhere: the bundle is still written and dispatched."""
    central = write_workspace(tmp_path, members=[{"id": "s3", "path": "repo-s3"}])
    make_member(tmp_path, "s3")
    make_feature(central, task_files={"s3": TASK})
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    bundle = central / "specs" / "001-demo" / "governance" / "s3.md"
    assert bundle.read_text(encoding="utf-8").count("Not present") == 3
    assert dispatch_calls[0]["args"].endswith("governance/s3.md")


def test_execute_template_constitution_is_reported_absent(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """A local layer still holding the specify init template defines nothing."""
    central = write_workspace(tmp_path, members=[{"id": "s3", "path": "repo-s3"}])
    member = make_member(tmp_path, "s3")
    make_feature(central, task_files={"s3": TASK})
    local_memory = member / ".specify" / "memory"
    local_memory.mkdir(parents=True)
    (local_memory / "constitution.md").write_text(
        "# [PROJECT_NAME] Constitution\n[PRINCIPLE_1_DESCRIPTION]\n",
        encoding="utf-8",
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    bundle = central / "specs" / "001-demo" / "governance" / "s3.md"
    text = bundle.read_text(encoding="utf-8")
    assert "## Layer 3" in text
    assert "Not present" in text.split("## Layer 3")[1]
    assert "[PRINCIPLE_1_DESCRIPTION]" not in text  # template noise never dispatched


def test_execute_unreadable_constitution_blocks_dispatch(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """A constitution that exists but cannot be read fails before any dispatch."""
    central = write_workspace(
        tmp_path,
        members=[{"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"}],
    )
    make_member(tmp_path, "s3")
    make_feature(central, task_files={"s3": TASK})
    constitution = central / "constitutions" / "s3.md"
    constitution.parent.mkdir()
    constitution.write_bytes(b"# s3 type rules \xff\xfe\n")  # invalid UTF-8
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []  # fail fast before any dispatch
    assert "Cannot read the member constitution" in (result.error or "")
    assert "s3" in (result.error or "")


def test_execute_unwritable_bundle_fails_that_member(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """A bundle that cannot be written fails the member instead of raising."""
    central = write_workspace(
        tmp_path,
        members=[{"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"}],
    )
    make_member(tmp_path, "s3")
    feature = make_feature(central, task_files={"s3": TASK})
    (central / "constitutions").mkdir()
    (central / "constitutions" / "s3.md").write_text("# s3\n", encoding="utf-8")
    feature.chmod(0o555)  # governance/ cannot be created inside the feature dir
    patch_integration(monkeypatch, dispatch_calls)
    try:
        result = step_module.MultiRepoImplementStep().execute(
            {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
            make_context(step_module, central),
        )

        assert result.status == step_module.StepStatus.FAILED
        assert dispatch_calls == []  # the agent never ran without its bundle
        per_repo = {r["repo"]: r for r in result.output["results"]}
        assert per_repo["s3"]["status"] == "failed"
        assert "governance bundle failed" in (per_repo["s3"]["error"] or "")
    finally:
        feature.chmod(0o755)


def test_execute_missing_constitution_blocks_dispatch(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    central = write_workspace(
        tmp_path,
        members=[{"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"}],
    )
    make_member(tmp_path, "s3")
    make_feature(central, task_files={"s3": TASK})
    # No constitutions/ directory: the configured file does not exist.
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []  # fail fast before any dispatch
    assert "constitution file not found" in (result.error or "")
    assert "s3" in (result.error or "")


def test_execute_dry_run_reports_without_dispatch(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """Dry run classifies every declared member and dispatches nothing."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3", "domain": "ingestion"},
            {
                "id": "lambda",
                "path": "repo-lambda",
                "depends_on": ["s3"],
                "domain": "ingestion",
                "communicates_with": ["s3"],
            },
        ],
    )
    make_member(tmp_path, "s3")  # ready
    # lambda: directory absent entirely (never cloned)
    make_feature(central, task_files={"s3": TASK, "lambda": TASK})
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "dry_run": True,
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert dispatch_calls == []  # nothing dispatched
    assert result.output["dry_run"] is True
    assert result.output["results"] == []
    assert result.output["failed"] == []
    assert result.output["missing"] == ["lambda"]
    assert result.output["waves"] == [["s3"]]  # only ready participants

    members = {m["repo"]: m for m in result.output["members"]}
    assert members["s3"]["status"] == "ready"
    assert members["s3"]["participant"] is True
    assert members["lambda"]["status"] == "not-cloned"
    assert members["lambda"]["participant"] is True
    assert members["lambda"]["reason"] == (
        f"member path not found: {(tmp_path / 'repo-lambda').resolve()}"
    )
    assert members["s3"]["domain"] == "ingestion"
    assert "communicates_with" not in members["s3"]
    assert members["lambda"]["communicates_with"] == ["s3"]
    assert 'subgraph d_0["ingestion"]' in result.output["topology"]
    # s3 -> lambda is both a depends_on edge and a communicated pair: drawn once.
    # s3 -> lambda is both a depends_on edge and a communicated pair: both drawn.
    assert "m_s3 ==> m_lambda" in result.output["topology"]
    assert "m_lambda -.-> m_s3" in result.output["topology"]


@pytest.mark.parametrize(
    ("integration", "artifact"),
    [
        ("claude", ".claude/skills/speckit-custom-run/SKILL.md"),
        ("gemini", ".gemini/commands/speckit.custom.run.toml"),
        ("copilot", ".github/skills/speckit-custom-run/SKILL.md"),
    ],
)
def test_execute_dry_run_checks_the_resolved_command(integration, artifact, workspace_setup, step_module):
    central, members, feature = workspace_setup
    for member in members.values():
        (member / ".specify" / "integration.json").write_text(json.dumps({"integration": integration}))
    installed = members["s3"] / artifact
    installed.parent.mkdir(parents=True)
    installed.write_text("# Custom command\n", encoding="utf-8")

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": str(feature),
            "dry_run": True,
            "command": "{{ inputs.command }}",
        },
        make_context(step_module, central, inputs={"command": "speckit.custom.run"}),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    report = {member["repo"]: member for member in result.output["members"]}
    assert report["s3"]["status"] == "ready"
    assert report["lambda"]["status"] == "command-missing"
    assert "speckit.custom.run" in report["lambda"]["reason"]


@pytest.mark.parametrize(
    ("git_repo", "command_dir", "expected_status"),
    [
        (True, "checkout/services", "ready"),
        (True, ".", "command-missing"),
        (False, "checkout", "command-missing"),
    ],
)
def test_command_search_stops_at_git_root(
    git_repo, command_dir, expected_status, tmp_path, step_module, monkeypatch, dispatch_calls,
):
    checkout = tmp_path / "checkout"
    parent = checkout / "services"
    member = make_member(parent, "s3")
    command = Path(".fake/commands/speckit.multirepo.implement.md")
    (member / command).unlink()
    artifact = tmp_path / command_dir / command
    artifact.parent.mkdir(parents=True)
    artifact.write_text("# Implement\n", encoding="utf-8")
    if git_repo:
        subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)

    central = write_workspace(tmp_path, [{"id": "s3", "path": "checkout/services/repo-s3"}])
    feature = make_feature(central, task_files={"s3": "- [ ] T001 implement\n"})
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, dry_run=True)

    assert result.status == step_module.StepStatus.COMPLETED
    assert result.output["members"][0]["status"] == expected_status


@pytest.mark.parametrize("repos", [None, ["s3", "lambda", "glue"]])
def test_members_without_tasks_are_not_checked_for_commands_or_dispatched(
    repos, workspace_setup, step_module, monkeypatch, dispatch_calls,
):
    central, members, feature = workspace_setup
    (feature / "tasks" / "lambda.md").write_text("", encoding="utf-8")
    for repo in ("lambda", "glue"):
        (members[repo] / ".fake/commands/speckit.multirepo.implement.md").unlink()
    patch_integration(monkeypatch, dispatch_calls)

    check = run_step(step_module, central, feature, dry_run=True, repos=repos)
    assert check.status == step_module.StepStatus.COMPLETED
    report = {member["repo"]: member for member in check.output["members"]}
    assert report["lambda"]["status"] == report["glue"]["status"] == "ready"
    assert report["lambda"]["participant"] is False
    assert report["glue"]["participant"] is False
    assert check.output["waves"] == [["s3"]]
    assert dispatch_calls == []

    result = run_step(step_module, central, feature, repos=repos)
    assert result.status == step_module.StepStatus.COMPLETED
    assert [member["repo"] for member in result.output["members"]] == ["s3"]
    assert [call["member"] for call in dispatch_calls] == [S3]


def test_command_check_includes_completed_tasks(
    workspace_setup, step_module, monkeypatch, dispatch_calls,
):
    central, members, feature = workspace_setup
    (feature / "tasks" / "lambda.md").write_text("- [x] T001 done\n", encoding="utf-8")
    (members["lambda"] / ".fake/commands/speckit.multirepo.implement.md").unlink()
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, skip_completed=True)

    assert result.status == step_module.StepStatus.FAILED
    report = {member["repo"]: member for member in result.output["members"]}
    assert report["lambda"]["status"] == "command-missing"
    assert dispatch_calls == []


def test_execute_dry_run_without_feature_reports_whole_workspace(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """A feature-less dry run is the workspace-level readiness report."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3"},
            {"id": "glue", "path": "repo-glue", "constitution": "constitutions/glue.md"},
        ],
    )
    make_member(tmp_path, "s3")
    make_member(tmp_path, "glue")
    patch_integration(monkeypatch, dispatch_calls)
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "dry_run": True},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert dispatch_calls == []
    members = {m["repo"]: m for m in result.output["members"]}
    assert members["s3"]["status"] == "ready"
    assert members["glue"]["status"] == "constitution-missing"
    assert result.output["waves"] == [["s3"]]  # glue not dispatchable


def test_execute_missing_skip_dispatches_ready_and_reports_missing(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3"},
            {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
        ],
    )
    make_member(tmp_path, "s3")
    # lambda: cloned but bare — no .specify/ (never initialized)
    (tmp_path / "repo-lambda").mkdir()
    make_feature(central, task_files={"s3": TASK, "lambda": TASK})
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "missing": "skip",
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.COMPLETED
    assert [c["member"] for c in dispatch_calls] == [S3]
    assert result.output["waves"] == [["s3"]]
    assert result.output["missing"] == ["lambda"]
    assert result.output["failed"] == []
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["s3"]["status"] == "completed"
    assert per_repo["lambda"]["status"] == "missing"
    assert "not a Spec Kit project" in per_repo["lambda"]["reason"]


def test_execute_missing_skip_still_fails_on_config_errors(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    """skip covers missing clones, not workspace configuration mistakes."""
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3"},
            {"id": "lambda", "path": "repo-lambda"},
        ],
    )
    s3 = make_member(tmp_path, "s3")
    (s3 / ".specify" / "integration.json").unlink()  # config error
    # lambda not cloned at all
    make_feature(central, task_files={"s3": TASK})
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "specs/001-demo",
            "missing": "skip",
        },
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []
    assert "Member validation failed" in (result.error or "")
    assert "no integration configured" in (result.error or "")


def test_execute_uncloned_participant_fails_by_default(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    central = write_workspace(
        tmp_path,
        members=[{"id": "lambda", "path": "repo-lambda"}],
    )
    make_feature(central, task_files={"lambda": TASK})
    # repo-lambda never cloned
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "i", "type": "multirepo-implement", "feature": "specs/001-demo"},
        make_context(step_module, central),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert dispatch_calls == []
    assert "member path not found" in (result.error or "")


def test_validate_missing_and_dry_run_settings(step_module):
    errors = step_module.MultiRepoImplementStep().validate(
        {"id": "i", "type": "multirepo-implement", "missing": "bogus", "dry_run": 3}
    )
    assert any("'missing' must be 'error' or 'skip'" in e for e in errors)
    assert any("'dry_run' must be" in e for e in errors)

    # Workflow-input expressions and boolean strings flow through.
    assert step_module.MultiRepoImplementStep().validate(
        {
            "id": "i",
            "type": "multirepo-implement",
            "missing": "{{ inputs.missing }}",
            "dry_run": "{{ inputs.dry_run }}",
        }
    ) == []
    assert step_module.MultiRepoImplementStep().validate(
        {"id": "i", "type": "multirepo-implement", "missing": "skip", "dry_run": True}
    ) == []


def test_validate_reports_config_errors(step_module):
    errors = step_module.MultiRepoImplementStep().validate(
        {
            "id": "i",
            "type": "multirepo-implement",
            "bogus": True,
            "repos": 5,
            "max_concurrency": True,
            "dispatch_timeout": 0,
            "skip_completed": "maybe",
        }
    )
    assert any("unknown fields" in e for e in errors)
    assert any("'repos' must be a list" in e for e in errors)
    assert any("'max_concurrency'" in e for e in errors)
    assert any("'dispatch_timeout'" in e for e in errors)
    assert any("'skip_completed'" in e for e in errors)


def test_validate_accepts_minimal_and_expression_configs(step_module):
    assert step_module.MultiRepoImplementStep().validate(
        {"id": "i", "type": "multirepo-implement"}
    ) == []
    assert step_module.MultiRepoImplementStep().validate(
        {
            "id": "i",
            "type": "multirepo-implement",
            "feature": "{{ inputs.feature }}",
            "max_concurrency": 3,
            "skip_completed": False,
        }
    ) == []


# -- objective verification, retry, watchdog, status, contract-check --------

ORCHESTRATION_PAGE = (
    "# Orchestration page\n\n"
    "| Member | Tasks file | Depends on | Status |\n"
    "|--------|------------|------------|--------|\n"
    "| s3 | tasks/s3.md | — | pending |\n"
    "| lambda | tasks/lambda.md | s3 | pending |\n"
)


def verified_tasks(*commands: str) -> str:
    lines = ["- [ ] T001 implement", "", "## Verification", ""]
    lines.extend(f"- {command}" for command in commands)
    return "\n".join(lines) + "\n"


class ScriptedIntegration(FakeIntegration):
    """FakeIntegration with a per-member side effect run on each dispatch."""

    def __init__(self, calls, effects, leave_open=None):
        super().__init__(calls, leave_open=leave_open)
        self._effects = effects

    def dispatch_command(self, command_name, args="", *, project_root=None, **kwargs):
        result = super().dispatch_command(command_name, args, project_root=project_root, **kwargs)
        effect = self._effects.get(Path(str(project_root)).name)
        if effect is not None:
            return effect(Path(str(project_root)), args, kwargs) or result
        return result


def patch_scripted(monkeypatch, calls, effects, leave_open=None):
    import specify_cli.integrations as integrations_module

    fake = ScriptedIntegration(calls, effects, leave_open)
    monkeypatch.setattr(integrations_module, "get_integration", lambda key: fake)


def run_step(step_module, central, feature, **config):
    return step_module.MultiRepoImplementStep().execute(
        {"id": "implement", "type": "multirepo-implement", "feature": str(feature), **config},
        make_context(step_module, central),
    )


def test_parse_verification_section(step_module):
    verification = step_module.verification
    text = (
        "- [ ] T001 task\n\n## Verification\n\n"
        "<!-- - ignored: `false` -->\n"
        "- lint: `npm run lint` → exit 0\n"
        "- `make test`\n"
        "- e2e: ``grep -q '`' f`` (expected exit code 1)\n"
        "```sh\n- not-a-check: `false`\n```\n"
        "## Notes\n- after: `false`\n"
    )
    commands = verification.parse_verification(text)
    assert [(c.name, c.command, c.expected_exit) for c in commands] == [
        ("lint", "npm run lint", 0),
        ("check-2", "make test", 0),
        ("e2e", "grep -q '`' f", 1),
    ]
    assert verification.parse_verification("- [ ] T001\n") is None
    assert verification.parse_verification("## Verification\n\nnone yet\n") == []


def test_verification_passing_records_verified_and_status(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    (feature / "tasks" / "s3.md").write_text(
        verified_tasks(
            f'cwd: `test "$(pwd -P)" = "{members["s3"].resolve()}"`',
            "test: `true` → exit 0",
            "e2e: `exit 3` → exit 3",
        ),
        encoding="utf-8",
    )
    seen_status: list[str] = []

    def record_page(_root, _args, _kwargs):
        seen_status.append((feature / "tasks.md").read_text(encoding="utf-8"))

    patch_scripted(monkeypatch, dispatch_calls, {S3: record_page})

    result = run_step(step_module, central, feature)

    assert result.status == step_module.StepStatus.COMPLETED, result.error
    per_repo = {r["repo"]: r for r in result.output["results"]}
    s3 = per_repo["s3"]
    assert s3["status"] == "completed"
    assert s3["attempts"] == 1
    assert s3["verification"]["status"] == "verified"
    assert [c["status"] for c in s3["verification"]["commands"]] == ["passed"] * 3
    assert s3["verification"]["commands"][2]["exit_code"] == 3
    assert per_repo["lambda"]["verification"]["status"] == "skipped"
    assert result.output["verification"] == {"s3": "verified", "lambda": "skipped"}
    assert "verified: s3" in result.output["verification_summary"]
    log = feature / "verification" / "s3.log"
    assert log.is_file() and "=== test: true" in log.read_text(encoding="utf-8")
    report = (feature / "verification" / "report.md").read_text(encoding="utf-8")
    assert "| s3 | completed | verified | 1 | — |" in report
    assert result.output["verification_report"] == str(feature / "verification" / "report.md")
    html_path = feature / "verification" / "report.html"
    assert result.output["verification_report_html"] == str(html_path)
    html = html_path.read_text(encoding="utf-8")
    assert "<!doctype html>" in html
    assert "completed · verified" in html
    assert "Nothing requires attention." in html
    assert "<script" not in html

    # Status column: dispatched while the agent runs, then the outcome.
    assert "| s3 | tasks/s3.md | — | dispatched |" in seen_status[0]
    page = (feature / "tasks.md").read_text(encoding="utf-8")
    assert "| s3 | tasks/s3.md | — | verified |" in page
    assert "| lambda | tasks/lambda.md | s3 | completed |" in page
    assert page.startswith("# Orchestration page\n\n| Member | Tasks file |")


def test_verification_failure_retries_with_feedback(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    (feature / "tasks" / "s3.md").write_text(
        verified_tasks("unit: `test -f fixed || { echo 'fixed missing'; exit 2; }`", "lint: `true`"),
        encoding="utf-8",
    )
    feedback_seen: list[str] = []

    def fix_on_feedback(root, args, _kwargs):
        parts = args.split(" ")
        if len(parts) == 3:  # tasks file, governance bundle, feedback file
            feedback_seen.append(Path(parts[2]).read_text(encoding="utf-8"))
            (root / "fixed").write_text("", encoding="utf-8")
        attempt = len(parts) - 1
        return {"exit_code": 0, "stdout": f"output {attempt}", "stderr": f"errors {attempt}"}

    patch_scripted(monkeypatch, dispatch_calls, {S3: fix_on_feedback})

    result = run_step(step_module, central, feature, verify_retries=2, max_concurrency=2)

    assert result.status == step_module.StepStatus.COMPLETED, result.error
    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["status"] == "completed"
    assert s3["attempts"] == 2
    assert s3["verification"]["status"] == "verified"
    assert s3["verification"]["runs"] == 2
    s3_calls = [c for c in dispatch_calls if c["member"] == S3]
    assert len(s3_calls) == 2
    assert len(s3_calls[0]["args"].split(" ")) == 2
    assert s3_calls[1]["args"].endswith("verification/s3.feedback.md")
    dispatch_log = Path(s3["dispatch_log"]).read_text(encoding="utf-8")
    first, second = dispatch_log.split("### attempt 2")
    assert "### attempt 1" in first
    assert "=== stdout\noutput 1\n=== stderr\nerrors 1\n" in first
    assert "=== stdout\noutput 2\n=== stderr\nerrors 2\n" in second
    assert "## unit — exit 2, expected 0" in feedback_seen[0]
    assert "and some failed" in feedback_seen[0]
    assert "All checks passed" not in feedback_seen[0]
    assert "fixed missing" in feedback_seen[0]
    assert "Checks already passing: lint." in feedback_seen[0]
    assert "| s3 | tasks/s3.md | — | verified |" in (feature / "tasks.md").read_text(
        encoding="utf-8"
    )


def test_verification_failure_exhausts_retries(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    (feature / "tasks" / "s3.md").write_text(verified_tasks("unit: `false`"), encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, verify_retries=1)

    assert result.status == step_module.StepStatus.FAILED
    assert "verification failed: unit" in result.error
    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["attempts"] == 2
    assert s3["verification"]["status"] == "failed"
    assert "verification failed after 2 dispatch(es): unit" in s3["error"]
    assert [c["member"] for c in dispatch_calls] == [S3, S3]  # lambda never ran
    assert result.output["failed"] == ["s3"]
    assert result.output["verification"] == {"s3": "failed"}
    assert "| s3 | tasks/s3.md | — | failed |" in (feature / "tasks.md").read_text(
        encoding="utf-8"
    )


def test_default_verify_retries_is_zero(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, members, feature = workspace_setup
    (feature / "tasks" / "s3.md").write_text(verified_tasks("unit: `false`"), encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature)

    assert result.status == step_module.StepStatus.FAILED
    assert len(dispatch_calls) == 1


def test_dispatch_failure_skips_verification(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks" / "s3.md").write_text(verified_tasks("unit: `true`"), encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls, fail_repos={S3: 4})

    result = run_step(step_module, central, feature, verify_retries=3)

    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["exit_code"] == 4
    assert s3["verification"]["status"] == "skipped"
    assert len(dispatch_calls) == 1  # retries apply to verification only


def test_skip_completed_is_confirmed_by_verification(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    done = "- [x] T001 implement\n\n## Verification\n\n- unit: `test -f built`\n"
    (feature / "tasks" / "s3.md").write_text(done, encoding="utf-8")
    (feature / "tasks" / "lambda.md").write_text(
        done.replace("built", "never-there"), encoding="utf-8"
    )
    (members["s3"] / "built").write_text("", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, skip_completed=True)

    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["s3"]["status"] == "skipped"
    assert per_repo["s3"]["verification"]["status"] == "verified"
    # Checked-off but failing checks: the agent is dispatched again with feedback.
    assert per_repo["lambda"]["status"] == "failed"
    assert [c["member"] for c in dispatch_calls] == [LAMBDA]
    assert dispatch_calls[0]["args"].endswith("verification/lambda.feedback.md")


def test_sequential_dispatch_timeout(workspace_setup, step_module, monkeypatch, dispatch_calls):
    import subprocess
    import time

    central, members, feature = workspace_setup

    def hang_like_a_streamed_agent(root, _args, kwargs):
        assert kwargs["stream"] is True
        # Streamed dispatches call subprocess.run without a timeout.
        completed = subprocess.run(["sh", "-c", "sleep 30"], cwd=root, check=False)
        return {"exit_code": completed.returncode, "stdout": "", "stderr": ""}

    patch_scripted(monkeypatch, dispatch_calls, {S3: hang_like_a_streamed_agent})

    started = time.monotonic()
    result = run_step(step_module, central, feature, dispatch_timeout=1)
    elapsed = time.monotonic() - started

    assert elapsed < 15
    assert result.status == step_module.StepStatus.FAILED
    assert "s3 (timed out)" in result.error
    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["timed_out"] is True
    assert "dispatch_timeout" in s3["error"]
    events = (feature / "verification" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    started_event, task_event, finished_event, member_event = map(json.loads, events)
    assert (task_event["event"], task_event["task"]) == ("task_done", "T001")
    assert started_event["event"] == "dispatch_started"
    assert finished_event["event"] == "dispatch_finished"
    assert finished_event["exit_code"] is None
    assert finished_event["timed_out"] is True
    assert member_event["event"] == "member_finished"
    assert member_event["status"] == "failed"
    # The watchdog is scoped to the dispatch.
    assert subprocess.run.__name__ == "run"


@pytest.mark.parametrize(
    ("output", "stderr", "expected_stdout"),
    [
        (b"partial stdout \xff", b"partial stderr\n", "partial stdout �"),
        ("partial stdout", "partial stderr\n", "partial stdout"),
    ],
)
def test_captured_dispatch_timeout_logs_partial_output(
    workspace_setup, step_module, monkeypatch, dispatch_calls, output, stderr, expected_stdout
):
    central, _members, feature = workspace_setup

    def timed_out(_root, _args, kwargs):
        assert kwargs["stream"] is False
        raise subprocess.TimeoutExpired("fake-agent", kwargs["timeout"], output=output, stderr=stderr)

    patch_scripted(monkeypatch, dispatch_calls, {S3: timed_out})

    result = run_step(step_module, central, feature, dispatch_timeout=1, max_concurrency=2)

    assert result.status == step_module.StepStatus.FAILED
    s3 = result.output["results"][0]
    assert s3["timed_out"] is True
    log = Path(s3["dispatch_log"]).read_text(encoding="utf-8")
    assert f"=== stdout\n{expected_stdout}\n=== stderr\npartial stderr\n" in log
    assert "dispatch timed out after 1s" in log


def test_verification_command_timeout(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, members, feature = workspace_setup
    (feature / "tasks" / "s3.md").write_text(verified_tasks("slow: `sleep 30`"), encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, dispatch_timeout=1)

    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    check = s3["verification"]["commands"][0]
    assert check["timed_out"] is True
    assert check["status"] == "failed"
    assert s3["status"] == "failed"


@pytest.mark.parametrize("task_body", ["- [ ] T001\n", ""])
def test_ready_false_holds_member_and_dependents(
    task_body, workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    (feature / "tasks" / "s3.md").write_text(f"---\nready: false\n---\n{task_body}", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature)

    assert result.status == step_module.StepStatus.COMPLETED, result.error
    assert dispatch_calls == []
    assert result.output["not_ready"] == ["lambda", "s3"]
    per_repo = {r["repo"]: r for r in result.output["results"]}
    assert per_repo["s3"]["status"] == "not-ready"
    assert "depends on not-ready member(s): s3" in per_repo["lambda"]["reason"]
    assert "pending" in (feature / "tasks.md").read_text(encoding="utf-8")

    check = run_step(step_module, central, feature, dry_run=True)
    assert check.output["waves"] == []
    assert check.output["not_ready"] == ["lambda", "s3"]


def test_ready_false_dispatches_the_rest(tmp_path, step_module, monkeypatch, dispatch_calls):
    central = write_workspace(
        tmp_path,
        members=[{"id": "s3", "path": "repo-s3"}, {"id": "glue", "path": "repo-glue"}],
    )
    make_member(tmp_path, "s3")
    make_member(tmp_path, "glue")
    feature = make_feature(
        central, task_files={"s3": "- [ ] T001\n", "glue": "---\nready: no\n---\n- [ ] T002\n"}
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature)

    assert [c["member"] for c in dispatch_calls] == [S3]
    assert result.output["not_ready"] == ["glue"]
    assert result.output["waves"] == [["s3"]]


def test_contract_check_member_runs_after_producers(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "api", "path": "repo-api"},
            {"id": "web", "path": "repo-web", "depends_on": ["api"]},
            {
                "id": "contract-check",
                "path": "repo-contracts",
                "tasks_file": "tasks/contract-check.md",
                "depends_on": ["api"],
            },
        ],
    )
    make_member(tmp_path, "api")
    make_member(tmp_path, "web")
    contracts_repo = make_member(tmp_path, "contracts", with_specify=False)
    feature = make_feature(central, task_files={"api": "- [ ] T001 api\n", "web": "- [ ] T002 web\n"})
    (feature / "contracts").mkdir()
    (feature / "contracts" / "openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    (feature / "tasks" / "contract-check.md").write_text(
        "# Contract check\n\n## Verification\n\n"
        '- schema-diff: `test -f "$SPECIFY_FEATURE_DIRECTORY/contracts/openapi.yaml"`\n'
        "- api-built: `test -f ../repo-api/built`\n",
        encoding="utf-8",
    )
    order: list[str] = []

    def build_api(root, _args, _kwargs):
        order.append("api")
        (root / "built").write_text("", encoding="utf-8")

    patch_scripted(monkeypatch, dispatch_calls, {"repo-api": build_api})

    result = run_step(step_module, central, feature)

    assert result.status == step_module.StepStatus.COMPLETED, result.error
    waves = result.output["waves"]
    assert waves[0] == ["api"]
    assert "contract-check" in waves[1]
    # Verification-only: no agent dispatch, only the contract commands.
    assert [c["member"] for c in dispatch_calls] == ["repo-api", "repo-web"]
    check = {r["repo"]: r for r in result.output["results"]}["contract-check"]
    assert check["mode"] == "verify-only"
    assert check["status"] == "completed"
    assert check["verification"]["status"] == "verified"
    members = {m["repo"]: m for m in result.output["members"]}
    assert members["contract-check"]["status"] == "ready"  # plain repo is fine
    assert members["contract-check"]["verify_only"] is True
    assert contracts_repo.is_dir()


def test_contract_check_failure_fails_the_run(tmp_path, step_module, monkeypatch, dispatch_calls):
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "api", "path": "repo-api"},
            {
                "id": "contract-check",
                "path": "repo-api",
                "tasks_file": "tasks/contract-check.md",
                "depends_on": ["api"],
            },
        ],
    )
    make_member(tmp_path, "api")
    feature = make_feature(central, task_files={"api": "- [ ] T001 api\n"})
    (feature / "tasks" / "contract-check.md").write_text(
        "## Verification\n\n- consumer-contract: `exit 1`\n", encoding="utf-8"
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature, verify_retries=2)

    assert result.status == step_module.StepStatus.FAILED
    assert result.output["waves"] == [["api"], ["contract-check"]]
    check = {r["repo"]: r for r in result.output["results"]}["contract-check"]
    assert check["verification"]["status"] == "failed"
    assert check["verification"]["runs"] == 1  # no agent to retry
    assert len(dispatch_calls) == 1


def test_update_orchestration_status_preserves_page(step_module, tmp_path):
    verification = step_module.verification
    page = tmp_path / "tasks.md"
    page.write_text(
        "# Page\n\n| Status | Member |\n| --- | --- |\n| pending | `s3` |\n\ntext | s3 | x\n",
        encoding="utf-8",
    )
    assert verification.update_orchestration_status(page, "s3", "dispatched") is True
    assert page.read_text(encoding="utf-8") == (
        "# Page\n\n| Status | Member |\n| --- | --- |\n| dispatched | `s3` |\n\ntext | s3 | x\n"
    )
    assert verification.update_orchestration_status(page, "nope", "failed") is False
    assert verification.update_orchestration_status(tmp_path / "absent.md", "s3", "x") is False


def test_validate_rejects_bad_verify_retries(step_module):
    step = step_module.MultiRepoImplementStep()
    for bad in (-1, "two", True, 1.5):
        errors = step.validate({"id": "implement", "type": "multirepo-implement", "verify_retries": bad})
        assert any("verify_retries" in e for e in errors), bad
    for good in (0, 3, "{{ inputs.verify_retries }}"):
        errors = step.validate({"id": "implement", "type": "multirepo-implement", "verify_retries": good})
        assert not any("verify_retries" in e for e in errors), good


def test_empty_verification_only_member_is_skipped_not_verified(
    tmp_path, step_module, monkeypatch, dispatch_calls
):
    central = write_workspace(
        tmp_path,
        members=[
            {"id": "api", "path": "repo-api"},
            {
                "id": "contract-check",
                "path": "repo-api",
                "tasks_file": "tasks/contract-check.md",
                "depends_on": ["api"],
            },
        ],
    )
    make_member(tmp_path, "api")
    feature = make_feature(central, task_files={"api": "- [ ] T001 api\n"})
    (feature / "tasks" / "contract-check.md").write_text(
        "## Verification\n\n<!-- no automated checks: contract not finalized -->\n",
        encoding="utf-8",
    )
    patch_integration(monkeypatch, dispatch_calls)

    result = run_step(step_module, central, feature)

    assert result.status == step_module.StepStatus.COMPLETED, result.error
    assert [c["member"] for c in dispatch_calls] == ["repo-api"]  # no agent for the check
    check = {r["repo"]: r for r in result.output["results"]}["contract-check"]
    assert check["mode"] == "verify-only"
    assert check["status"] == "skipped"
    assert check["verification"]["status"] == "skipped"
    assert result.output["verification"]["contract-check"] == "skipped"


def test_sequential_timeout_kills_agent_descendants(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    import subprocess
    import time

    central, members, feature = workspace_setup
    late = members["s3"] / "late-write"

    def agent_with_background_child(root, _args, _kwargs):
        # The agent spawns a child that writes after the deadline, then hangs.
        completed = subprocess.run(
            ["sh", "-c", "(sleep 2; : > late-write) & sleep 30"], cwd=root, check=False
        )
        return {"exit_code": completed.returncode, "stdout": "", "stderr": ""}

    patch_scripted(monkeypatch, dispatch_calls, {S3: agent_with_background_child})

    result = run_step(step_module, central, feature, dispatch_timeout=1)

    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["timed_out"] is True
    time.sleep(2.5)
    assert not late.exists()


def make_monitor(step_module, tmp_path, *, emitted=None, **options):
    """A DispatchMonitor over *tmp_path*, recording its events in *emitted*."""
    member = tmp_path / "member"
    member.mkdir(exist_ok=True)
    settings = {
        "integration": "devin", "abort_on_denial": True, "log_path": tmp_path / "dispatch.log",
        "tasks_path": tmp_path / "tasks.md", "member_path": member, "idle_warning": 300,
        "emit": lambda event, **fields: None if emitted is None else emitted.append((event, fields)),
        **options,
    }
    return step_module.dispatch.DispatchMonitor(**settings)


DENIAL = "warning: rejected a tool call that requires confirmation. Running in non-interactive mode."


def test_run_observed_matches_subprocess_run(step_module, tmp_path):
    import subprocess

    def run(command, **kwargs):
        monitor = make_monitor(step_module, tmp_path)
        try:
            return step_module.dispatch.run_observed(["sh", "-c", command], monitor=monitor, **kwargs)
        finally:
            monitor.close()

    completed = run("cat; echo err >&2; exit 3", timeout=10, input="hi", capture_output=True, text=True)
    assert (completed.returncode, completed.stdout, completed.stderr) == (3, "hi", "err\n")
    logged = (tmp_path / "dispatch.log").read_bytes()
    assert b"hi" in logged and b"err\n" in logged
    with pytest.raises(subprocess.CalledProcessError):
        run("exit 1", timeout=10, check=True)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run("echo partial; sleep 30", timeout=0.5, capture_output=True, text=True)
    assert raised.value.output == "partial\n"


def test_streamed_output_is_shown_and_logged_while_the_agent_runs(step_module, tmp_path, capfd):
    log = tmp_path / "dispatch.log"
    monitor = make_monitor(step_module, tmp_path)
    with step_module.dispatch.observed_dispatch(monitor, 10):
        # The second line is only printed if the first one reached the log live.
        completed = step_module.subprocess.run(
            ["sh", "-c", f"echo first; sleep 1; grep -q first '{log}' && echo live >&2"]
        )
    monitor.close()

    assert completed.returncode == 0 and completed.stdout is None
    assert capfd.readouterr() == ("first\n", "live\n")
    assert log.read_text(encoding="utf-8") == "first\nlive\n"


def test_denial_on_stdout_or_mid_line_does_not_abort(step_module, tmp_path):
    emitted: list = []
    monitor = make_monitor(step_module, tmp_path, emitted=emitted)
    with step_module.dispatch.observed_dispatch(monitor, 10):
        completed = step_module.subprocess.run(
            ["sh", "-c", f'echo "{DENIAL}"; echo "the agent quoted: {DENIAL}" >&2'], capture_output=True
        )
    monitor.close()

    assert completed.returncode == 0
    assert not monitor.denied and not monitor.abort.is_set()
    assert emitted == []


def test_monitor_reports_heartbeat_and_idle_once(step_module, tmp_path, monkeypatch):
    monkeypatch.setattr(step_module.dispatch, "HEARTBEAT_SECONDS", 0.3)
    emitted: list = []
    monitor = make_monitor(step_module, tmp_path, emitted=emitted, idle_warning=1)
    with step_module.dispatch.observed_dispatch(monitor, 10):
        step_module.subprocess.run(["sleep", "2.5"])
    monitor.close()

    names = [event for event, _fields in emitted]
    assert names.count("idle") == 1 and names.count("heartbeat") >= 3


def test_file_changes_keep_the_agent_from_being_idle(step_module, tmp_path, monkeypatch):
    monkeypatch.setattr(step_module.dispatch, "HEARTBEAT_SECONDS", 0.3)
    emitted: list = []
    monitor = make_monitor(step_module, tmp_path, emitted=emitted, idle_warning=1)
    with step_module.dispatch.observed_dispatch(monitor, 10):
        step_module.subprocess.run(
            ["sh", "-c", "for i in 1 2 3 4 5 6 7 8; do : > file$i; sleep 0.3; done"],
            cwd=tmp_path / "member",
        )
    monitor.close()

    names = [event for event, _fields in emitted]
    assert "heartbeat" in names and "idle" not in names


def test_monitor_reports_tasks_as_they_are_checked_off(step_module, tmp_path, monkeypatch):
    monkeypatch.setattr(step_module.dispatch, "TASKS_CHECK_SECONDS", 0.1)
    tasks = tmp_path / "tasks.md"
    tasks.write_text("- [x] T000 before\n- [ ] T001 one\n- [ ] T002 two\n", encoding="utf-8")
    emitted: list = []
    seen = tmp_path / "seen"
    monitor = make_monitor(step_module, tmp_path, emitted=emitted)
    record = monitor._emit
    monitor._emit = lambda event, **fields: (record(event, **fields), seen.touch())
    with step_module.dispatch.observed_dispatch(monitor, 10):
        # Exit 0 only if task_done arrived while the process was still running.
        completed = step_module.subprocess.run(
            ["sh", "-c", f"sed -i.bak 's/- \\[ \\] T001/- [x] T001/' '{tasks}'; sleep 1; test -f '{seen}'"]
        )
    monitor.close()

    assert completed.returncode == 0
    assert emitted == [("task_done", {"task": "T001"})]


def test_parallel_threads_are_observed_separately(step_module, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    original = step_module.subprocess.run

    def observed(name):
        folder = tmp_path / name
        folder.mkdir()
        monitor = make_monitor(step_module, folder)
        with step_module.dispatch.observed_dispatch(monitor, 10):
            out = step_module.subprocess.run(
                ["sh", "-c", f"sleep 0.3; echo {name}"], capture_output=True, text=True
            ).stdout
        monitor.close()
        return out, (folder / "dispatch.log").read_text(encoding="utf-8")

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(observed, ["a", "b"]))

    assert results == [("a\n", "a\n"), ("b\n", "b\n")]
    assert step_module.subprocess.run is original


def test_background_process_holding_the_pipes_does_not_block(step_module, tmp_path, monkeypatch):
    import time

    monkeypatch.setattr(step_module.dispatch, "DRAIN_SECONDS", 0.5)
    monitor = make_monitor(step_module, tmp_path)
    started = time.monotonic()
    with step_module.dispatch.observed_dispatch(monitor, 30):
        completed = step_module.subprocess.run(["sh", "-c", "sleep 5 & echo done"])
    monitor.close()

    assert completed.returncode == 0
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("nonblocking", [True, False])
def test_dispatch_returns_even_when_live_output_is_blocked(step_module, tmp_path, monkeypatch, nonblocking):
    dispatch = step_module.dispatch
    monitor = make_monitor(step_module, tmp_path)
    writing = threading.Event()
    release = threading.Event()

    def blocked_write(_fd, data):
        writing.set()
        release.wait()
        return len(data)

    monkeypatch.setattr(dispatch, "os", SimpleNamespace(
        name="posix" if nonblocking else "other", set_blocking=os.set_blocking, write=blocked_write,
    ))
    monkeypatch.setattr(dispatch, "DRAIN_SECONDS", 0.5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        try:
            result = pool.submit(
                dispatch.run_observed, ["sh", "-c", "echo live"],
                monitor=monitor, timeout=10, stderr=subprocess.DEVNULL,
            )
            assert writing.wait(3)
            assert result.result(timeout=3).returncode == 0
        finally:
            release.set()
            monitor.close()


@pytest.mark.parametrize("capture_output", [False, True])
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_background_output_after_dispatch_is_discarded(
    step_module, tmp_path, monkeypatch, capfd, capture_output
):
    monkeypatch.setattr(step_module.dispatch, "DRAIN_SECONDS", 0.5)
    readers: list[threading.Thread] = []
    pump = step_module.dispatch._pump

    def record_pump(*args):
        readers.append(threading.current_thread())
        pump(*args)

    monkeypatch.setattr(step_module.dispatch, "_pump", record_pump)
    writer = r"""
import os
import time
from pathlib import Path

for _ in range(500):
    if Path("release").exists():
        break
    time.sleep(0.01)
else:
    raise SystemExit(1)

for fd in (1, 2):
    try:
        os.write(fd, b"late\n")
    except BrokenPipeError:
        pass
Path("finished").touch()
"""
    monitor = make_monitor(step_module, tmp_path)
    try:
        with step_module.dispatch.observed_dispatch(monitor, 10):
            completed = step_module.subprocess.run(
                ["sh", "-c", '"$@" & printf "early-out\\n"; printf "early-err\\n" >&2',
                 "sh", sys.executable, "-c", writer],
                cwd=tmp_path, capture_output=capture_output, text=True,
            )
        (tmp_path / "release").touch()
        finished = tmp_path / "finished"
        deadline = time.monotonic() + 3
        while not finished.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert finished.exists()
        for reader in readers:
            reader.join(1)
            assert not reader.is_alive()

        assert completed.returncode == 0
        if capture_output:
            assert (completed.stdout, completed.stderr) == ("early-out\n", "early-err\n")
            assert capfd.readouterr() == ("", "")
        else:
            assert capfd.readouterr() == ("early-out\n", "early-err\n")
        assert sorted((tmp_path / "dispatch.log").read_text(encoding="utf-8").splitlines()) == [
            "early-err", "early-out",
        ]
    finally:
        monitor.close()


def test_watchdog_keeps_agent_in_orchestrator_process_group(step_module, tmp_path):
    import os

    with step_module.dispatch.observed_dispatch(make_monitor(step_module, tmp_path), 10):
        step_module.subprocess.run(
            ["sh", "-c", "ps -o pgid= -p $$ > pgid"], cwd=tmp_path
        )
    assert int((tmp_path / "pgid").read_text()) == os.getpgrp()


def test_watchdog_kills_descendants_in_another_session(step_module, tmp_path):
    import subprocess
    import sys
    import time

    # The agent's child moves to its own session (out of the agent's process
    # group) and writes after the deadline; the tree walk still reaches it.
    spawn_detached = (
        "import subprocess; subprocess.Popen("
        "['sh', '-c', 'sleep 2; : > late-write'], start_new_session=True)"
        ".wait()"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        with step_module.dispatch.observed_dispatch(make_monitor(step_module, tmp_path), 1):
            step_module.subprocess.run(
                ["sh", "-c", f'"{sys.executable}" -c "{spawn_detached}"; sleep 30'],
                cwd=tmp_path,
            )
    time.sleep(2.5)
    assert not (tmp_path / "late-write").exists()


@pytest.mark.parametrize("max_concurrency", [1, 2])
@pytest.mark.parametrize("mode", ["fail", "warn"])
def test_permission_denial(
    mode, max_concurrency, workspace_setup, step_module, monkeypatch, dispatch_calls
):
    import subprocess
    import time

    central, members, feature = workspace_setup
    monkeypatch.setitem(step_module.dispatch.PERMISSION_DENIALS, "fake", (DENIAL[:30], "--grant"))
    hang = "sleep 30" if mode == "fail" else "sleep 0.5"

    def denied_agent(root, _args, kwargs):
        completed = subprocess.run(
            ["sh", "-c", f"(sleep 2; : > late-write) & echo '{DENIAL}' >&2; {hang}"],
            cwd=root, capture_output=not kwargs["stream"], text=True, timeout=kwargs["timeout"], check=False,
        )
        return {"exit_code": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}

    patch_scripted(monkeypatch, dispatch_calls, {S3: denied_agent})

    started = time.monotonic()
    result = run_step(
        step_module, central, feature, repos=["s3", "glue"], verify_retries=2,
        max_concurrency=max_concurrency, on_permission_denied=mode,
    )

    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    events = [
        json.loads(line)
        for line in (feature / "verification" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    names = [event["event"] for event in events if event["member"] == "s3"]
    log = Path(s3["dispatch_log"]).read_text(encoding="utf-8")
    assert log.count(DENIAL) == 1
    if mode == "warn":
        assert result.status == step_module.StepStatus.COMPLETED, result.error
        assert "permission_denied" in names and "blocked" not in s3
        return
    assert time.monotonic() - started < 15
    assert result.status == step_module.StepStatus.FAILED
    assert "s3 (blocked by permissions)" in result.error
    assert s3["blocked"] is True and s3["exit_code"] is None and s3["attempts"] == 1
    assert 'SPECKIT_INTEGRATION_FAKE_EXTRA_ARGS="--grant"' in s3["error"]
    assert "blocked by permissions" in log
    assert names == ["dispatch_started", "blocked", "task_done", "dispatch_finished", "member_finished"]
    finished = next(e for e in events if e["event"] == "dispatch_finished" and e["member"] == "s3")
    assert finished["blocked"] is True
    time.sleep(2.5)
    assert not (members["s3"] / "late-write").exists()


def test_open_tasks_without_verification_are_incomplete(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    """Exit 0 with nothing done is not a completed member."""
    central, members, feature = workspace_setup
    (feature / "tasks" / "s3.md").write_text("- [ ] T001 implement\n", encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls, leave_open={S3})

    result = run_step(step_module, central, feature, verify_retries=2)

    assert result.status == step_module.StepStatus.FAILED
    assert "s3 (1 task(s) still open)" in result.error
    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert (s3["status"], s3["attempts"], s3["verification"]["status"]) == ("failed", 1, "incomplete")
    assert "1 task(s) are still open after 1 dispatch(es): T001" in s3["error"]


def test_passing_checks_with_open_tasks_are_incomplete(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    """Exit codes alone do not make a member verified while tasks stay open."""
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    (feature / "tasks" / "s3.md").write_text(verified_tasks("test: `true`"), encoding="utf-8")
    patch_integration(monkeypatch, dispatch_calls, leave_open={S3})

    result = run_step(step_module, central, feature, verify_retries=1)

    assert result.status == step_module.StepStatus.FAILED
    assert "s3 (1 task(s) still open)" in result.error
    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["attempts"] == 2
    assert s3["verification"]["status"] == "incomplete"
    assert s3["verification"]["open_tasks"] == ["T001"]
    assert "checks passed but 1 task(s) are still open after 2 dispatch(es): T001" in s3["error"]
    feedback = (feature / "verification" / "s3.feedback.md").read_text(encoding="utf-8")
    assert "Open tasks — 1 still unchecked" in feedback and "T001" in feedback
    assert "All checks passed, but tasks remain open" in feedback
    assert "and some failed" not in feedback
    assert dispatch_calls[1]["args"].endswith("s3.feedback.md")
    assert result.output["verification"] == {"s3": "incomplete"}
    assert "incomplete: s3" in result.output["verification_summary"]
    assert "| s3 | tasks/s3.md | — | incomplete |" in (feature / "tasks.md").read_text(
        encoding="utf-8"
    )


def test_checkboxes_in_examples_are_not_tasks(step_module, tmp_path):
    tasks = tmp_path / "s3.md"
    tasks.write_text(
        "- [X] T001 implement\n"
        "<!-- - [ ] T900 template example -->\n"
        "```markdown\n- [ ] T901 fenced example\n```\n",
        encoding="utf-8",
    )
    step = step_module.MultiRepoImplementStep
    assert step._open_tasks(tasks) == []
    assert step._tasks_completed(tasks) is True
    tasks.write_text(tasks.read_text(encoding="utf-8") + "- [ ] T002 real\n", encoding="utf-8")
    assert step._open_tasks(tasks) == ["T002"]
    assert step._tasks_completed(tasks) is False


def test_mixed_width_fences_do_not_hide_tasks(step_module, tmp_path):
    """A ```` block closes only on a ```` line, not on the next ``` fence."""
    tasks = tmp_path / "s3.md"
    tasks.write_text(
        "````markdown\n```bash\n- [ ] T900 nested example\n```\n````\n"
        "- [ ] T010 real\n"
        "```bash\nnpm test\n```\n",
        encoding="utf-8",
    )
    step = step_module.MultiRepoImplementStep
    assert step._open_tasks(tasks) == ["T010"]


def test_unclosed_fence_keeps_tasks(step_module, tmp_path):
    tasks = tmp_path / "s3.md"
    tasks.write_text("```bash\n- [ ] T011 after an unclosed fence\n", encoding="utf-8")
    assert step_module.MultiRepoImplementStep._open_tasks(tasks) == ["T011"]


def test_indented_fence_does_not_close_block(step_module, tmp_path):
    """A longer fence indented 4+ spaces is content, not a closing fence."""
    tasks = tmp_path / "s3.md"
    tasks.write_text(
        "```\nexample:\n    ````\n- [ ] T900 still inside\n```\n- [ ] T001 real\n",
        encoding="utf-8",
    )
    assert step_module.MultiRepoImplementStep._open_tasks(tasks) == ["T001"]


def test_inline_code_span_is_not_a_fence(step_module, tmp_path):
    """A line starting with an inline ```code``` span opens no block."""
    tasks = tmp_path / "s3.md"
    tasks.write_text(
        "``` `cmd` ``` renders inline.\n- [ ] T001 real\n"
        "````\n- [ ] T900 example\n````\n- [ ] T002 real\n",
        encoding="utf-8",
    )
    assert step_module.MultiRepoImplementStep._open_tasks(tasks) == ["T001", "T002"]


def test_open_tasks_closed_on_retry_are_verified(
    workspace_setup, step_module, monkeypatch, dispatch_calls
):
    central, members, feature = workspace_setup
    (feature / "tasks.md").write_text(ORCHESTRATION_PAGE, encoding="utf-8")
    tasks = feature / "tasks" / "s3.md"
    tasks.write_text(verified_tasks("test: `true`"), encoding="utf-8")

    def close_on_retry(_root, args, _kwargs):
        if args.endswith("feedback.md"):
            tasks.write_text(tasks.read_text(encoding="utf-8").replace("- [ ]", "- [X]"), encoding="utf-8")

    patch_scripted(monkeypatch, dispatch_calls, {S3: close_on_retry}, leave_open={S3})

    result = run_step(step_module, central, feature, verify_retries=1)

    s3 = {r["repo"]: r for r in result.output["results"]}["s3"]
    assert result.status == step_module.StepStatus.COMPLETED, result.error
    assert s3["status"] == "completed"
    assert s3["verification"]["status"] == "verified"
    assert s3["attempts"] == 2
    assert "| s3 | tasks/s3.md | — | verified |" in (feature / "tasks.md").read_text(
        encoding="utf-8"
    )


# -- strict settings: an unparseable value fails the step, never a silent default


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("dry_run", "ture", "'dry_run' must be true or false, got 'ture'"),
        ("bootstrap", "y", "'bootstrap' must be true or false, got 'y'"),
        ("stop_on_failure", "nope", "'stop_on_failure' must be true or false, got 'nope'"),
        ("missing", "skpi", "'missing' must be 'error' or 'skip', got 'skpi'"),
        ("dispatch_timeout", "abc", "'dispatch_timeout' must be a positive integer, got 'abc'"),
        ("dispatch_timeout", "0", "'dispatch_timeout' must be a positive integer, got '0'"),
        ("max_concurrency", "-2", "'max_concurrency' must be a positive integer, got '-2'"),
        ("verify_retries", "-1", "'verify_retries' must be a non-negative integer, got '-1'"),
        ("repos", 5, "'repos' must be a list of member ids, got 5"),
    ],
)
def test_unparseable_expression_setting_fails_before_any_dispatch(
    workspace_setup, step_module, monkeypatch, dispatch_calls, field, value, message
):
    central, _members, feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {"id": "implement", "type": "multirepo-implement", "feature": str(feature), field: "{{ inputs.value }}"},
        make_context(step_module, central, inputs={"value": value}),
    )

    assert result.status == step_module.StepStatus.FAILED
    assert message in (result.error or "")
    assert "{{ inputs.value }}" in (result.error or "")
    assert dispatch_calls == []


def test_unparseable_settings_are_all_reported(workspace_setup, step_module, monkeypatch, dispatch_calls):
    central, _members, feature = workspace_setup
    patch_integration(monkeypatch, dispatch_calls)

    result = step_module.MultiRepoImplementStep().execute(
        {
            "id": "implement",
            "type": "multirepo-implement",
            "feature": str(feature),
            "dry_run": "{{ inputs.dry_run }}",
            "missing": "{{ inputs.missing }}",
        },
        make_context(step_module, central, inputs={"dry_run": "ture", "missing": "skpi"}),
    )

    assert "'dry_run'" in (result.error or "") and "'missing'" in (result.error or "")
    assert dispatch_calls == []


@pytest.mark.parametrize("inputs", [{}, {"value": ""}, {"value": "  "}])
def test_unset_or_blank_expression_settings_use_defaults(step_module, inputs):
    fields = (
        "feature", "repos", "command", "model", "max_concurrency", "dispatch_timeout", "verify_retries",
        "skip_completed", "persist_feature", "stop_on_failure", "dry_run", "bootstrap", "missing",
        "dispatch", "phase", "through_wave", "on_permission_denied", "idle_warning",
    )
    settings = step_module.MultiRepoImplementStep._resolve_settings(
        {field: "{{ inputs.value }}" for field in fields},
        step_module.StepContext(inputs=inputs),
    )
    assert settings == {
        "feature": None,
        "repos": None,
        "command": step_module.settings.DEFAULT_COMMAND,
        "model": None,
        "max_concurrency": 1,
        "dispatch_timeout": 3600,
        "on_permission_denied": "fail",
        "idle_warning": 300,
        "verify_retries": 0,
        "skip_completed": True,
        "persist_feature": False,
        "stop_on_failure": True,
        "dry_run": False,
        "bootstrap": False,
        "missing": "error",
        "dispatch": "cli",
        "phase": "all",
        "through_wave": None,
    }


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("dry_run", "true", True),
        ("dry_run", " TRUE ", True),
        ("dry_run", "yes", True),
        ("dry_run", "1", True),
        ("dry_run", "false", False),
        ("dry_run", "no", False),
        ("dry_run", "0", False),
        ("dry_run", True, True),
        ("missing", " Skip ", "skip"),
        ("dispatch_timeout", " 90 ", 90),
        ("dispatch_timeout", 90, 90),
        ("verify_retries", "0", 0),
        ("repos", "s3, lambda", ["s3", "lambda"]),
        ("repos", ["s3", " lambda "], ["s3", "lambda"]),
    ],
)
def test_expression_settings_accept_documented_spellings(step_module, field, value, expected):
    settings = step_module.MultiRepoImplementStep._resolve_settings(
        {field: "{{ inputs.value }}"}, step_module.StepContext(inputs={"value": value})
    )
    assert settings[field] == expected


def test_validate_rejects_unparseable_literal_settings(step_module):
    errors = step_module.MultiRepoImplementStep().validate(
        {"id": "i", "type": "multirepo-implement", "dry_run": "ture", "dispatch_timeout": "soon", "missing": "Skip"}
    )
    assert any("'dry_run' must be true or false, got 'ture'" in e for e in errors)
    assert any("'dispatch_timeout' must be a positive integer, got 'soon'" in e for e in errors)
    assert not any("'missing'" in e for e in errors)
