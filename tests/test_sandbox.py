"""Every sandbox scenario reproduces its golden evidence (tests/golden/sandbox).

A diff here is a behavior change of the orchestrator as a user sees it: the
run status, per-member results, the orchestration page, the agent calls and
the verification report. If the change is intended, regenerate with
``UPDATE_GOLDEN=1 scripts/dev/check.sh test tests/test_sandbox.py`` and
review the JSON diff.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys

import pytest

from conftest import PACKAGE_ROOT

_spec = importlib.util.spec_from_file_location("sandbox", PACKAGE_ROOT / "scripts" / "dev" / "sandbox.py")
assert _spec is not None and _spec.loader is not None
sandbox = importlib.util.module_from_spec(_spec)
sys.modules["sandbox"] = sandbox
_spec.loader.exec_module(sandbox)

GOLDEN = PACKAGE_ROOT / "tests" / "golden" / "sandbox"


@pytest.mark.parametrize("name", sorted(sandbox.SCENARIOS))
def test_scenario_matches_golden_evidence(name, tmp_path):
    evidence = sandbox.run(name, tmp_path / "run")
    golden = GOLDEN / f"{name}.json"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    assert golden.is_file(), f"no golden evidence for {name}: run with UPDATE_GOLDEN=1"
    assert evidence == json.loads(golden.read_text(encoding="utf-8"))


def test_every_golden_file_has_a_scenario():
    assert {path.stem for path in GOLDEN.glob("*.json")} == set(sandbox.SCENARIOS)
