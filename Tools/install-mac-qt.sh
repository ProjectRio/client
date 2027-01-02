#!/bin/bash
# Installs Qt's official macOS build, the one every released macOS app uses, and prints its path for
# build-mac.sh's QT_PATH. Does nothing if it's already there.
#
#   QT_PATH=$(Tools/install-mac-qt.sh <folder>)
#
# It has code for both chips. 6.12.1 is the first Qt that draws item-view checkboxes (the Gecko, AR
# and Patches lists) on macOS 27 (QTBUG-150017).
set -euo pipefail

VERSION=6.12.1
AQT_VERSION=3.3.0
mkdir -p "$1"
FOLDER=$(cd "$1" && pwd)
QT="${FOLDER}/${VERSION}/macos"

# The marker is written last, so an interrupted download isn't taken for a finished one.
if [ ! -f "${QT}/.rio-complete" ]; then
    rm -rf "${QT}"
    python3 -m venv "${FOLDER}/aqt" >&2
    "${FOLDER}/aqt/bin/pip" install --quiet --disable-pip-version-check "aqtinstall==${AQT_VERSION}" >&2
    # From that folder, because aqt writes a log where it's run.
    (cd "${FOLDER}" && aqt/bin/aqt install-qt mac desktop "${VERSION}" clang_64 --outputdir "${FOLDER}" >&2)
    [ -d "${QT}/lib/cmake/Qt6" ] || { echo "No Qt in ${QT} after installing it" >&2; exit 1; }
    touch "${QT}/.rio-complete"
fi
echo "${QT}"
