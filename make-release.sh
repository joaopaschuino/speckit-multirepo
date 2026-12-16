#!/usr/bin/env bash
# Build the release artifacts for a multirepo version.
#
# Usage: ./make-release.sh [version]        (default: read from extension.yml)
#
# Produces dist/step-multirepo-implement-<version>.zip — the custom step
# package asset to attach to the GitHub release (the extension installs
# straight from the tag archive; the step needs a dedicated archive because
# `specify workflow step add --from` expects step.yml at the archive root).
#
# Called by .github/workflows/release.yml, which publishes the archive; run it
# locally to inspect what a release would ship.
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"

version="${1:-$(sed -n 's/^  version: "\(.*\)"/\1/p' extension.yml | head -1)}"
[ -n "$version" ] || { echo "error: cannot read version from extension.yml" >&2; exit 1; }
tag="v$version"

dist="dist"
stage="$dist/step-multirepo-implement"
rm -rf "$stage"
mkdir -p "$stage"

cp -R step/multirepo_implement/. "$stage/"
find "$stage" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

artifact="$dist/step-multirepo-implement-$tag.zip"
rm -f "$artifact"
python3 -m zipfile -c "$artifact" "$dist/step-multirepo-implement"
rm -rf "$stage"

echo "built $artifact (attach it to the $tag GitHub release)"
