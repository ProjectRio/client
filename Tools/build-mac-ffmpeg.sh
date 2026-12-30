#!/bin/bash
# Builds the small part of FFmpeg the macOS app needs to dump frames to AVI files, as static
# libraries with code for every given chip.
#
#   build-mac-ffmpeg.sh <output folder> <arch> [<arch>]
#
# Homebrew's FFmpeg won't do. It is built for the macOS it's installed on, so an app that bundles
# it needs that macOS or newer, and it only has code for one chip. This has the same formats as the
# FFmpeg mainline ships for Windows (Externals/FFmpeg-bin).
set -euo pipefail

VERSION=9.1
SHA256=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
OUTPUT=$1
shift

# The same oldest macOS as the app.
ROOT=$(cd "$(dirname "$0")/.." && pwd)
MACOS=$(sed -n 's/^set(RIO_MACOS_MINIMUM_VERSION "\(.*\)")$/\1/p' "${ROOT}/CMakeLists.txt")
: "${MACOS:?No RIO_MACOS_MINIMUM_VERSION in CMakeLists.txt}"

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT
curl -fsSL --retry 5 --retry-all-errors "https://ffmpeg.org/releases/ffmpeg-${VERSION}.tar.xz" \
    -o "${WORK}/ffmpeg.tar.xz"
echo "${SHA256}  ${WORK}/ffmpeg.tar.xz" | shasum -a 256 -c -
tar -xJf "${WORK}/ffmpeg.tar.xz" -C "${WORK}"

for arch in "$@"; do
    echo "Building FFmpeg ${VERSION} for ${arch}, macOS ${MACOS}"
    FLAGS=()
    # The Intel assembly needs an assembler that Xcode doesn't have. It only makes dumping faster.
    if [ "${arch}" = x86_64 ] && ! command -v nasm > /dev/null; then
        echo "No nasm, so the Intel version goes without assembly"
        FLAGS+=(--disable-x86asm)
    fi
    mkdir "${WORK}/${arch}"
    (
        cd "${WORK}/${arch}"
        "../ffmpeg-${VERSION}/configure" \
            --prefix="${WORK}/install-${arch}" \
            --cc="clang -arch ${arch}" \
            --arch="${arch}" \
            --target-os=darwin \
            --enable-cross-compile \
            --extra-cflags="-mmacosx-version-min=${MACOS}" \
            --extra-ldflags="-mmacosx-version-min=${MACOS}" \
            --enable-static \
            --disable-shared \
            --disable-programs \
            --disable-doc \
            --disable-network \
            --disable-autodetect \
            --disable-avdevice \
            --disable-avfilter \
            --disable-everything \
            --enable-muxer=avi \
            --enable-encoder=ffv1 \
            --enable-encoder=mpeg4 \
            --enable-encoder=utvideo \
            --enable-protocol=file \
            ${FLAGS[@]+"${FLAGS[@]}"} > configure.log \
            || { tail -30 configure.log ffbuild/config.log; exit 1; }
        make -j"$(sysctl -n hw.logicalcpu)" INSTALL=/usr/bin/install install-libs install-headers \
            > make.log 2>&1 || { tail -30 make.log; exit 1; }
    )
done

rm -rf "${OUTPUT}"
mkdir -p "${OUTPUT}/lib"
# The headers don't depend on the chip.
cp -R "${WORK}/install-$1/include" "${OUTPUT}/include"
for library in "${WORK}/install-$1"/lib/*.a; do
    name=$(basename "${library}")
    INPUTS=()
    for arch in "$@"; do INPUTS+=("${WORK}/install-${arch}/lib/${name}"); done
    lipo -create "${INPUTS[@]}" -output "${OUTPUT}/lib/${name}"
    echo "${name}: $(lipo -archs "${OUTPUT}/lib/${name}")"
done
cp "${WORK}/ffmpeg-${VERSION}/COPYING.LGPLv2.1" "${OUTPUT}/"
