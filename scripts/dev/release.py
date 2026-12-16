"""Stamp a release into the repository files (used by the release workflows).

Usage: uv run --locked python scripts/dev/release.py X.Y.Z [--notes FILE]
       uv run --locked python scripts/dev/release.py --beta

Between releases, extension.yml and the README install examples name the
latest published release, and CHANGELOG.md collects changes under
``## [Unreleased]``. This script moves all three to X.Y.Z: the version in
extension.yml, every versioned install reference in the README, and the
Unreleased section, which becomes ``## [X.Y.Z] - <today>`` (its body is
written to FILE as the release notes). It refuses a version that is not
greater than the current one and every existing tag, an existing tag, or an
empty Unreleased section. Committing, tagging and publishing are the
workflow's job.

``--beta`` (prerelease.yml, after CI passes on develop) stamps only extension.yml
with the next beta, ``<next minor>-beta.<N>`` with N sequential per version,
and prints it; the workflow tags a detached commit, so develop never changes.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
_MANIFEST_VERSION_RE = re.compile(r'^  version: "(?P<version>[^"]*)"$', re.MULTILINE)
_UNRELEASED = "## [Unreleased]\n"


class ReleaseError(ValueError):
    pass


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def all_tags(root: Path) -> set[str]:
    return set(
        subprocess.run(
            ["git", "-C", str(root), "tag", "-l", "v*"], capture_output=True, text=True, check=False
        ).stdout.split()
    )


def stable_tags(root: Path) -> set[str]:
    return {tag for tag in all_tags(root) if re.fullmatch(r"v\d+\.\d+\.\d+", tag)}


def next_beta(tags: set[str]) -> str:
    """The next minor after the latest stable tag (or a newer beta line), with N + 1."""
    stable = [tag[1:] for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
    latest = _key(max(stable, key=_key)) if stable else (0, 0, 0)
    betas = [(m.group(1), int(m.group(2))) for tag in tags if (m := re.fullmatch(r"v(\d+\.\d+\.\d+)-beta\.(\d+)", tag))]
    base = max(
        [f"{latest[0]}.{latest[1] + 1}.0", *(line for line, _ in betas if _key(line) > latest)], key=_key
    )
    return f"{base}-beta.{1 + max((n for line, n in betas if line == base), default=0)}"


def stamp_version(root: Path, version: str) -> None:
    """Write *version* into extension.yml (and nothing else)."""
    manifest_path = root / "extension.yml"
    manifest = manifest_path.read_text(encoding="utf-8")
    match = _MANIFEST_VERSION_RE.search(manifest)
    if match is None:
        raise ReleaseError("extension.yml has no extension version")
    manifest_path.write_text(
        manifest[: match.start("version")] + version + manifest[match.end("version"):], encoding="utf-8"
    )


def readme_release_refs(version: str = r"\d+\.\d+\.\d+") -> re.Pattern[str]:
    """Versioned install references (``--release vX``, ``/vX/``, ``/vX.zip``, ``-vX.zip``)
    to *version*, a regex (default: any X.Y.Z); group 2 is the version."""
    return re.compile(rf"(--release |/|-)v({version})(?=/|\.zip|\s|$)", re.MULTILINE)


def prepare(root: Path, version: str, *, tags: set[str], today: date) -> str:
    """Rewrite extension.yml, README.md and CHANGELOG.md for *version*; return the notes."""
    if not _VERSION_RE.fullmatch(version):
        raise ReleaseError(f"version must be X.Y.Z, got {version!r}")
    if f"v{version}" in tags:
        raise ReleaseError(f"tag v{version} already exists")

    manifest_path, readme_path, changelog_path = (root / name for name in ("extension.yml", "README.md", "CHANGELOG.md"))
    manifest = manifest_path.read_text(encoding="utf-8")
    match = _MANIFEST_VERSION_RE.search(manifest)
    if match is None or not _VERSION_RE.fullmatch(match.group("version")):
        raise ReleaseError("extension.yml has no X.Y.Z extension version")
    current = match.group("version")
    newest = max([current, *(tag[1:] for tag in tags)], key=_key)
    if _key(version) <= _key(newest):
        raise ReleaseError(f"version {version} must be greater than {newest}")

    changelog = changelog_path.read_text(encoding="utf-8")
    if changelog.count(_UNRELEASED) != 1:
        raise ReleaseError("CHANGELOG.md must have exactly one '## [Unreleased]' section")
    head, rest = changelog.split(_UNRELEASED)
    following = rest.find("\n## [")
    notes = (rest if following < 0 else rest[:following]).strip()
    if not notes:
        raise ReleaseError("CHANGELOG.md [Unreleased] is empty: nothing to release")
    tail = "" if following < 0 else rest[following + 1:]

    readme = readme_path.read_text(encoding="utf-8")
    readme, replaced = readme_release_refs(re.escape(current)).subn(rf"\1v{version}", readme)
    if replaced == 0:
        raise ReleaseError(f"README.md has no install reference to v{current}")

    stamp_version(root, version)
    readme_path.write_text(readme, encoding="utf-8")
    changelog_path.write_text(
        f"{head}{_UNRELEASED}\n## [{version}] - {today.isoformat()}\n\n{notes}\n\n{tail}", encoding="utf-8"
    )
    return notes + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("version", nargs="?")
    parser.add_argument("--notes", type=Path, help="write the release notes to this file")
    parser.add_argument("--beta", action="store_true", help="stamp the next beta into extension.yml and print it")
    args = parser.parse_args(argv)
    if args.beta == bool(args.version):
        parser.error("give either a version or --beta")
    if args.beta:
        version = next_beta(all_tags(ROOT))
        stamp_version(ROOT, version)
        print(version)
        return 0
    try:
        notes = prepare(ROOT, args.version, tags=stable_tags(ROOT), today=date.today())
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.notes:
        args.notes.parent.mkdir(parents=True, exist_ok=True)
        args.notes.write_text(notes, encoding="utf-8")
    print(f"stamped v{args.version} into extension.yml, README.md and CHANGELOG.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
