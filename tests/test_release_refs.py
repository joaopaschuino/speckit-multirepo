"""Between releases the docs name the latest published release, and only it.

extension.yml's version must be the latest ``vX.Y.Z`` tag, every README
install reference must point at it, and every CHANGELOG release heading must
have a tag. The Release workflow (scripts/dev/release.py) moves all of them at
once, so a hand edit or a forgotten step fails here.
"""

from __future__ import annotations

import importlib.util
import re
import sys

import pytest

from conftest import PACKAGE_ROOT

_spec = importlib.util.spec_from_file_location("release", PACKAGE_ROOT / "scripts" / "dev" / "release.py")
assert _spec is not None and _spec.loader is not None
release = importlib.util.module_from_spec(_spec)
sys.modules["release"] = release
_spec.loader.exec_module(release)

README = (PACKAGE_ROOT / "README.md").read_text(encoding="utf-8")
CHANGELOG = (PACKAGE_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
TAGS = release.stable_tags(PACKAGE_ROOT)
pytestmark = pytest.mark.skipif(not TAGS, reason="no release tags in this checkout (shallow clone?)")


def _extension_version() -> str:
    match = re.search(r'^  version: "([^"]+)"$', (PACKAGE_ROOT / "extension.yml").read_text(encoding="utf-8"), re.M)
    assert match, "cannot read extension.version"
    return match.group(1)


def test_extension_version_is_the_latest_release():
    latest = max((tag[1:] for tag in TAGS), key=release._key)
    assert _extension_version() == latest, "extension.yml must name the latest release (git fetch --tags?)"


def test_readme_install_references_name_the_current_release():
    versions = {match.group(2) for match in release.readme_release_refs().finditer(README)}
    assert versions == {_extension_version()}


def test_readme_mentions_only_tagged_releases():
    unknown = set(re.findall(r"\bv\d+\.\d+\.\d+\b(?!-)", README)) - TAGS
    assert not unknown, f"README names releases without a tag: {sorted(unknown)} (git fetch --tags?)"


def test_changelog_headings_are_tagged_releases():
    headings = {f"v{version}" for version in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", CHANGELOG, re.MULTILINE)}
    assert headings - TAGS == set(), "CHANGELOG has sections for releases without a tag (git fetch --tags?)"
