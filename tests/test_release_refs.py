"""Docs must not point at releases that do not exist.

README install examples and CHANGELOG release headings may only name a stable
version that has a ``vX.Y.Z`` tag, or the version being prepared (the base of
extension.yml's version). Beta prereleases are pruned, so they are not checked.
"""

from __future__ import annotations

import re
import subprocess

import pytest

from conftest import PACKAGE_ROOT

README = (PACKAGE_ROOT / "README.md").read_text(encoding="utf-8")
CHANGELOG = (PACKAGE_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def _stable_tags() -> set[str]:
    listed = subprocess.run(
        ["git", "-C", str(PACKAGE_ROOT), "tag", "-l", "v*"], capture_output=True, text=True, check=False
    ).stdout.split()
    return {tag for tag in listed if re.fullmatch(r"v\d+\.\d+\.\d+", tag)}


TAGS = _stable_tags()
pytestmark = pytest.mark.skipif(not TAGS, reason="no release tags in this checkout (shallow clone?)")


def _allowed() -> set[str]:
    manifest = (PACKAGE_ROOT / "extension.yml").read_text(encoding="utf-8")
    match = re.search(r'^  version: "(\d+\.\d+\.\d+)', manifest, re.MULTILINE)
    assert match, "cannot read extension.version"
    return TAGS | {f"v{match.group(1)}"}


def test_readme_names_only_published_or_upcoming_releases():
    unknown = set(re.findall(r"\bv\d+\.\d+\.\d+\b(?!-)", README)) - _allowed()
    assert not unknown, f"README names releases without a tag: {sorted(unknown)} (git fetch --tags?)"


def test_changelog_headings_are_published_or_upcoming_releases():
    headings = {f"v{version}" for version in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", CHANGELOG, re.MULTILINE)}
    unknown = headings - _allowed()
    assert not unknown, f"CHANGELOG has sections for releases without a tag: {sorted(unknown)} (git fetch --tags?)"
