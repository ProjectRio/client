#!/bin/bash
# Zips the app and the updater that build-mac.sh made, then unpacks the zip and checks what a player
# would get. CI and Tools/release-mac.sh both use this, so their zips are the same.
#
#   package-mac.sh <output .zip> <arm64|x86_64>
set -euo pipefail

mkdir -p "$(dirname "$1")"
ZIP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
ARCH=$2
cd "$(dirname "$0")/.."

rm -f "${ZIP}"
# Both bundles have to be in here: the updater lives beside ProjectRio.app, and the auto-updater
# unpacks this archive straight over the directory containing them.
# -y keeps symlinks as symlinks, which the Qt framework layout depends on.
(cd build/Binaries && zip -qry "${ZIP}" "ProjectRio.app" "Project Rio Updater.app")

UNPACKED=$(mktemp -d)
trap 'rm -rf "${UNPACKED}"' EXIT
# The updater unpacks with ditto too.
ditto -x -k "${ZIP}" "${UNPACKED}"
Tools/check-mac-app.sh "${UNPACKED}/ProjectRio.app" "${ARCH}"
Tools/check-mac-app.sh "${UNPACKED}/Project Rio Updater.app" "${ARCH}"
python3 Tools/check-no-test-key.py Source/Core/UpdaterCommon/UpdateKeys.h "${ZIP}"
if arch "-${ARCH}" /usr/bin/true 2>/dev/null; then
    arch "-${ARCH}" "${UNPACKED}/ProjectRio.app/Contents/MacOS/ProjectRio" --version
else
    echo "This Mac can't run ${ARCH} programs, so the app wasn't started."
fi
ls -l "${ZIP}"
