#!/bin/bash
# build-linux.sh: builds the Linux client into build/Binaries.
set -euo pipefail
cd "$(dirname "$0")"

# The name this build gives itself.
while IFS='=' read -r key value; do
    case "${key}" in ''|'#'*) ;; *) export "${key}=${value}" ;; esac
done < Tools/package-names.env

CCACHE=OFF
if command -v ccache > /dev/null; then CCACHE=ON; fi

cmake -S . -B build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    "-DDISTRIBUTOR=${DISTRIBUTOR}" \
    "-DENABLE_CCACHE=${CCACHE}" \
    "$@"
cmake --build build

# Keeps the user folder next to the program when it's run from here. CMake links the Sys folder in.
touch build/Binaries/portable.txt
