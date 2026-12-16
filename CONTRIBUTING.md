# Contributing & Releasing

## Development

Requires [uv](https://docs.astral.sh/uv/). One command runs everything CI runs:

```sh
scripts/dev/check.sh            # lint (ruff, bash -n, shellcheck), types (mypy), tests
scripts/dev/check.sh sandbox list
```

Tool versions live in `pyproject.toml` (`[dependency-groups] dev`); after changing one, run `uv lock` and commit `uv.lock`. See README → Development.

## Branches

- **`develop`** receives every PR (CI: `.github/workflows/ci.yml`, which runs `scripts/dev/check.sh` on Python 3.11–3.13) and is the **beta channel**.
- **`main`** is the **stable channel**: it only moves when the Release workflow fast-forwards it to `develop`. Never commit or merge into `main` directly (the next release would refuse to run).
- Between releases, `extension.yml` and the README install examples name the **latest published release**. Do not edit them by hand: the Release workflow does (tests enforce it).
- Record user-facing changes under `## [Unreleased]` in `CHANGELOG.md` in the same PR.

## Betas

Every push to `develop` that passes CI publishes a beta (`.github/workflows/prerelease.yml`): `scripts/dev/release.py --beta` picks `<next minor>-beta.<N>` (N sequential per version), the tag points at a detached commit with that version in `extension.yml` (so `develop` is not touched), and only the five most recent betas are kept. The Release workflow's own commit triggers no CI run, so it publishes no beta.

## Releasing

Run **Actions → Release → Run workflow** on `develop` and enter the version (`X.Y.Z`, greater than the latest release). `.github/workflows/release.yml` then:

1. checks that `main` can fast-forward to `develop`, and runs `scripts/dev/check.sh`;
2. runs `scripts/dev/release.py X.Y.Z`, which stamps the version into `extension.yml`, the README install examples and `CHANGELOG.md` (`[Unreleased]` becomes `[X.Y.Z] - <date>`, and its body the release notes);
3. commits `release: vX.Y.Z`, tags `vX.Y.Z`, re-checks the docs, and pushes `develop`, `main` (fast-forward) and the tag atomically;
4. builds `dist/step-multirepo-implement-vX.Y.Z.zip` with `./make-release.sh` and publishes the GitHub release.

The workflows push with `GITHUB_TOKEN`: if `develop` or `main` is protected, allow GitHub Actions to bypass the rule.

Users install a release or a beta with:

```sh
./install.sh central /path/to/central-repo --release vX.Y.Z          # or vX.Y.Z-beta.N
./install.sh member  /path/to/member-repo  --release vX.Y.Z
```
