#!/bin/bash
# Installs what the Linux client needs to build and test on Ubuntu. main.yml and dolphin-upstream.yml
# both use this, so there is one list. Only what has to come from the system is here. CMake builds the
# rest from Externals.
set -euo pipefail

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    gettext \
    ninja-build \
    pkg-config \
    qt6-base-dev \
    qt6-base-private-dev \
    qt6-svg-dev \
    qt6-xdgdesktopportal-platformtheme \
    libasound2-dev \
    libavcodec-dev \
    libavformat-dev \
    libavutil-dev \
    libbluetooth-dev \
    libcurl4-openssl-dev \
    libegl-dev \
    libevdev-dev \
    libpulse-dev \
    libswresample-dev \
    libswscale-dev \
    libudev-dev \
    libx11-dev \
    libxi-dev \
    libxrandr-dev \
    xvfb
