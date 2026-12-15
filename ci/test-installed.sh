#!/usr/bin/env bash
set -euo pipefail
B=$(realpath "${1:?Blender binary required}")
ZIP=$(realpath "${2:?Candidate ZIP required}")
ROOT=$(cd "$(dirname "$0")/.." && pwd)
TEMP=$(mktemp -d)
trap 'rm -rf "$TEMP"' EXIT
export EXPECTED_VERSION=$(python3 -c 'import sys,zipfile,tomllib; print(tomllib.loads(zipfile.ZipFile(sys.argv[1]).read("blender_manifest.toml").decode())["version"])' "$ZIP")
CANDIDATE_VERSION=$EXPECTED_VERSION
export BLENDER_USER_RESOURCES="$TEMP/fresh"
mkdir -p "$BLENDER_USER_RESOURCES"
"$B" --command extension validate "$ZIP"
"$B" --command extension install-file -r user_default -e "$ZIP"
"$B" -b --python-exit-code 1 --python "$ROOT/ci/verify-installed.py"
# Run the additional suites against the actual installed candidate, not an import of the source tree.
"$B" -b --python-exit-code 1 --python "$ROOT/ci/runtime/test_extensive.py"
run_gui() {
    local script=$1 marker=$2 log="$TEMP/$1.log"
    LIBGL_ALWAYS_SOFTWARE=1 timeout 120s xvfb-run -a -s '-screen 0 1280x800x24 +extension GLX' \
        "$B" --gpu-backend opengl --python-exit-code 1 --python "$ROOT/ci/runtime/$script" > "$log" 2>&1 || { cat "$log"; return 1; }
    cat "$log"
    grep -Fxq "$marker" "$log"
}
run_gui test_viewport.py VIEWPORT_RUNTIME_PASS
run_gui test_modal_direct.py MODAL_RUNTIME_PASS
"$B" --command extension install-file -r user_default -e "$ZIP"
"$B" -b --python-exit-code 1 --python "$ROOT/ci/verify-installed.py"
export BLENDER_USER_RESOURCES="$TEMP/upgrade"
mkdir -p "$BLENDER_USER_RESOURCES"
export NA_UPGRADE_FILE="$TEMP/upgrade.blend"
EXPECTED_VERSION=2.0.87 NA_STAGE=save-old bash -c '"$1" --command extension install-file -r user_default -e "$2" && "$1" -b --python-exit-code 1 --python "$3"' _ "$B" "$ROOT/ci/fixtures/normal_align-2.0.87.zip" "$ROOT/ci/verify-installed.py"
export EXPECTED_VERSION=$CANDIDATE_VERSION
"$B" --command extension install-file -r user_default -e "$ZIP"
NA_STAGE=upgrade "$B" -b "$NA_UPGRADE_FILE" --python-exit-code 1 --python "$ROOT/ci/verify-installed.py"
