#!/bin/bash
# build-appimage.sh: packs the program build-linux.sh made into an AppImage.
#
#   ./build-appimage.sh [output file]    default: build/ProjectRio-Linux.AppImage
set -euo pipefail
cd "$(dirname "$0")"

while IFS='=' read -r key value; do
    case "${key}" in ''|'#'*) ;; *) export "${key}=${value}" ;; esac
done < Tools/package-names.env

OUTPUT=${1:-build/ProjectRio-Linux.AppImage}
ARCH=$(uname -m)
TOOLS=build/linuxdeploy
APPDIR=build/AppDir

# Fixed releases with checksums, because these run as part of a release build.
LINUXDEPLOY_URL="https://github.com/linuxdeploy/linuxdeploy/releases/download/1-alpha-20251107-1/linuxdeploy-${ARCH}.AppImage"
QTPLUG_URL="https://github.com/linuxdeploy/linuxdeploy-plugin-qt/releases/download/1-alpha-20250213-1/linuxdeploy-plugin-qt-${ARCH}.AppImage"
IMAGEPLUG_URL="https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/1-alpha-20250213-1/linuxdeploy-plugin-appimage-${ARCH}.AppImage"
# The start of every AppImage, which unpacks and runs the rest. Without this the plugin downloads
# whatever the newest one is.
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-${ARCH}"
case "${ARCH}" in
    x86_64)
        LINUXDEPLOY_SHA256=c20cd71e3a4e3b80c3483cef793cda3f4e990aca14014d23c544ca3ce1270b4d
        QTPLUG_SHA256=15106be885c1c48a021198e7e1e9a48ce9d02a86dd0a1848f00bdbf3c1c92724
        IMAGEPLUG_SHA256=992d502a248e14ab185448ddf6f6e7d25558cb84d4623c354c3af350c25fccb3
        RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
        ;;
    aarch64)
        LINUXDEPLOY_SHA256=620095110d693282b8ebeb244a95b5e911cf8f65f76c88b4b47d16ae6346fcff
        QTPLUG_SHA256=bf1c24aff6d749b5cf423afad6f15abd4440f81dec1aab95706b25f6667cdcf1
        IMAGEPLUG_SHA256=83c292149274965a865dcd44c135cfca8ba28c6b7de3eb628d4b8b5f248af17c
        RUNTIME_SHA256=00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444
        ;;
    *) echo "No linuxdeploy checksums listed for ${ARCH}"; exit 1 ;;
esac

mkdir -p "${TOOLS}"
fetch() {  # fetch <file> <url> <sha256>: a leftover from an older build is checked too
    if [ ! -e "${TOOLS}/$1" ]; then
        curl -fsSL --retry 5 --retry-all-errors "$2" -o "${TOOLS}/$1"
    fi
    echo "$3  ${TOOLS}/$1" | sha256sum -c -
    chmod +x "${TOOLS}/$1"
}
fetch linuxdeploy "${LINUXDEPLOY_URL}" "${LINUXDEPLOY_SHA256}"
fetch linuxdeploy-plugin-qt "${QTPLUG_URL}" "${QTPLUG_SHA256}"
fetch linuxdeploy-plugin-appimage "${IMAGEPLUG_URL}" "${IMAGEPLUG_SHA256}"
fetch runtime "${RUNTIME_URL}" "${RUNTIME_SHA256}"

# These tools are AppImages. This runs them without FUSE, which CI and containers often lack.
export APPIMAGE_EXTRACT_AND_RUN=1
export QMAKE=${QMAKE:-$(command -v qmake6)}

rm -rf "${APPDIR}" "${OUTPUT}"
mkdir -p "${APPDIR}/apprun-hooks" "$(dirname "${OUTPUT}")"
# Runs before the program starts. See the file.
cp Data/linux-env.sh "${APPDIR}/apprun-hooks/"

"${TOOLS}/linuxdeploy" \
    --appdir "${APPDIR}" \
    -e build/Binaries/dolphin-emu \
    -d "${LINUX_DESKTOP_FILE}" \
    -i "${LINUX_ICON}" \
    --plugin qt

# The program uses the Sys folder next to it when there is one.
cp -rL build/Binaries/Sys "${APPDIR}/usr/bin/Sys"
cp COPYING "${APPDIR}/usr/bin/"
cp -r LICENSES "${APPDIR}/usr/bin/Licenses"

LDAI_OUTPUT=$(realpath -m "${OUTPUT}")
LDAI_RUNTIME_FILE=$(realpath "${TOOLS}/runtime")
export LDAI_OUTPUT LDAI_RUNTIME_FILE
"${TOOLS}/linuxdeploy-plugin-appimage" --appdir "${APPDIR}"
ls -l "${OUTPUT}"
