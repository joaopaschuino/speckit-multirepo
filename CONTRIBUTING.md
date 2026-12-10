# Contributing & Release Workflow

## Branching & Versioning Convention

This repository uses two long-lived branches with strict `extension.yml` versioning:

| Branch | `extension.yml` version | Purpose |
| --- | --- | --- |
| `main` | `X.Y.Z` | Last published stable release (never carries `-beta`) |
| `develop` | `X.(Y+1).Z-beta` | Ongoing work toward the **next** release (never an already-released version) |

All feature and bugfix PRs target `develop`.

## CI Checks (`.github/workflows/ci.yml`)

Runs on every push and pull request targeting `develop` or `main`:

- **Test matrix**: `python -m pytest tests/ -v` on Python `3.11`, `3.12`, and `3.13` with `pytest`, `pyyaml`, and `specify-cli>=1.1.0` (which requires Python `>=3.11`).
- **Shell lint**: `bash -n` and `shellcheck` across all `.sh` files (`install.sh`, `governance-note.sh`, `make-release.sh`, `scripts/bash/**`).
- **Version check**:
  - On `main`: `extension.yml` must be a stable semver (`X.Y.Z`).
  - On `develop`: `extension.yml` must match `X.Y.Z-beta`, and its base version (`X.Y.Z`) must be strictly greater than the latest stable `v*` tag (catches a forgotten version bump after a release).

## Automated Beta Prereleases (`.github/workflows/prerelease.yml`)

Every push to `develop` automatically publishes a beta prerelease:

1. Reads `version` from `extension.yml` (e.g. `1.1.0-beta`), strips `-beta`, and forms `<base>-beta.<run_number>` (tag `v1.1.0-beta.N`).
2. Stamps the full version into `extension.yml` on a detached commit and pushes only the tag `v1.1.0-beta.N` (leaving `develop` history clean). Because GitHub's tag source archive carries the stamped `extension.yml`, `install.sh`'s `require_installed "${release#v}"` verification succeeds.
3. Builds `dist/step-multirepo-implement-v1.1.0-beta.N.zip` via `./make-release.sh <full-version>`.
4. Publishes a GitHub prerelease (`prerelease: true`) attaching the step zip and noting the commit SHA.
5. Prunes older beta prereleases (and their tags), keeping the 5 most recent.

## Stable Release Flow (`.github/workflows/release.yml`)

1. **Release PR (`develop` → `main`)**:
   - Add a commit removing the `-beta` suffix in `extension.yml` (e.g. `1.1.0-beta` → `1.1.0`).
   - Update `CHANGELOG.md` and any versioned install examples in `README.md`.
   - Wait for CI to pass and merge into `main`.
2. **Tag on `main`**:
   ```sh
   git checkout main && git pull
   git tag v1.1.0
   git push origin v1.1.0
   ```
   Pushing a stable `vX.Y.Z` tag (without `-`) triggers `.github/workflows/release.yml`, which verifies that the tag matches `extension.yml` and does not already have a GitHub release, builds `dist/step-multirepo-implement-vX.Y.Z.zip` via `./make-release.sh`, and publishes the stable release.
3. **Back-merge (`main` → `develop`)**:
   - Merge `main` back into `develop`.
   - Bump `extension.yml` to the next version with `-beta` (minor by default, e.g. `1.2.0-beta`; patch for a hotfix, e.g. `1.1.1-beta`).

## Installing Stable vs. Beta Releases

Users install a specific release with `install.sh --release`:

```sh
# Stable release
./install.sh central /path/to/central-repo --release vX.Y.Z
./install.sh member  /path/to/member-repo  --release vX.Y.Z

# Beta prerelease from develop
./install.sh central /path/to/central-repo --release vX.Y.Z-beta.N
./install.sh member  /path/to/member-repo  --release vX.Y.Z-beta.N
```

## Running Tests Locally

Requires Python `>=3.11`:

```sh
pip install pytest pyyaml "specify-cli>=1.1.0"
python -m pytest tests/ -v
```
