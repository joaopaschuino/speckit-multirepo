"""End-to-end test: install the step + workflow via the real CLI and run.

Covers the full chain the extension promises: ``specify workflow step add
--dev``, ``specify workflow add --dev``, ``workflow run`` with gate verdicts
pre-approved via inputs, headless member dispatch through a fake agent
executable (SPECKIT_INTEGRATION_CLAUDE_EXECUTABLE), dependency-wave ordering,
feature-axis propagation into the agent process, and ``workflow resume``
after a member failure.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from conftest import PACKAGE_ROOT, make_member, write_workspace

pytest.importorskip("specify_cli")

RUN_ID = "mre2e1"


@pytest.fixture()
def fake_agent(tmp_path, monkeypatch):
    """A shell-script stand-in for the claude CLI.

    Appends one record per invocation to $FAKE_AGENT_LOG and exits 1 when a
    ``fail-agent`` sentinel file exists in the working directory. With a
    ``fix-on-feedback`` sentinel, a retry dispatch (verification feedback
    file among the args) creates ``fixed``. A successful run checks off the
    tasks of the dispatched task file, unless a ``leave-open`` sentinel
    exists; ``hang-agent`` makes it start a
    background child that writes ``late-write`` after 4s, then hang.
    """
    log = tmp_path / "agent-log.jsonl"
    script = PACKAGE_ROOT / "tests" / "fixtures" / "fake-agent.sh"
    monkeypatch.setenv("SPECKIT_INTEGRATION_CLAUDE_EXECUTABLE", str(script))
    monkeypatch.setenv("FAKE_AGENT_LOG", str(log))
    return log


@pytest.fixture()
def central(tmp_path, fake_agent, monkeypatch):
    from conftest import make_feature

    root = write_workspace(
        tmp_path,
        members=[
            {"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"},
            {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
        ],
    )
    constitutions = root / "constitutions"
    constitutions.mkdir()
    (constitutions / "s3.md").write_text("# s3 type rules\n", encoding="utf-8")
    make_member(tmp_path, "s3", with_specify=True)
    lambda_repo = make_member(tmp_path, "lambda", with_specify=True)
    # Members use the claude integration key; the executable is overridden
    # per test via the environment.
    for member_id in ("s3", "lambda"):
        member = tmp_path / f"repo-{member_id}"
        set_up_claude_member(member)
    feature = make_feature(
        root,
        task_files={"s3": "- [ ] s3 task\n", "lambda": "- [ ] lambda task\n"},
    )
    monkeypatch.setenv("SPECKIT_WORKFLOW_RUN_ID", RUN_ID)
    monkeypatch.chdir(root)
    return root, feature, lambda_repo


def set_up_claude_member(member: Path, *, install_command: bool = True) -> None:
    specify = member / ".specify"
    specify.mkdir(parents=True, exist_ok=True)
    (specify / "integration.json").write_text(json.dumps({"integration": "claude"}), encoding="utf-8")
    if install_command:
        install_claude_command(member)


def install_claude_command(root: Path) -> None:
    skill = root / ".claude" / "skills" / "speckit-multirepo-implement"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Implement\n", encoding="utf-8")


def invoke_specify(argv):
    from typer.testing import CliRunner

    from specify_cli import app

    return CliRunner().invoke(app, argv, catch_exceptions=True)


def read_agent_log(log: Path) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for block in log.read_text(encoding="utf-8").split("---\n"):
        if not block.strip():
            continue
        records.append(dict(line.split("=", 1) for line in block.strip().splitlines()))
    return records


def read_run_state(central: Path, run_id: str = RUN_ID) -> dict:
    state_path = central / ".specify" / "workflows" / "runs" / run_id / "state.json"
    return json.loads(state_path.read_text(encoding="utf-8"))


def install_components():
    """Install the step and the workflows through the real CLI."""
    result = invoke_specify(
        ["workflow", "step", "add", "multirepo-implement", "--dev", str(PACKAGE_ROOT / "step" / "multirepo_implement")]
    )
    assert result.exit_code == 0, result.output
    for name in ("multirepo", "multirepo-check", "multirepo-bootstrap"):
        result = invoke_specify(
            ["workflow", "add", str(PACKAGE_ROOT / "workflow" / name), "--dev"]
        )
        assert result.exit_code == 0, result.output


def test_install_run_and_resume(central):
    root, feature, lambda_repo = central

    # -- install the components through the real CLI -----------------------
    install_components()

    # -- first run: lambda fails (sentinel), run fails ---------------------
    (lambda_repo / "fail-agent").write_text("", encoding="utf-8")
    result = invoke_specify(
        [
            "workflow", "run", "multirepo",
            "-i", "confirm=approve",
            "-i", "review=approve",
            "-i", f"feature={feature.relative_to(root).as_posix()}",
        ]
    )
    assert result.exit_code == 1, result.output  # failed run exits non-zero

    log = read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))
    assert len(log) == 2
    # s3 carries its governance bundle (all constitution layers assembled by
    # the orchestrator); lambda gets its own bundle too (uniform protocol).
    assert "tasks/s3.md" in log[0]["args"]
    assert "governance/s3.md" in log[0]["args"]
    assert "governance/lambda.md" in log[1]["args"]
    assert "# s3 type rules" in (feature / "governance" / "s3.md").read_text(encoding="utf-8")
    s3_call = log[0]
    assert s3_call["cwd"] == str(root / "repo-s3")
    # claude is a skills integration: the extension command's native
    # invocation form is the hyphenated /speckit-multirepo-implement.
    assert "/speckit-multirepo-implement" in s3_call["args"]
    assert "tasks/s3.md" in s3_call["args"]
    assert s3_call["feature"] == str(feature)
    assert s3_call["no_persist"] == "1"

    state = read_run_state(root)
    assert state["status"] == "failed"
    implement = state["step_results"]["implement"]
    assert implement["status"] == "failed"
    per_repo = {r["repo"]: r for r in implement["output"]["results"]}
    assert per_repo["s3"]["status"] == "completed"
    assert per_repo["lambda"]["status"] == "failed"
    assert implement["output"]["waves"] == [["s3"], ["lambda"]]
    html_path = feature / "verification" / "report.html"
    assert implement["output"]["verification_report_html"] == str(html_path)
    html = html_path.read_text(encoding="utf-8")
    assert "Implementation: <span class=\"badge fail\">failed</span>" in html
    assert "<h3>lambda</h3>" in html

    # -- resume after fixing the member: run completes ---------------------
    (lambda_repo / "fail-agent").unlink()
    result = invoke_specify(["workflow", "resume", RUN_ID])
    assert result.exit_code == 0, result.output

    state = read_run_state(root)
    assert state["status"] == "completed"
    implement = state["step_results"]["implement"]
    per_repo = {r["repo"]: r for r in implement["output"]["results"]}
    assert {r: per_repo[r]["status"] for r in per_repo} == {"s3": "skipped", "lambda": "completed"}
    assert implement["output"]["verification_report_html"] == str(html_path)
    html = html_path.read_text(encoding="utf-8")
    assert "Implementation: <span class=\"badge ok\">completed</span>" in html
    assert "Nothing requires attention." in html
    assert f"specify workflow status {RUN_ID}" in html
    # s3 is checked off, so the resumed run dispatched only lambda.
    log = read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))
    assert len(log) == 3
    assert "governance/lambda.md" in log[2]["args"]


def test_multirepo_check_reports_without_dispatch(central):
    """The check workflow reports readiness and waves, dispatching nothing."""
    root, feature, _lambda_repo = central
    install_components()

    result = invoke_specify(
        ["workflow", "run", "multirepo-check", "-i", f"feature={feature.relative_to(root).as_posix()}"]
    )
    assert result.exit_code == 0, result.output

    # No agent was executed.
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()

    state = read_run_state(root)
    assert state["status"] == "completed"
    check = state["step_results"]["check"]
    assert check["status"] == "completed"
    output = check["output"]
    assert output["dry_run"] is True
    assert output["waves"] == [["s3"], ["lambda"]]
    assert output["results"] == []
    members = {m["repo"]: m for m in output["members"]}
    assert members["s3"]["status"] == "ready"
    assert members["s3"]["participant"] is True
    assert members["s3"]["integration"] == "claude"
    assert members["s3"]["constitution"].endswith("constitutions/s3.md")
    assert members["lambda"]["status"] == "ready"


def test_command_missing_is_reported_and_blocks_dispatch(central, fake_agent, monkeypatch):
    root, feature, lambda_repo = central
    install_components()
    (lambda_repo / ".claude" / "skills" / "speckit-multirepo-implement" / "SKILL.md").unlink()

    result = invoke_specify(
        ["workflow", "run", "multirepo-check", "-i", f"feature={feature.relative_to(root).as_posix()}"]
    )
    assert result.exit_code == 0, result.output
    output = read_run_state(root)["step_results"]["check"]["output"]
    members = {member["repo"]: member for member in output["members"]}
    assert members["s3"]["status"] == "ready"
    assert members["lambda"]["status"] == "command-missing"
    reason = members["lambda"]["reason"]
    assert "speckit.multirepo.implement" in reason
    assert "specify extension add multirepo" in reason
    assert output["waves"] == [["s3"]]
    assert output["missing"] == []
    assert not fake_agent.exists()

    run_id = f"{RUN_ID}-implement"
    monkeypatch.setenv("SPECKIT_WORKFLOW_RUN_ID", run_id)
    result = run_multirepo(root, feature, "missing=skip")
    assert result.exit_code == 1, result.output
    assert not fake_agent.exists()
    state = read_run_state(root, run_id)
    implement = state["step_results"]["implement"]
    assert implement["status"] == "failed"
    assert f"lambda: {reason}" in implement["error"]


def test_mistyped_dry_run_input_fails_without_dispatch(central):
    """A typo in a workflow input never falls back to a real dispatch."""
    root, feature, _lambda_repo = central
    install_components()

    result = invoke_specify(
        [
            "workflow", "run", "multirepo",
            "-i", "confirm=approve",
            "-i", "review=approve",
            "-i", "dry_run=ture",
            "-i", f"feature={feature.relative_to(root).as_posix()}",
        ]
    )
    # No agent was executed.
    agent_log = Path(os.environ["FAKE_AGENT_LOG"])
    assert not agent_log.exists(), agent_log.read_text(encoding="utf-8")
    assert result.exit_code != 0, result.output

    state = read_run_state(root)
    implement = state["step_results"]["implement"]
    assert implement["status"] == "failed"
    assert "'dry_run' must be true or false, got 'ture'" in implement["error"]
    assert "{{ inputs.dry_run }}" in implement["error"]


def test_missing_skip_dispatches_ready_members(central):
    """missing=skip through the real workflow: uncloned member recorded, rest dispatched."""
    root, feature, lambda_repo = central
    install_components()

    # Make the lambda member locally absent: hide its Spec Kit scaffolding.
    (lambda_repo / ".specify").rename(lambda_repo / ".specify-bak")

    result = invoke_specify(
        [
            "workflow", "run", "multirepo",
            "-i", "confirm=approve",
            "-i", "review=approve",
            "-i", f"feature={feature.relative_to(root).as_posix()}",
            "-i", "missing=skip",
        ]
    )
    assert result.exit_code == 0, result.output  # run completes with skips

    log = read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))
    # s3 dispatched (its tasks file and governance bundle are among the
    # args), lambda skipped as missing.
    tasks_args = [[t for t in r["args"].split(" ") if t.startswith("tasks/")] for r in log]
    assert tasks_args == [["tasks/s3.md"]]

    state = read_run_state(root)
    assert state["status"] == "completed"
    implement = state["step_results"]["implement"]
    assert implement["status"] == "completed"
    output = implement["output"]
    assert output["waves"] == [["s3"]]
    assert output["missing"] == ["lambda"]
    assert output["failed"] == []
    per_repo = {r["repo"]: r for r in output["results"]}
    assert per_repo["s3"]["status"] == "completed"
    assert per_repo["lambda"]["status"] == "missing"
    assert "not a Spec Kit project" in per_repo["lambda"]["reason"]


def test_extension_installs_and_registers_commands(tmp_path, fake_agent, monkeypatch):
    """The extension manifest validates and its commands reach the member.

    Members are claude (skills) projects, so the extension commands register
    as .claude/skills/speckit-multirepo-<name> — the exact invocation the
    orchestrator step dispatches. The member is bootstrapped with the real
    ``specify init`` because command registration needs the integration's
    installed artifacts.
    """
    member = tmp_path / "repo-lambda"
    member.mkdir()
    monkeypatch.chdir(member)
    result = invoke_specify(
        ["init", "--here", "--integration", "claude", "--script", "sh", "--ignore-agent-tools", "--force"]
    )
    assert result.exit_code == 0, result.output

    result = invoke_specify(
        ["extension", "add", str(PACKAGE_ROOT), "--dev"]
    )
    assert result.exit_code == 0, result.output

    assert (member / ".specify" / "extensions" / "multirepo" / "extension.yml").is_file()
    installed_readme = member / ".specify" / "extensions" / "multirepo" / "README.md"
    assert "### Who runs what, where" in installed_readme.read_text(encoding="utf-8")
    skills = member / ".claude" / "skills"
    assert (skills / "speckit-multirepo-implement").exists()
    worker_prompt = (skills / "speckit-multirepo-implement" / "SKILL.md").read_text(encoding="utf-8")
    assert "## Direct execution (headless mode)" in worker_prompt
    assert (skills / "speckit-multirepo-tasks").exists()
    assert (skills / "speckit-multirepo-help").exists()
    assert (skills / "speckit-multirepo-domain").exists()
    assert (skills / "speckit-multirepo-reverse").exists()
    assert (skills / "speckit-multirepo-orchestrate").exists()
    assert not list(skills.glob("speckit-multi-repo-*"))
    hooks = (member / ".specify" / "extensions.yml").read_text(encoding="utf-8")
    assert "after_tasks" in hooks
    assert "speckit.multirepo.tasks" in hooks


def run_multirepo(root, feature, *extra):
    argv = [
        "workflow", "run", "multirepo",
        "-i", "confirm=approve",
        "-i", "review=approve",
        "-i", f"feature={feature.relative_to(root).as_posix()}",
    ]
    for item in extra:
        argv.extend(["-i", item])
    return invoke_specify(argv)


def test_verification_retry_status_and_review_gate(central):
    """Failed checks re-dispatch with feedback; Status column and gate follow."""
    root, feature, lambda_repo = central
    install_components()
    (feature / "tasks.md").write_text(
        "# Orchestration page\n\n"
        "| Member | Task file | Depends on | Status |\n"
        "|--------|-----------|------------|--------|\n"
        "| s3 | tasks/s3.md | — | pending |\n"
        "| lambda | tasks/lambda.md | s3 | pending |\n",
        encoding="utf-8",
    )
    (feature / "tasks" / "s3.md").write_text(
        "- [ ] s3 task\n\n## Verification\n\n- lint: `true` → exit 0\n", encoding="utf-8"
    )
    (feature / "tasks" / "lambda.md").write_text(
        "- [ ] lambda task\n\n## Verification\n\n"
        '- test: `test -f fixed && test "$SPECIFY_FEATURE_DIRECTORY" = "'
        + str(feature)
        + '"` → exit 0\n',
        encoding="utf-8",
    )
    (lambda_repo / "fix-on-feedback").write_text("", encoding="utf-8")

    result = run_multirepo(root, feature, "verify_retries=1")
    assert result.exit_code == 0, result.output

    log = read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))
    assert [r["cwd"] for r in log] == [
        str(root / "repo-s3"),
        str(lambda_repo),
        str(lambda_repo),
    ]
    assert "lambda.feedback.md" in log[2]["args"]
    assert "lambda.feedback.md" not in log[1]["args"]

    state = read_run_state(root)
    assert state["status"] == "completed"
    output = state["step_results"]["implement"]["output"]
    per_repo = {r["repo"]: r for r in output["results"]}
    assert per_repo["s3"]["verification"]["status"] == "verified"
    assert per_repo["lambda"]["verification"]["status"] == "verified"
    assert per_repo["lambda"]["attempts"] == 2
    assert output["verification"] == {"s3": "verified", "lambda": "verified"}

    page = (feature / "tasks.md").read_text(encoding="utf-8")
    assert "| s3 | tasks/s3.md | — | verified |" in page
    assert "| lambda | tasks/lambda.md | s3 | verified |" in page

    review = state["step_results"]["review"]["output"]
    assert "verified: s3, lambda" in review["message"]
    assert review["show_file"] == str(feature / "verification" / "report.md")
    assert "| lambda | completed | verified | 2 | — |" in (
        feature / "verification" / "report.md"
    ).read_text(encoding="utf-8")
    html_path = feature / "verification" / "report.html"
    assert output["verification_report_html"] == str(html_path)
    assert "2/2 members verified" in html_path.read_text(encoding="utf-8")


def test_verification_failure_fails_run_without_retries(central):
    root, feature, _lambda_repo = central
    install_components()
    (feature / "tasks" / "s3.md").write_text(
        "- [ ] s3 task\n\n## Verification\n\n- test: `exit 1`\n"
        "- context: `printf '%s\\n' 'setup banner' 'FAIL <script>&' 'error: \"bad\"'; exit 1`\n",
        encoding="utf-8",
    )

    result = run_multirepo(root, feature)
    assert result.exit_code == 1, result.output

    assert len(read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))) == 1  # default: no retry
    implement = read_run_state(root)["step_results"]["implement"]
    assert implement["status"] == "failed"
    s3 = {r["repo"]: r for r in implement["output"]["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["verification"]["status"] == "failed"
    assert (feature / "verification" / "s3.log").is_file()
    html = (feature / "verification" / "report.html").read_text(encoding="utf-8")
    assert "expected exit 0 · got 1" in html
    assert '<pre>FAIL &lt;script&gt;&amp;\nerror: &quot;bad&quot;</pre>' in html
    assert "setup banner" not in html
    assert "verification/s3.feedback.md" in html


@pytest.mark.parametrize(
    ("checkbox", "expected_status", "expected_page_status"),
    [("x", "failed", "failed"), (" ", "incomplete", "incomplete")],
)
def test_external_dispatch_verifies_once_and_stops_before_dependents(
    central, checkbox, expected_status, expected_page_status
):
    root, feature, lambda_repo = central
    install_components()
    s3_repo = root / "repo-s3"
    for repo in (s3_repo, lambda_repo):
        (repo / ".specify" / "integration.json").unlink()
    page = feature / "tasks.md"
    page.write_text(
        "| Member | Task file | Status |\n"
        "|--------|-----------|--------|\n"
        "| s3 | tasks/s3.md | dispatched |\n"
        "| lambda | tasks/lambda.md | pending |\n",
        encoding="utf-8",
    )
    command = "echo checked >> checks; " + ("false" if checkbox == "x" else "true")
    (feature / "tasks" / "s3.md").write_text(
        f"- [{checkbox}] implement s3\n\n## Verification\n\n- test: `{command}`\n",
        encoding="utf-8",
    )
    (feature / "tasks" / "lambda.md").write_text(
        "- [x] implement lambda\n\n## Verification\n\n- test: `touch checked`\n",
        encoding="utf-8",
    )

    result = run_multirepo(root, feature, "dispatch=external", "verify_retries=2")
    assert result.exit_code == 1, result.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["waves"] == [["s3"], ["lambda"]]
    assert output["stopped_after_wave"] == 0
    s3, = output["results"]
    assert s3["dispatch"] == "external"
    assert s3["attempts"] == 1
    assert s3["exit_code"] == 0
    assert s3["verification"]["status"] == expected_status
    assert s3["verification"]["runs"] == 1
    assert (s3_repo / "checks").read_text(encoding="utf-8") == "checked\n"
    assert not (lambda_repo / "checked").exists()
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()
    assert f"| s3 | tasks/s3.md | {expected_page_status} |" in page.read_text(encoding="utf-8")
    assert "| lambda | tasks/lambda.md | pending |" in page.read_text(encoding="utf-8")
    assert Path(s3["governance"]).is_file()
    verification_dir = feature / "verification"
    assert (verification_dir / "s3.log").is_file()
    assert (verification_dir / "s3.feedback.md").is_file()
    assert f"| s3 | failed | {expected_status} | 1 |" in (
        verification_dir / "report.md"
    ).read_text(encoding="utf-8")


def test_external_bundle_preview_and_wave_scoped_verification(central):
    root, feature, lambda_repo = central
    s3_repo = root / "repo-s3"
    (s3_repo / ".specify" / "integration.json").unlink()
    (lambda_repo / ".claude" / "skills" / "speckit-multirepo-implement" / "SKILL.md").unlink()
    install_components()

    check = invoke_specify([
        "workflow", "run", "multirepo-check", "-i", "dispatch=external",
        "-i", f"feature={feature.relative_to(root).as_posix()}",
    ])
    assert check.exit_code == 0, check.output
    output = read_run_state(root)["step_results"]["check"]["output"]
    assert output["waves"] == [["s3"], ["lambda"]]
    assert {m["repo"]: m["status"] for m in output["members"]} == {"s3": "ready", "lambda": "ready"}
    assert all(member["participant"] for member in output["members"])

    for member_id in ("s3", "lambda"):
        (feature / "tasks" / f"{member_id}.md").write_text(
            f"- [x] implement {member_id}\n\n## Verification\n\n- test: `touch checked`\n",
            encoding="utf-8",
        )
    page = feature / "tasks.md"
    page.write_text(
        "| Member | Task file | Status |\n"
        "|--------|-----------|--------|\n"
        "| s3 | tasks/s3.md | pending |\n"
        "| lambda | tasks/lambda.md | pending |\n",
        encoding="utf-8",
    )
    previous_page = page.read_bytes()
    verification_dir = feature / "verification"
    verification_dir.mkdir()
    report = verification_dir / "report.md"
    report.write_text("Previous verification report\n", encoding="utf-8")
    html_report = verification_dir / "report.html"
    html_report.write_text("<p>Previous verification report</p>\n", encoding="utf-8")

    preview = run_multirepo(root, feature, "dispatch=external", "phase=bundles")
    assert preview.exit_code == 0, preview.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["dry_run"] is True
    assert output["verification"] == {}
    assert output["verification_report"] == ""
    assert output["verification_report_html"] == ""
    assert [member["repo"] for member in output["results"]] == ["s3", "lambda"]
    for member in output["results"]:
        bundle = feature / "governance" / f"{member['repo']}.md"
        assert member["governance"] == str(bundle)
        assert bundle.is_file()
        assert member["verification"] is None
    assert "# s3 type rules" in (feature / "governance" / "s3.md").read_text(encoding="utf-8")
    assert not (s3_repo / "checked").exists()
    assert not (lambda_repo / "checked").exists()
    assert set(verification_dir.iterdir()) == {report, html_report}
    assert report.read_text(encoding="utf-8") == "Previous verification report\n"
    assert html_report.read_text(encoding="utf-8") == "<p>Previous verification report</p>\n"
    assert page.read_bytes() == previous_page

    first = run_multirepo(root, feature, "dispatch=external", "through_wave=0")
    assert first.exit_code == 0, first.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["waves"] == [["s3"], ["lambda"]]
    s3, = output["results"]
    assert s3["repo"] == "s3"
    assert s3["status"] == "skipped"
    assert s3["verification"]["status"] == "verified"
    assert s3["verification"]["runs"] == 1
    assert (s3_repo / "checked").exists()
    assert not (lambda_repo / "checked").exists()
    assert "| s3 | tasks/s3.md | verified |" in page.read_text(encoding="utf-8")
    assert "| lambda | tasks/lambda.md | pending |" in page.read_text(encoding="utf-8")

    final = run_multirepo(root, feature, "dispatch=external")
    assert final.exit_code == 0, final.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["verification"] == {"s3": "verified", "lambda": "verified"}
    assert output["verification_report_html"] == str(html_report)
    assert "2/2 members verified" in html_report.read_text(encoding="utf-8")
    events_path = verification_dir / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    assert [(event["member"], event["event"]) for event in events] == [
        (member_id, event_name)
        for member_id in ("s3", "s3", "lambda")
        for event_name in ("verification_started", "verification_finished")
    ]
    assert not list(verification_dir.glob("*.dispatch.log"))
    assert (lambda_repo / "checked").exists()
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()


def test_external_dispatch_stops_for_unchecked_tasks_without_verification_commands(central):
    root, feature, lambda_repo = central
    install_components()
    page = feature / "tasks.md"
    page.write_text(
        "| Member | Task file | Status |\n"
        "|--------|-----------|--------|\n"
        "| s3 | tasks/s3.md | dispatched |\n"
        "| lambda | tasks/lambda.md | pending |\n",
        encoding="utf-8",
    )
    (feature / "tasks" / "s3.md").write_text("- [ ] T001 unfinished\n", encoding="utf-8")
    (feature / "tasks" / "lambda.md").write_text(
        "- [x] Implement lambda\n\n## Verification\n\n- test: `touch checked`\n",
        encoding="utf-8",
    )

    result = run_multirepo(root, feature, "dispatch=external")
    assert result.exit_code == 1, result.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["stopped_after_wave"] == 0
    s3, = output["results"]
    assert s3["status"] == "failed"
    assert s3["verification"]["status"] == "incomplete"
    assert s3["verification"]["open_tasks"] == ["T001"]
    assert "| s3 | tasks/s3.md | incomplete |" in page.read_text(encoding="utf-8")
    assert not (lambda_repo / "checked").exists()
    feedback = (feature / "verification" / "s3.feedback.md").read_text(encoding="utf-8")
    assert "No verification commands" in feedback
    assert "T001" in feedback
    assert "Full output" not in feedback

    (feature / "tasks" / "s3.md").write_text("- [x] T001 finished\n", encoding="utf-8")
    result = run_multirepo(root, feature, "dispatch=external")
    assert result.exit_code == 0, result.output
    assert (lambda_repo / "checked").exists()
    assert "| s3 | tasks/s3.md | completed |" in page.read_text(encoding="utf-8")
    assert not (feature / "verification" / "s3.feedback.md").exists()


@pytest.mark.parametrize(
    ("checkbox", "check", "expected_status", "expected_verification"),
    [
        ("x", "true", "skipped", "verified"),
        ("x", "false", "completed", "failed"),
        ("x", None, "skipped", "skipped"),
        (" ", "true", "completed", None),
    ],
)
def test_external_precheck_uses_skip_completed_without_changing_run_artifacts(
    central, checkbox, check, expected_status, expected_verification
):
    root, feature, lambda_repo = central
    install_components()
    verification = "" if check is None else f"\n## Verification\n\n- test: `touch checked; {check}`\n"
    (feature / "tasks" / "lambda.md").write_text(
        f"- [{checkbox}] Implement lambda\n{verification}", encoding="utf-8"
    )
    (feature / "tasks" / "s3.md").write_text(
        "- [x] Implement s3\n\n## Verification\n\n- test: `touch checked`\n",
        encoding="utf-8",
    )
    page = feature / "tasks.md"
    page_contents = "| Member | Status |\n|--------|--------|\n| lambda | verified |\n"
    page.write_text(page_contents, encoding="utf-8")
    verification_dir = feature / "verification"
    verification_dir.mkdir()
    originals = {verification_dir / name: f"Previous {name}\n" for name in (
        "report.md", "report.html", "lambda.log", "lambda.feedback.md", "events.jsonl",
    )}
    for path, contents in originals.items():
        path.write_text(contents, encoding="utf-8")

    result = run_multirepo(root, feature, "dispatch=external", "phase=precheck", "through_wave=1")
    assert result.exit_code == 0, result.output
    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["dry_run"] is True
    assert output["verification_report"] == ""
    assert output["verification_report_html"] == ""
    assert output["waves"] == [["s3"], ["lambda"]]
    member, = output["results"]
    assert member["repo"] == "lambda"
    assert member["status"] == expected_status
    verification = member["verification"]
    assert (verification["status"] if verification else None) == expected_verification
    assert not (root / "repo-s3" / "checked").exists()
    assert (lambda_repo / "checked").exists() == (checkbox == "x" and check is not None)
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()
    assert page.read_text(encoding="utf-8") == page_contents
    assert {path: path.read_text(encoding="utf-8") for path in verification_dir.iterdir()} == originals


def test_external_precheck_rejects_out_of_range_wave(central):
    root, feature, _lambda_repo = central
    install_components()

    result = run_multirepo(root, feature, "dispatch=external", "phase=precheck", "through_wave=2")
    assert result.exit_code == 1, result.output
    state = read_run_state(root)
    implement = state["step_results"]["implement"]
    assert implement["status"] == "failed"
    assert "No wave at index 2 for precheck: 2 ready wave(s)" in implement["error"]
    assert implement["output"]["waves"] == [["s3"], ["lambda"]]
    assert not (feature / "verification").exists()
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()


def test_sequential_dispatch_timeout_kills_hung_agent(central):
    import time

    root, feature, _lambda_repo = central
    install_components()
    (root / "repo-s3" / "hang-agent").write_text("", encoding="utf-8")

    started = time.monotonic()
    result = run_multirepo(root, feature, "dispatch_timeout=2")
    assert time.monotonic() - started < 25
    assert result.exit_code == 1, result.output

    implement = read_run_state(root)["step_results"]["implement"]
    s3 = {r["repo"]: r for r in implement["output"]["results"]}["s3"]
    assert s3["status"] == "failed"
    assert s3["timed_out"] is True
    assert "lambda" not in {r["repo"] for r in implement["output"]["results"]}
    # The agent's descendants were killed with it: no write after the deadline.
    time.sleep(max(0.0, started + 5 - time.monotonic()))
    assert not (root / "repo-s3" / "late-write").exists()


def test_contract_check_member_runs_after_producer(central):
    root, feature, lambda_repo = central
    install_components()
    manifest_path = root / ".specify" / "workspace.yml"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["members"].append(
        {
            "id": "contract-check",
            "path": "repo-lambda",
            "tasks_file": "tasks/contract-check.md",
            "depends_on": ["s3"],
        }
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (feature / "contracts").mkdir()
    (feature / "contracts" / "events.schema.json").write_text("{}", encoding="utf-8")
    (feature / "tasks" / "contract-check.md").write_text(
        "# Contract check\n\n## Verification\n\n"
        '- schema: `test -f "$SPECIFY_FEATURE_DIRECTORY/contracts/events.schema.json"`\n'
        "- producer-ran: `grep -q repo-s3 \"$FAKE_AGENT_LOG\"`\n",
        encoding="utf-8",
    )

    result = run_multirepo(root, feature)
    assert result.exit_code == 0, result.output

    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["waves"] == [["s3"], ["contract-check", "lambda"]]
    check = {r["repo"]: r for r in output["results"]}["contract-check"]
    assert check["mode"] == "verify-only"
    assert check["verification"]["status"] == "verified"
    # Only the two implementation members dispatched an agent.
    assert len(read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))) == 2


def test_monorepo_members_are_subdirectories(tmp_path, fake_agent, monkeypatch):
    """Mono-repo: members dispatch using the command installed at the Git root."""
    from conftest import make_feature

    root = tmp_path / "mono"
    members = {"api": "services/api", "worker": "services/worker", "web": "apps/web"}
    write_workspace(
        root,
        members=[
            {"id": "api", "path": members["api"]},
            {"id": "worker", "path": members["worker"], "depends_on": ["api"]},
            {"id": "web", "path": members["web"], "depends_on": ["api"]},
        ],
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    install_claude_command(root)
    for rel in members.values():
        set_up_claude_member(root / rel, install_command=False)
    feature = make_feature(
        root,
        task_files={
            member_id: f"- [ ] {member_id} task\n\n## Verification\n\n"
            f'- cwd: `test "$PWD" = "{root / rel}"` → exit 0\n'
            for member_id, rel in members.items()
        },
    )
    monkeypatch.setenv("SPECKIT_WORKFLOW_RUN_ID", RUN_ID)
    monkeypatch.chdir(root)
    install_components()

    result = run_multirepo(root, feature)
    assert result.exit_code == 0, result.output

    output = read_run_state(root)["step_results"]["implement"]["output"]
    assert output["waves"] == [["api"], ["web", "worker"]]
    per_repo = {r["repo"]: r for r in output["results"]}
    assert {r["status"] for r in per_repo.values()} == {"completed"}
    assert {r["verification"]["status"] for r in per_repo.values()} == {"verified"}
    log = read_agent_log(Path(os.environ["FAKE_AGENT_LOG"]))
    cwds = [r["cwd"] for r in log]
    assert cwds[0] == str(root / members["api"])
    assert sorted(cwds[1:]) == sorted(str(root / members[m]) for m in ("web", "worker"))
    assert all(r["feature"] == str(feature) for r in log)


def test_multirepo_bootstrap_clones_missing_members(central, tmp_path):
    """The bootstrap workflow clones an absent member from its manifest url."""
    root, _feature, _lambda_repo = central
    remote = tmp_path / "remotes" / "glue"
    remote.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], cwd=remote, check=True)
    (remote / "README.md").write_text("# glue\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=remote, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=remote, check=True)
    write_workspace(
        root,
        members=[
            {"id": "s3", "path": "repo-s3", "constitution": "constitutions/s3.md"},
            {"id": "lambda", "path": "repo-lambda", "depends_on": ["s3"]},
            {"id": "glue", "path": "members/glue", "url": remote.as_uri()},
        ],
    )
    install_components()

    result = invoke_specify(["workflow", "run", "multirepo-bootstrap"])
    assert result.exit_code == 0, result.output

    assert (root / "members" / "glue" / "README.md").is_file()
    state = read_run_state(root)
    output = state["step_results"]["bootstrap"]["output"]
    assert output["cloned"] == ["glue"]
    assert output["present"] == ["s3", "lambda"]
    assert output["gitignore"] == ["/members/glue/"]
    assert "/members/glue/" in (root / ".gitignore").read_text(encoding="utf-8")
    assert not Path(os.environ["FAKE_AGENT_LOG"]).exists()  # nothing dispatched


@pytest.mark.parametrize("concurrency", ["1", "2"])
def test_devin_permission_denial_aborts_through_the_real_integration(central, monkeypatch, concurrency):
    root, feature, _lambda_repo = central
    install_components()
    s3 = root / "repo-s3"
    (s3 / ".specify" / "integration.json").write_text(json.dumps({"integration": "devin"}), encoding="utf-8")
    skill = s3 / ".devin" / "skills" / "speckit-multirepo-implement"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Implement\n", encoding="utf-8")
    (s3 / "deny-agent").write_text("", encoding="utf-8")
    monkeypatch.setenv(
        "SPECKIT_INTEGRATION_DEVIN_EXECUTABLE", str(PACKAGE_ROOT / "tests" / "fixtures" / "fake-agent.sh")
    )
    workflow = root / ".specify" / "workflows" / "multirepo" / "workflow.yml"
    text = workflow.read_text(encoding="utf-8")
    workflow.write_text(
        text.replace("type: multirepo-implement\n", f"type: multirepo-implement\n    max_concurrency: {concurrency}\n"),
        encoding="utf-8",
    )

    result = invoke_specify(
        ["workflow", "run", "multirepo", "-i", "confirm=approve", "-i", "review=approve",
         "-i", "feature=specs/001-demo"]
    )

    assert result.exit_code == 1, result.output
    member = read_run_state(root)["step_results"]["implement"]["output"]["results"][0]
    assert member["blocked"] is True, member
    assert "--permission-mode dangerous" in member["error"]
