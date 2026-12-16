"""scripts/dev/release.py against copies of the real extension.yml, README and CHANGELOG."""

from __future__ import annotations

import shutil
from datetime import date

import pytest

from conftest import PACKAGE_ROOT
from test_release_refs import release

TODAY = date(2026, 12, 15)


@pytest.fixture()
def repo(tmp_path):
    for name in ("extension.yml", "README.md", "CHANGELOG.md"):
        shutil.copy(PACKAGE_ROOT / name, tmp_path / name)
    return tmp_path


def _version(repo) -> str:
    return release._MANIFEST_VERSION_RE.search((repo / "extension.yml").read_text(encoding="utf-8")).group("version")


def test_prepare_moves_extension_readme_and_changelog_to_the_new_version(repo):
    current = _version(repo)
    readme_before = (repo / "README.md").read_text(encoding="utf-8")
    refs_before = len(release.readme_release_refs().findall(readme_before))
    unreleased = (repo / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]\n", 1)[1]
    unreleased = unreleased[: unreleased.find("\n## [")].strip()

    notes = release.prepare(repo, "9.0.0", tags={f"v{current}"}, today=TODAY)

    assert _version(repo) == "9.0.0"
    readme = (repo / "README.md").read_text(encoding="utf-8")
    assert {m.group(2) for m in release.readme_release_refs().finditer(readme)} == {"9.0.0"}
    assert len(release.readme_release_refs().findall(readme)) == refs_before > 0
    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]\n\n## [9.0.0] - 2026-12-15\n\n" + unreleased in changelog
    assert changelog.count("## [Unreleased]") == 1
    assert notes == unreleased + "\n"


@pytest.mark.parametrize(
    ("version", "tags", "message"),
    [
        ("9.0", set(), "must be X.Y.Z"),
        ("0.0.1", set(), "must be greater than"),
        ("9.0.0", {"v9.0.0"}, "already exists"),
        ("9.0.0", {"v9.1.0"}, "must be greater than 9.1.0"),
    ],
)
def test_prepare_refuses_bad_versions_and_changes_nothing(repo, version, tags, message):
    before = {name: (repo / name).read_text(encoding="utf-8") for name in ("extension.yml", "README.md", "CHANGELOG.md")}
    with pytest.raises(release.ReleaseError, match=message):
        release.prepare(repo, version, tags=tags, today=TODAY)
    assert before == {name: (repo / name).read_text(encoding="utf-8") for name in before}


def test_prepare_refuses_an_empty_unreleased_section(repo):
    changelog = repo / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    head, rest = text.split("## [Unreleased]\n", 1)
    changelog.write_text(head + "## [Unreleased]\n\n" + rest[rest.find("## ["):], encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="nothing to release"):
        release.prepare(repo, "9.0.0", tags=set(), today=TODAY)


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (set(), "0.1.0-beta.1"),
        ({"v1.0.0"}, "1.1.0-beta.1"),
        ({"v1.0.0", "v1.1.0-beta.1", "v1.2.0-beta.2"}, "1.2.0-beta.3"),
        ({"v1.0.0", "v1.1.0-beta.1", "v1.2.0-beta.2", "v1.2.0"}, "1.3.0-beta.1"),
        ({"v1.2.0", "v1.3.0-beta.1", "v1.3.0-beta.4", "v1.3.0-rc.1"}, "1.3.0-beta.5"),
    ],
)
def test_next_beta_previews_the_next_minor_with_a_sequential_number(tags, expected):
    assert release.next_beta(tags) == expected


def test_stamp_version_touches_only_extension_yml(repo):
    before = {name: (repo / name).read_text(encoding="utf-8") for name in ("README.md", "CHANGELOG.md")}
    release.stamp_version(repo, "1.3.0-beta.1")
    assert _version(repo) == "1.3.0-beta.1"
    assert before == {name: (repo / name).read_text(encoding="utf-8") for name in before}
