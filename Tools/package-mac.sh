#!/bin/bash
# Zips the app and the updater that build-mac.sh made, then unpacks the zip and checks what a player
# would get. CI and Tools/release-mac.sh both use this, so their zips are the same.
#
#   package-mac.sh <output .zip> <arch>           the app in build/Binaries
#   package-mac.sh <output .zip> arm64 x86_64     the universal app in build/universal
set -euo pipefail

mkdir -p "$(dirname "$1")"
ZIP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
shift
ARCHS=("$@")
cd "$(dirname "$0")/.."

# The names of the app and the updater.
while IFS='=' read -r key value; do
    case "${key}" in ''|'#'*) ;; *) export "${key}=${value}" ;; esac
done < Tools/package-names.env

# The updater unpacks this over the folder the app is in, so an updater that lives beside the app has
# to be in here too.
CONTENTS=("${MAC_APP}")
case "${MAC_UPDATER}" in "${MAC_APP}"/*) ;; *) CONTENTS+=("${MAC_UPDATER}") ;; esac

rm -f "${ZIP}"
# -y keeps symlinks as symlinks, which the Qt framework layout depends on.
(cd "build/$([ "${#ARCHS[@]}" -gt 1 ] && echo universal || echo Binaries)" && zip -qry "${ZIP}" "${CONTENTS[@]}")

UNPACKED=$(mktemp -d)
trap 'rm -rf "${UNPACKED}"' EXIT
# The updater unpacks with ditto too.
ditto -x -k "${ZIP}" "${UNPACKED}"
APP="${UNPACKED}/${MAC_APP}"
Tools/check-mac-app.sh "${APP}" "${ARCHS[@]}"
Tools/check-mac-app.sh "${UNPACKED}/${MAC_UPDATER}" "${ARCHS[@]}"
python3 Tools/check-no-test-key.py Source/Core/UpdaterCommon/UpdateKeys.h "${ZIP}"
PROGRAM="${APP}/Contents/MacOS/$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "${APP}/Contents/Info.plist")"
for arch in "${ARCHS[@]}"; do
    if arch "-${arch}" /usr/bin/true 2>/dev/null; then
        arch "-${arch}" "${PROGRAM}" --version
    else
        echo "This Mac can't run ${arch} programs, so that code wasn't started."
    fi
done
ls -l "${ZIP}"
