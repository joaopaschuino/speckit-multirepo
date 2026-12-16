"""The prose that describes the step's contract must match the code.

README, the module docstring and the orchestrate command restate settings,
output keys and status values that agents and users rely on; these tests fail
when the code changes and the prose does not (or the other way around).
"""

from __future__ import annotations

import re
from typing import get_args

import pytest

from conftest import PACKAGE_ROOT, FakeIntegration, make_feature, make_member, write_workspace

README = (PACKAGE_ROOT / "README.md").read_text(encoding="utf-8")
ORCHESTRATE = (PACKAGE_ROOT / "commands" / "speckit-multirepo-orchestrate.md").read_text(encoding="utf-8")

_BACKTICKED_KEY = re.compile(r"`([a-z][a-z_]*)`")


def _yaml_keys(block: str) -> set[str]:
    return set(re.findall(r"^\s*(?:- )?([a-z_]+):", block, re.MULTILINE)) - {"id", "type"}


def _readme_output_paragraph() -> str:
    match = re.search(r"^Output \(usable in later steps.*?(?=\n\n)", README, re.MULTILINE | re.DOTALL)
    assert match, "README lost its 'Output (usable in later steps ...' paragraph"
    return match.group(0)


@pytest.fixture()
def observed_output_keys(tmp_path, step_module, monkeypatch, dispatch_calls) -> set[str]:
    """Top-level output keys of a real run and of a dry run."""
    import specify_cli.integrations as integrations_module

    central = write_workspace(tmp_path, [{"id": "s3", "path": "repo-s3"}])
    make_member(tmp_path, "s3")
    feature = make_feature(central, task_files={"s3": "- [ ] T001 task\n"})
    monkeypatch.setattr(integrations_module, "get_integration", lambda key: FakeIntegration(dispatch_calls))
    keys: set[str] = set()
    for dry_run in (False, True):
        result = step_module.MultiRepoImplementStep().execute(
            {"id": "implement", "type": "multirepo-implement", "feature": str(feature), "dry_run": dry_run},
            step_module.StepContext(project_root=str(central)),
        )
        assert result.status == step_module.StepStatus.COMPLETED, result.error
        keys |= set(result.output)
    return keys


def test_readme_step_config_lists_every_setting(step_module):
    section = README.split("## The workflow step", 1)[1]
    block = section.split("```yaml", 1)[1].split("```", 1)[0]
    assert _yaml_keys(block) == set(step_module.settings.SETTINGS)


def test_module_docstring_config_lists_every_setting(step_module):
    block = step_module.__doc__.split("Configuration (all fields optional)::", 1)[1].split("\n\n", 2)[1]
    assert _yaml_keys(block) == set(step_module.settings.SETTINGS)


def test_readme_output_status_vocabularies_match_the_contract(step_module):
    contract = step_module.contract
    groups = [set(group.split("|")) for group in re.findall(r"[a-z-]+(?:\|[a-z-]+)+", _readme_output_paragraph())]
    assert groups == [
        set(get_args(contract.ResultStatus)),
        set(get_args(contract.VerificationStatus)),
        set(get_args(contract.VerificationStatus)),
    ]


def test_readme_output_documents_every_top_level_key(observed_output_keys):
    documented = set(_BACKTICKED_KEY.findall(_readme_output_paragraph()))
    assert observed_output_keys - documented == set()


def test_readme_output_mentions_only_real_keys(step_module, observed_output_keys):
    contract = step_module.contract
    known = observed_output_keys.union(
        contract.MemberResult.__annotations__,
        contract.MemberEntry.__annotations__,
        contract.VerificationOutcome.__annotations__,
        contract.CheckResult.__annotations__,
    )
    assert set(_BACKTICKED_KEY.findall(_readme_output_paragraph())) - known == set()


def test_orchestrate_command_reads_only_real_output_keys(step_module, observed_output_keys):
    """The keys the orchestrate command tells the agent to read from the run state."""
    line = next(line for line in ORCHESTRATE.splitlines() if "`.step_results.implement.output`" in line)
    mentioned = set(_BACKTICKED_KEY.findall(line.split("`.step_results.implement.output`", 1)[1]))
    assert mentioned, "orchestrate.md no longer lists the output keys it reads"
    known = observed_output_keys | set(step_module.contract.MemberResult.__annotations__)
    assert mentioned - known == set()
