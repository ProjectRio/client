#!/bin/bash
# Checks that a finished macOS app would run on someone else's Mac.
# Usage: check-mac-app.sh [--any-macos] <path to the .app> <arch> [<arch>]
#
# - Every program and library in it has code for exactly the given chips.
# - The app and any app inside it (the updater) say they need RIO_MACOS_MINIMUM_VERSION, from
#   CMakeLists.txt. The updater refuses an update on an older Mac by reading that from Info.plist.
#   The programs were built for exactly that macOS, and no library needs a newer one, for each chip.
#   --any-macos skips this, for an app that uses Homebrew's Qt and only has to run on the Mac that
#   built it.
# - Every library one of them needs is in the app or part of macOS.
# - The signature is valid, for the app and everything inside it.
set -euo pipefail

ANY_MACOS=false
if [ "$1" = --any-macos ]; then ANY_MACOS=true; shift; fi
APP=${1%/}
shift
WANTED=$(printf '%s\n' "$@" | sort | xargs)
PROBLEMS=0
problem() { echo "PROBLEM: $*"; PROBLEMS=$((PROBLEMS + 1)); }

EXECUTABLE=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "${APP}/Contents/Info.plist")
[ -x "${APP}/Contents/MacOS/${EXECUTABLE}" ] || problem "no program at Contents/MacOS/${EXECUTABLE}"

MINIMUM=$(sed -n 's/^set(RIO_MACOS_MINIMUM_VERSION "\(.*\)")$/\1/p' "$(dirname "$0")/../CMakeLists.txt")
[ -n "${MINIMUM}" ] || problem "no RIO_MACOS_MINIMUM_VERSION in CMakeLists.txt"
if ! "${ANY_MACOS}"; then
    while IFS= read -r -d '' plist; do
        STATED=$(/usr/libexec/PlistBuddy -c 'Print :LSMinimumSystemVersion' "${plist}" 2>/dev/null || true)
        echo "${plist#"${APP}/"} says macOS ${STATED:-?}"
        [ "${STATED}" = "${MINIMUM}" ] \
            || problem "${plist#"${APP}/"} says macOS '${STATED}', but CMakeLists.txt says ${MINIMUM}"
    done < <(find "${APP}" -path '*.app/Contents/Info.plist' -print0)
fi
is_newer() {  # is_newer <a> <b>: whether version a is newer than b
    awk -v a="$1" -v b="$2" 'BEGIN {split(a, x, "."); split(b, y, ".");
        for (i = 1; i <= 3; i++) if (x[i] + 0 != y[i] + 0) exit !(x[i] + 0 > y[i] + 0); exit 1}'
}

COUNT=0
while IFS= read -r -d '' file; do
    ARCHS=$(lipo -archs "${file}" 2>/dev/null) || continue
    COUNT=$((COUNT + 1))
    NAME=${file#"${APP}/"}
    [ "$(tr ' ' '\n' <<< "${ARCHS}" | sort | xargs)" = "${WANTED}" ] \
        || problem "${NAME} has code for ${ARCHS}, not ${WANTED}"

    # One line for each chip it has code for.
    MINOS=$(vtool -show-build "${file}" 2>/dev/null | awk '
        $1 == "cmd" {old = ($2 == "LC_VERSION_MIN_MACOSX")}
        $1 == "minos" || (old && $1 == "version") {print $2}')
    printf '%-14s macOS %-11s %s\n' "${ARCHS}" "$(xargs <<< "${MINOS}")" "${NAME}"
    if ! "${ANY_MACOS}"; then
        [ "$(wc -w <<< "${MINOS}")" -eq "$(wc -w <<< "${ARCHS}")" ] \
            || problem "${NAME} doesn't say which macOS it needs for every chip"
        PROGRAM=false
        if [[ "$(otool -hv "${file}" | tail -n +2)" == *" EXECUTE "* ]]; then PROGRAM=true; fi
        for minos in ${MINOS}; do
            if is_newer "${minos}" "${MINIMUM}"; then
                problem "${NAME} needs macOS ${minos}, but the app says it runs on ${MINIMUM}"
            elif "${PROGRAM}" && is_newer "${MINIMUM}" "${minos}"; then
                problem "${NAME} was built for macOS ${minos}, not ${MINIMUM}"
            fi
        done
    fi

    # An rpath outside the app would make it load whatever is installed on that Mac.
    while read -r rpath; do
        case "${rpath}" in
            @executable_path/*|@loader_path/*|/usr/lib/*) ;;
            *) problem "${NAME} looks for libraries in ${rpath}" ;;
        esac
    done < <(otool -l "${file}" | awk '/LC_RPATH/ {r=1} r && $1 == "path" {print $2; r=0}' | sort -u)

    while read -r library; do
        case "${library}" in
            /usr/lib/*|/System/*) continue ;;
            @executable_path/*) path="${APP}/Contents/MacOS/${library#@executable_path/}" ;;
            @loader_path/*) path="$(dirname "${file}")/${library#@loader_path/}" ;;
            @rpath/*) path="${APP}/Contents/Frameworks/${library#@rpath/}" ;;
            *) problem "${NAME} needs ${library}, which is outside the app"; continue ;;
        esac
        [ -e "${path}" ] || problem "${NAME} needs ${library}, which isn't in the app"
    done < <(otool -L "${file}" | awk '/^\t/ {sub(/ \(compat.*/, ""); sub(/^\t/, ""); print}' | sort -u)
done < <(find "${APP}/Contents" -type f -print0)

[ "${COUNT}" -gt 0 ] || problem "no programs or libraries found"

codesign --verify --strict "${APP}" || problem "the signature isn't valid"
codesign --verify --strict --deep "${APP}" || problem "a signature inside the app isn't valid"

if [ "${PROBLEMS}" -gt 0 ]; then
    echo "${APP}: ${PROBLEMS} problem(s)"
    exit 1
fi
echo "${APP}: ${COUNT} programs and libraries, all ${WANTED}, signature valid"
