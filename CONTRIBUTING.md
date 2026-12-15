# Contributing & Release Workflow

## Branching & Versioning Convention

This repository follows the `feature → develop → release → main` flow with strict `extension.yml` versioning:

| Branch | `extension.yml` version | Purpose |
| --- | --- | --- |
| `main` | `X.Y.Z` | Last published stable release (never carries `-beta`) |
| `develop` | `X.Y.Z-beta` | Ongoing work toward the **next** release (strictly ahead of the latest stable tag) |
| `release/X.Y.Z` | `X.Y.Z` | Release stabilization branch cut from `develop` and merged into `main` |
| `feature/*` | `X.Y.Z-beta` | Short-lived feature/fix branches opened as PRs against `develop` |

### End-to-End Flow

```
feature/* ──(PR)──▶ develop ──(push)──▶ prerelease vX.Y.Z-beta.N
                       │
            (workflow_dispatch: release-start)
                       ▼
                 release/X.Y.Z ──(auto PR)──▶ main ──(push tag vX.Y.Z)──▶ stable release
                                               │
                                    (auto post-release on merge)
                                               ▼
                                      develop bumped to X.(Y+1).0-beta
```

## Workflows

### 1. CI (`.github/workflows/ci.yml`)

Runs on every `push` and `pull_request` targeting `develop`, `main`, or `release/*`:

The `test`, `lint`, and `types` jobs run `scripts/dev/check.sh`, the same entry point used locally, with the tool versions locked in `uv.lock`:

- **`test`**: `scripts/dev/check.sh test` across Python `3.11`, `3.12`, and `3.13` (`specify_cli` requires Python `>=3.11`).
- **`lint`**: `scripts/dev/check.sh lint` — ruff (rules in `pyproject.toml`), `bash -n`, and shellcheck over every `.sh` file.
- **`types`**: `scripts/dev/check.sh types` — mypy over `step/multirepo-implement` and `scripts/python`.
- **`check-version`**:
  - On `develop`: requires `extension.yml` version to match `X.Y.Z-beta` and its base version to be strictly greater than the latest stable `v*` tag.
  - On `main`: requires a stable semver version `X.Y.Z`.
  - On `release/X.Y.Z`: requires stable semver `X.Y.Z` matching the branch name.

### 2. Automated Beta Prereleases (`.github/workflows/prerelease.yml`)

Triggered on every push to `develop` (`contents: write`):

1. Reads `version` from `extension.yml` (`X.Y.Z-beta`), verifies the base version is greater than the latest stable tag, and computes `<base>-beta.<run_number>` (tag `vX.Y.Z-beta.N`).
2. Stamps the full version into `extension.yml` via `sed` on a detached commit and pushes only `refs/tags/vX.Y.Z-beta.N` (leaving `develop` history clean). Because GitHub's tag source archive carries the stamped `extension.yml`, `install.sh`'s `require_installed "${release#v}"` validation passes for `--release vX.Y.Z-beta.N`.
3. Builds `dist/step-multirepo-implement-vX.Y.Z-beta.N.zip` with `./make-release.sh <full-version>`.
4. Publishes a GitHub prerelease (`prerelease: true`) via `softprops/action-gh-release@v2`, attaching the step zip and recording the commit SHA in the release notes.
5. Prunes older beta prereleases (and their tags), keeping only the 5 most recent.

### 3. Start a Release (`.github/workflows/release-start.yml`)

Triggered manually via `workflow_dispatch` (`contents: write`, `pull-requests: write`):

1. Checks out `develop` and reads `version` (`X.Y.Z-beta`) from `extension.yml`.
2. Creates branch `release/X.Y.Z`, strips `-beta` from `extension.yml`, commits, and pushes.
3. Opens a PR `release/X.Y.Z` → `main` via `gh pr create` with instructions to update `CHANGELOG.md` (if needed), merge, and push the `vX.Y.Z` tag.

> **Repository setting**: `Settings → Actions → General → Workflow permissions` must have **Allow GitHub Actions to create and approve pull requests** enabled for `release-start.yml` to open PRs with `GITHUB_TOKEN`.

### 4. Stable Release (`.github/workflows/release.yml`)

Triggered on pushing a stable tag `v*` without `-` (`tags: ['v*', '!v*-*']`, `contents: write`):

```sh
git checkout main && git pull
git tag vX.Y.Z
git push origin vX.Y.Z
```

1. Validates that the tag is a stable semver (`vX.Y.Z`), matches `extension.yml`, and does not already have a GitHub release.
2. Runs `./make-release.sh` to build `dist/step-multirepo-implement-vX.Y.Z.zip`.
3. Publishes the stable GitHub release attaching the step zip.

### 5. Post-Release Back-Merge & Bump (`.github/workflows/post-release.yml`)

Triggered when a `release/*` PR targeting `main` is closed with `merged == true` (`contents: write`):

1. Checks out `develop` and runs `git merge --no-edit origin/main`.
2. Bumps `version` in `extension.yml` from `X.Y.Z` to `X.(Y+1).0-beta` (minor bump by default).
3. Commits and pushes `develop`.

If `git merge origin/main` encounters a conflict, the workflow fails and the back-merge + version bump must be resolved manually.

## Installing Stable vs. Beta Releases

Users select a release with `install.sh --release`:

```sh
# Stable release
./install.sh central /path/to/central-repo --release vX.Y.Z
./install.sh member  /path/to/member-repo  --release vX.Y.Z

# Beta prerelease from develop
./install.sh central /path/to/central-repo --release vX.Y.Z-beta.N
./install.sh member  /path/to/member-repo  --release vX.Y.Z-beta.N
```

## Running Tests & Lint Locally

Requires [uv](https://docs.astral.sh/uv/); see README → Development:

```sh
scripts/dev/check.sh
```

Tool versions live in `pyproject.toml` (`[dependency-groups] dev`); after changing one, run `uv lock` and commit `uv.lock`.
