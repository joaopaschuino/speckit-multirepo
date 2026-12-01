#!/usr/bin/env python3
"""Delegate to the project's core check_prerequisites.py (see scripts/bash/check-prerequisites.sh)."""
import runpy
import sys
from pathlib import Path

core = Path(__file__).resolve().parents[4] / "scripts" / "python" / "check_prerequisites.py"
if not core.is_file():
    sys.exit("multirepo: Spec Kit's core check_prerequisites.py not found at .specify/scripts/python/ (run specify init)")
# In-process (no subprocess): sys.argv[1:] reaches the core unchanged and its SystemExit propagates.
sys.path.insert(0, str(core.parent))
runpy.run_path(str(core), run_name="__main__")
