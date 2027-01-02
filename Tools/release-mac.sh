#!/bin/bash
# Builds a release's macOS app on a maintainer's Mac, for when GitHub has no Mac free to build it.
# See docs/autoupdate_overview.md, "Publishing a release".
#
#   Tools/release-mac.sh 2.3.2                     build the tag, leave the zip in build-release/2.3.2
#   Tools/release-mac.sh 2.3.2 --upload            and add it to the tag's draft release
#   Tools/release-mac.sh 2.3.2 --upload --replace  even if the draft already has one
#   Tools/release-mac.sh --test <commit>           practice on any pushed commit. Never uploads.
#
# That's the Apple silicon app. Add --universal to any of these for the one Intel Macs use.
#
# It builds a fresh copy of the tag from GitHub, never the files in this checkout, with the tag's own
# build scripts and the same Qt as CI. It needs Xcode, and cmake, ninja, gettext and gh from Homebrew,
# plus nasm for --universal.
# It never signs anything: that's still Tools/sign-release.py, once the draft is complete.
set -euo pipefail

REPO=ProjectRio/client
ASSET=Project_Rio_macOS-Apple_silicon.zip
ARCHS=(arm64)
BUILD=()
TOOLS=(cmake ninja msgfmt gh git python3)

die() { echo "error: $*" >&2; exit 1; }
usage() { sed -n '5,10s/^#  *//p' "$0" >&2; exit 2; }

REF= TEST=false UPLOAD=false REPLACE=false
while [ $# -gt 0 ]; do
    case "$1" in
        --test) TEST=true ;;
        --universal)
            ASSET=Project_Rio_macOS-Universal.zip ARCHS=(arm64 x86_64) BUILD=(universal) TOOLS+=(nasm) ;;
        --upload) UPLOAD=true ;;
        --replace) REPLACE=true ;;
        -*) usage ;;
        *) [ -z "${REF}" ] || usage; REF=$1 ;;
    esac
    shift
done
[ -n "${REF}" ] || usage
if "${TEST}" && "${UPLOAD}"; then die "--test builds are never uploaded"; fi
if "${REPLACE}" && ! "${UPLOAD}"; then usage; fi

[ "$(uname -s)-$(uname -m)" = Darwin-arm64 ] || die "this needs an Apple silicon Mac"
for tool in "${TOOLS[@]}"; do
    command -v "${tool}" > /dev/null || die "${tool} isn't installed"
done
xcodebuild -version > /dev/null 2>&1 || die "Xcode isn't installed or selected"

# The draft has to be one that can still be changed. Prints nothing when it's fine.
check_draft() {
    local release
    release=$(gh release view "${REF}" --repo "${REPO}" --json isDraft,assets \
        --jq '(.isDraft | tostring), .assets[].name') \
        || die "there's no draft release for ${REF} yet. The tag's CI run makes it."
    [ "$(head -1 <<< "${release}")" = true ] || die "${REF} is already published"
    if grep -q '^update_manifest\.' <<< "${release}"; then
        die "the ${REF} draft is already signed, and changing it would break the signature"
    fi
    if grep -qxF "${ASSET}" <<< "${release}" && ! "${REPLACE}"; then
        die "the ${REF} draft already has ${ASSET}. Add --replace to swap it for this build."
    fi
}

if "${TEST}"; then
    LABEL="test-${REF//[^A-Za-z0-9._-]/_}"
else
    [[ "${REF}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "${REF} isn't a release tag. For a commit, use --test."
    gh api "repos/${REPO}/git/ref/tags/${REF}" > /dev/null || die "there's no tag ${REF} on GitHub"
    LABEL=${REF}
fi
# Find out now rather than after the build.
if "${UPLOAD}"; then check_draft; fi

COMMIT=$(gh api "repos/${REPO}/commits/${REF}" --jq .sha) || die "GitHub doesn't know ${REF}"

ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK="${ROOT}/build-release"
if [ "${#ARCHS[@]}" -gt 1 ]; then LABEL+=-universal; fi
OUTPUT="${WORK}/${LABEL}"
SOURCE="${OUTPUT}/source"
mkdir -p "${WORK}"
rm -rf "${OUTPUT}"
mkdir "${OUTPUT}"

# Keep the Mac awake until this script ends.
caffeinate -is -w $$ &

echo "Getting ${REF} (${COMMIT}) from GitHub"
git init -q "${SOURCE}"
git -C "${SOURCE}" remote add origin "https://github.com/${REPO}.git"
# The whole history without its files, because the build describes itself by the tags before it.
git -C "${SOURCE}" fetch -q --filter=tree:0 --tags origin "${COMMIT}"
git -C "${SOURCE}" checkout -q --detach "${COMMIT}"
git -C "${SOURCE}" submodule --quiet update --init --recursive --depth 1 --jobs 8
[ "$(git -C "${SOURCE}" rev-parse HEAD)" = "${COMMIT}" ] || die "checked out the wrong commit"

cd "${SOURCE}"
[ -x Tools/package-mac.sh ] || die "${REF} is from before Tools/package-mac.sh, so this can't build it"
if ! "${TEST}"; then
    # The same check as the release job.
    CODE_VERSION=$(sed -n 's/^#define RIO_REV_STR "\(.*\)".*/\1/p' Source/Core/Common/Version.cpp | tr -d '\r')
    [ "${REF#v}" = "${CODE_VERSION}" ] || die "the tag is ${REF}, but RIO_REV_STR is ${CODE_VERSION}"
fi

# Start from a clean environment, so nothing set in this shell changes the build. No ccache either.
clean() {
    env -i HOME="${HOME}" USER="${USER}" TMPDIR="${TMPDIR:-/tmp}" LANG=en_US.UTF-8 \
        PATH="$(dirname "$(command -v cmake)"):/usr/bin:/bin:/usr/sbin:/sbin" \
        ${DEVELOPER_DIR:+"DEVELOPER_DIR=${DEVELOPER_DIR}"} CCACHE_DISABLE=1 "$@"
}
echo "Installing Qt"
QT_PATH=$(clean Tools/install-mac-qt.sh "${WORK}/Qt")
echo "Building. The log is ${OUTPUT}/build.log"
clean QT_PATH="${QT_PATH}" ./build-mac.sh ${BUILD[@]+"${BUILD[@]}"} > "${OUTPUT}/build.log" 2>&1 \
    || { tail -40 "${OUTPUT}/build.log"; die "the build failed"; }
[ -z "$(git status --porcelain --untracked-files=no --ignore-submodules=all)" ] \
    || { git status --short; die "the build changed its own source files"; }
clean Tools/package-mac.sh "${OUTPUT}/${ASSET}" "${ARCHS[@]}"

# What it was built with, for when a release behaves differently from the last one.
{
    echo "${REF} ${COMMIT}"
    sw_vers
    xcodebuild -version
    echo "macOS SDK $(xcrun --show-sdk-version)"
    echo "Qt $(basename "$(dirname "${QT_PATH}")")"
    cmake --version | head -1
    (cd "${OUTPUT}" && shasum -a 256 "${ASSET}")
} | tee "${OUTPUT}/build-info.txt"

# The source and build files take about 3 GB. A failed build keeps them, for looking into.
cd "${OUTPUT}"
rm -rf "${SOURCE}"

if ! "${UPLOAD}"; then
    echo "Done: ${OUTPUT}/${ASSET}"
    if ! "${TEST}"; then echo "Not uploaded. Try it out, then run this again with --upload."; fi
    exit 0
fi

# Someone may have signed or published it during the build.
check_draft
FLAGS=()
if "${REPLACE}"; then FLAGS+=(--clobber); fi
gh release upload "${REF}" "${OUTPUT}/${ASSET}" --repo "${REPO}" ${FLAGS[@]+"${FLAGS[@]}"}
SIZE=$(gh release view "${REF}" --repo "${REPO}" --json assets \
    --jq ".assets[] | select(.name == \"${ASSET}\") | .size")
[ "${SIZE}" = "$(stat -f %z "${OUTPUT}/${ASSET}")" ] || die "the uploaded file is ${SIZE:-0} bytes, not what was built"
echo "Added ${ASSET} to the ${REF} draft. Next: sign it with Tools/sign-release.py."
