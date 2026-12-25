include(ExternalProject)

set(MOLTENVK_VERSION "v1.2.8")

# Project Rio: mainline builds MoltenVK with its Makefile, whose only macOS target is universal and
# whose projects ask for macOS 10.15. We call xcodebuild directly instead, so that each build only
# compiles the architecture it is for. BuildMacOSUniversalBinary.py sets CMAKE_OSX_ARCHITECTURES for
# each half of the universal build.
if(CMAKE_OSX_ARCHITECTURES)
  string(REPLACE ";" " " MOLTENVK_ARCHS "${CMAKE_OSX_ARCHITECTURES}")
else()
  set(MOLTENVK_ARCHS "${CMAKE_SYSTEM_PROCESSOR}")
endif()

# MoltenVK's Xcode projects ask for macOS 10.15, which Xcode 27 refuses to build ("the range of
# supported deployment target versions is 12.0 to ..."). Build it for the same macOS as the rest of
# Rio instead. XCODE_XCCONFIG_FILE overrides the projects' own setting for every target, including
# the glslang/SPIRV libraries that fetchDependencies builds during the configure step, which
# passes no build settings through to xcodebuild.
# file(CONFIGURE) leaves the file alone when its text is unchanged, so it only marks MoltenVK out of
# date when the deployment target really changes.
set(MOLTENVK_XCCONFIG "${CMAKE_CURRENT_BINARY_DIR}/MoltenVK.xcconfig")
file(CONFIGURE OUTPUT "${MOLTENVK_XCCONFIG}" CONTENT "MACOSX_DEPLOYMENT_TARGET = ${CMAKE_OSX_DEPLOYMENT_TARGET}\n")

set(MOLTENVK_DERIVED_DATA "${CMAKE_CURRENT_BINARY_DIR}/DerivedData")

ExternalProject_Add(MoltenVK
  GIT_REPOSITORY https://github.com/KhronosGroup/MoltenVK.git
  GIT_TAG ${MOLTENVK_VERSION}

  CONFIGURE_COMMAND ${CMAKE_COMMAND} -E env XCODE_XCCONFIG_FILE=${MOLTENVK_XCCONFIG} ${CMAKE_CURRENT_LIST_DIR}/configure.sh <LOG_DIR> <SOURCE_DIR> ${MOLTENVK_VERSION}

  # ExternalProject runs a git update step on every build, and every step after it then runs
  # again: patch.sh resets and re-patches the sources, so Xcode recompiled and relinked MoltenVK
  # on every build. GIT_TAG is a fixed release, so there is nothing to update: a new
  # MOLTENVK_VERSION changes the download step's inputs, which clones it again.
  UPDATE_COMMAND ""

  PATCH_COMMAND ${CMAKE_CURRENT_LIST_DIR}/patch.sh ${PROJECT_SOURCE_DIR}/Externals/MoltenVK/patches/ ${MOLTENVK_VERSION}

  # libMoltenVK.dylib links -lMoltenVK for MoltenVK's static library, but the linker takes the
  # dylib from the last build when it finds one in the same folder, and fails with "can't link a
  # dylib with itself". So build into a known DerivedData folder and delete that dylib first.
  BUILD_COMMAND bash -c "rm -f '${MOLTENVK_DERIVED_DATA}/Build/Products/Release/libMoltenVK.dylib' && XCODE_XCCONFIG_FILE='${MOLTENVK_XCCONFIG}' xcodebuild build -project MoltenVKPackaging.xcodeproj -scheme 'MoltenVK Package (macOS only)' -destination 'generic/platform=macOS' -derivedDataPath '${MOLTENVK_DERIVED_DATA}' ARCHS='${MOLTENVK_ARCHS}' ONLY_ACTIVE_ARCH=NO"
  BUILD_IN_SOURCE ON
  BUILD_BYPRODUCTS <SOURCE_DIR>/Package/Release/MoltenVK/dynamic/dylib/macOS/libMoltenVK.dylib

  INSTALL_COMMAND ""

  LOG_CONFIGURE ON
  LOG_BUILD ON
  LOG_OUTPUT_ON_FAILURE ON
)

# Re-patch when a patch changes, and rebuild when the deployment target does. Without the update
# step running every build, nothing else would notice either.
file(GLOB MOLTENVK_PATCHES CONFIGURE_DEPENDS "${CMAKE_CURRENT_LIST_DIR}/patches/*.patch")
ExternalProject_Add_StepDependencies(MoltenVK patch ${MOLTENVK_PATCHES})
ExternalProject_Add_StepDependencies(MoltenVK configure "${MOLTENVK_XCCONFIG}")
