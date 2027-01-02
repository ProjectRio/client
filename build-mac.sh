#!/bin/bash
# build-mac.sh: builds the macOS app and makes it ready to ship.
#
#   ./build-mac.sh             for this Mac's own chip, into build/Binaries
#   ./build-mac.sh universal   for Apple silicon and Intel, into build/universal
#
# QT_PATH names the Qt to use, the folder that holds lib/cmake/Qt6. CI uses Qt's official build for
# both. The universal build needs that one, and an Apple silicon Mac. The other falls back to
# Homebrew's Qt, but the app then only runs on this Mac's version of macOS or newer.
set -euo pipefail
cd "$(dirname "$0")"

# The names of the app and the updater.
while IFS='=' read -r key value; do
    case "${key}" in ''|'#'*) ;; *) export "${key}=${value}" ;; esac
done < Tools/package-names.env

NATIVE_ARCH=$(uname -m)
JOBS=$(sysctl -n hw.logicalcpu)
CCACHE=OFF
if command -v ccache > /dev/null; then CCACHE=ON; fi

CHECK_FLAGS=()

if [ "${1:-}" = "universal" ]; then
    ARCHS=(arm64 x86_64)
else
    ARCHS=("${NATIVE_ARCH}")
fi

# For AVI frame dumps. CMake looks where FFMPEG_DIR says.
export FFMPEG_DIR=${FFMPEG_DIR:-${PWD}/build/ffmpeg}
for arch in "${ARCHS[@]}"; do
    if ! lipo "${FFMPEG_DIR}/lib/libavcodec.a" -verify_arch "${arch}" 2>/dev/null; then
        Tools/build-mac-ffmpeg.sh "${FFMPEG_DIR}" "${ARCHS[@]}"
        break
    fi
done

if [ "${#ARCHS[@]}" -gt 1 ]; then
    OUTPUT=build/universal
    : "${QT_PATH:?The universal build needs QT_PATH set to a universal Qt}"
    for arch in "${ARCHS[@]}"; do
        lipo "${QT_PATH}/lib/QtCore.framework/Versions/A/QtCore" -verify_arch "${arch}" \
            || { echo "The Qt in ${QT_PATH} has no ${arch} code"; exit 1; }
    done

    # Mainline's own script builds each half and merges them. It works in folders inside the current
    # one. The CMake prefixes point nowhere so neither half picks up a Homebrew library, which would
    # only have code for one chip.
    mkdir -p build
    CCACHE_FLAG=--no-ccache
    if [ "${CCACHE}" = ON ]; then CCACHE_FLAG=--ccache; fi
    (cd build && python3 ../BuildMacOSUniversalBinary.py -G Ninja "${CCACHE_FLAG}" \
        --distributor "${DISTRIBUTOR}" --dst_app universal \
        --arm64_qt5_path "${QT_PATH}" --x86_64_qt5_path "${QT_PATH}" \
        --arm64_cmake_prefix /var/empty --x86_64_cmake_prefix /var/empty)

    # The merge only warns when it can't combine two files, so look at both halves too.
    for arch in "${ARCHS[@]}"; do
        echo "${arch} half:"
        lipo -archs "build/${arch}/Binaries/${MAC_APP}/Contents/Frameworks/libMoltenVK.dylib"
        lipo "build/${arch}/Binaries/${MAC_APP}/Contents/Frameworks/libMoltenVK.dylib" \
            -verify_arch "${arch}" || { echo "The ${arch} half has no ${arch} MoltenVK"; exit 1; }
    done
else
    OUTPUT=build/Binaries
    if [ -z "${QT_PATH:-}" ]; then
        QT_PATH=$(brew --prefix)
        CHECK_FLAGS+=(--any-macos)
    fi

    CMAKE_FLAGS=(
        -DCMAKE_BUILD_TYPE=Release
        "-DCMAKE_PREFIX_PATH=${QT_PATH}"
        "-DQt6_DIR=${QT_PATH}/lib/cmake/Qt6"
        "-DDISTRIBUTOR=${DISTRIBUTOR}"
        "-DENABLE_CCACHE=${CCACHE}"
        # The same choices as BuildMacOSUniversalBinary.py: libraries from Externals, so nothing
        # from Homebrew ends up in the app, and macOS's own for these three.
        -DUSE_SYSTEM_LIBS=OFF
        -DUSE_SYSTEM_ICONV=ON
        -DUSE_SYSTEM_BZIP2=ON
        -DUSE_SYSTEM_CURL=ON
        # Copies Qt into the app.
        -DPOSTPROCESS_BUNDLE=ON
        # Signing happens at the end of this script. The steps before it would undo CMake's.
        -DMACOS_CODE_SIGNING=OFF
        # No Rust audio backend, the same as in the universal build.
        -DCARGO_BIN=OFF
    )
    if command -v ninja > /dev/null; then CMAKE_FLAGS+=(-G Ninja); fi
    cmake -S . -B build "${CMAKE_FLAGS[@]}"
    cmake --build build --parallel "${JOBS}"
fi

# CMake only prints a line when it can't use FFmpeg, and leaves frame dumping out.
if [ "${#ARCHS[@]}" -gt 1 ]; then BUILDS=("${ARCHS[@]/#/build/}"); else BUILDS=(build); fi
for build in "${BUILDS[@]}"; do
    grep -q "^FFmpeg_LIBRARY_avcodec:FILEPATH=${FFMPEG_DIR}/" "${build}/CMakeCache.txt" \
        || { echo "${build} was built without the FFmpeg in ${FFMPEG_DIR}"; exit 1; }
done

APP="${OUTPUT}/${MAC_APP}"
UPDATER="${OUTPUT}/${MAC_UPDATER}"

# Copying the libraries into the app follows symlinks, so a library known by two names (libfoo.62
# and libfoo.62.28.101) arrives as two full copies, and the app would load both. Keep the
# most specific name as the real file and point the others at it. Frameworks must also have
# Versions/Current and the top-level entries as symlinks, or Gatekeeper calls the app damaged.
echo "Restoring framework symlinks and deduplicating..."
python3 - "${APP}/Contents/Frameworks" <<'PYEOF'
import os, sys, shutil, hashlib

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()

def remove(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)

frameworks = sys.argv[1]

# Pass 1: rebuild proper framework layout (Versions/Current symlink + top-level symlinks).
for entry in sorted(os.listdir(frameworks)):
    if not entry.endswith('.framework'):
        continue
    fw = os.path.join(frameworks, entry)
    versions_dir = os.path.join(fw, 'Versions')
    if not os.path.isdir(versions_dir) or os.path.islink(versions_dir):
        continue

    # Find the actual version directory (anything that isn't "Current" and is a real dir).
    versions = [v for v in sorted(os.listdir(versions_dir)) if v != 'Current' and
                os.path.isdir(os.path.join(versions_dir, v)) and
                not os.path.islink(os.path.join(versions_dir, v))]
    if not versions:
        continue

    current = os.path.join(versions_dir, 'Current')
    if not os.path.islink(current):
        remove(current)
        os.symlink(versions[0], current)
        print(f"  Relinked: {entry}/Versions/Current")

    for child in os.listdir(os.path.join(versions_dir, versions[0])):
        top = os.path.join(fw, child)
        if os.path.islink(top):
            continue
        remove(top)
        os.symlink(os.path.join('Versions', 'Current', child), top)
        print(f"  Relinked: {entry}/{child}")

# Pass 2: dedup the remaining identical files, which are the versioned dylib names. os.walk doesn't
# follow symlinks, so it visits a framework's insides once, through Versions/<X>.
file_hashes = {}
for dp, _, fns in os.walk(frameworks):
    for fn in fns:
        fp = os.path.join(dp, fn)
        if not os.path.islink(fp) and fn.endswith('.dylib'):
            file_hashes.setdefault(sha256(fp), []).append(fp)

for paths in file_hashes.values():
    paths.sort(key=lambda p: len(os.path.basename(p)), reverse=True)
    for dup in paths[1:]:
        target = os.path.relpath(paths[0], os.path.dirname(dup))
        os.unlink(dup)
        os.symlink(target, dup)
        print(f"  Linked: {os.path.relpath(dup, frameworks)} -> {target}")
PYEOF

# Qt's official build has code for both chips. Only the universal app needs that.
if [ "${#ARCHS[@]}" -eq 1 ]; then
    echo "Keeping only ${ARCHS[0]} code..."
    BEFORE=$(du -sk "${APP}" | cut -f1)
    while IFS= read -r -d '' file; do
        FOUND=$(lipo -archs "${file}" 2>/dev/null) || continue
        if [ "${FOUND}" != "${ARCHS[0]}" ]; then
            echo "  ${file#"${APP}/"}: ${FOUND}"
            lipo -thin "${ARCHS[0]}" "${file}" -output "${file}.thin"
            # Written in place so the file keeps its permissions.
            cat "${file}.thin" > "${file}"
            rm "${file}.thin"
        fi
    done < <(find "${APP}/Contents/MacOS" "${APP}/Contents/Frameworks" -type f -print0)
    echo "  $((BEFORE / 1024)) MB -> $(($(du -sk "${APP}" | cut -f1) / 1024)) MB"
fi

# Sign last, from the inside out, because every step above breaks a signature. This is an ad-hoc
# signature ("-"): no certificate or notarization yet.
echo "Signing..."
IDENTITY=${MACOS_CODE_SIGNING_IDENTITY:--}
ENTITLEMENTS=Source/Core/DolphinQt/DolphinEmu.entitlements
if [ -d "${UPDATER}" ]; then
    Tools/mac-codesign.sh "${IDENTITY}" "${UPDATER}"
fi
# Helper programs, which signing the app doesn't reach.
if [ -f "${APP}/Contents/Helpers/dolphin-tool" ]; then
    Tools/mac-codesign.sh "${IDENTITY}" "${APP}/Contents/Helpers/dolphin-tool"
fi
Tools/mac-codesign.sh -e "${ENTITLEMENTS}" "${IDENTITY}" "${APP}"

# A broken app fails the build here instead of shipping.
Tools/check-mac-app.sh ${CHECK_FLAGS[@]+"${CHECK_FLAGS[@]}"} "${APP}" "${ARCHS[@]}"
if [ -d "${UPDATER}" ]; then
    Tools/check-mac-app.sh ${CHECK_FLAGS[@]+"${CHECK_FLAGS[@]}"} "${UPDATER}" "${ARCHS[@]}"
fi
