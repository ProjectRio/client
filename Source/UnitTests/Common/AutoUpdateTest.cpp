// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <algorithm>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include "UICommon/AutoUpdate.h"

using Platform = AutoUpdateChecker::Platform;

// The asset a client on `platform` installs from: the highest score, and the first one on a tie.
static std::string PickAsset(const std::vector<std::string>& names, Platform platform)
{
  int best_score = 0;
  std::string best;
  for (const std::string& name : names)
  {
    const int score = AutoUpdateChecker::ScoreAssetName(name, platform);
    if (score > best_score)
    {
      best_score = score;
      best = name;
    }
  }
  return best;
}

TEST(AutoUpdate, ParseVersion)
{
  EXPECT_EQ(AutoUpdateChecker::ParseVersion("2.3.0"), (std::vector<u32>{2, 3, 0}));
  EXPECT_EQ(AutoUpdateChecker::ParseVersion("v2.10"), (std::vector<u32>{2, 10}));
  EXPECT_EQ(AutoUpdateChecker::ParseVersion("V2"), (std::vector<u32>{2}));

  for (const char* const version : {"", "v", "vv2.3", "2.3.1-hotfix", "2.0x3", "2.4294967296"})
  {
    EXPECT_FALSE(AutoUpdateChecker::ParseVersion(version)) << version;
  }
}

TEST(AutoUpdate, IsNewerVersion)
{
  EXPECT_TRUE(AutoUpdateChecker::IsNewerVersion("2.3.1", "2.3.0"));
  EXPECT_TRUE(AutoUpdateChecker::IsNewerVersion("2.3.0.1", "2.3.0"));
  EXPECT_TRUE(AutoUpdateChecker::IsNewerVersion("2.10", "2.9"));
  EXPECT_TRUE(AutoUpdateChecker::IsNewerVersion("v2.3.1", "2.3.0"));

  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.3.0", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.3", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("v2.3.0", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.2.9", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.9", "2.10"));
}

TEST(AutoUpdate, UnparseableVersionIsNeverNewer)
{
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.3.1-hotfix", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("9.9.9-hotfix", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("2.3.1", "2.3.0-hotfix"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("latest", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsNewerVersion("", "2.3.0"));
}

TEST(AutoUpdate, IsSameVersion)
{
  EXPECT_TRUE(AutoUpdateChecker::IsSameVersion("2.3", "2.3.0"));
  EXPECT_TRUE(AutoUpdateChecker::IsSameVersion("2.3.0", "2.3"));
  EXPECT_TRUE(AutoUpdateChecker::IsSameVersion("v2.3.0", "2.3.0"));
  EXPECT_TRUE(AutoUpdateChecker::IsSameVersion("2.3.0", "v2.3"));

  EXPECT_FALSE(AutoUpdateChecker::IsSameVersion("2.3.1", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsSameVersion("2.3.0.1", "2.3.0"));
  EXPECT_FALSE(AutoUpdateChecker::IsSameVersion("2.3.1-hotfix", "2.3.1"));
  EXPECT_FALSE(AutoUpdateChecker::IsSameVersion("2.3.1-hotfix", "2.3.1-hotfix"));
}

TEST(AutoUpdate, PicksTheAssetForEachPlatform)
{
  std::vector<std::string> names = {
      "Project_Rio_Windows.zip",
      "Project_Rio_Windows_Installer.exe",
      "Project_Rio_Windows_ARM64.zip",
      "Project_Rio_Windows_ARM64_Installer.exe",
      "Project_Rio_macOS-Apple_silicon.zip",
      "Project_Rio_macOS-Universal.zip",
      "Project_Rio_Linux.AppImage",
      "Project_Rio_SteamOS.flatpak",
      "update_manifest.json",
      "update_manifest.sig",
  };

  // GitHub decides the order of a release's assets, so check both ways round.
  for (int i = 0; i < 2; ++i)
  {
    EXPECT_EQ(PickAsset(names, Platform::WindowsX64), "Project_Rio_Windows.zip");
    EXPECT_EQ(PickAsset(names, Platform::WindowsARM64), "Project_Rio_Windows_ARM64.zip");
    EXPECT_EQ(PickAsset(names, Platform::MacAppleSilicon), "Project_Rio_macOS-Apple_silicon.zip");
    // Also the Intel half of the universal build, and Intel installs of 2.3.0, whose releases had
    // an asset of their own.
    EXPECT_EQ(PickAsset(names, Platform::MacIntel), "Project_Rio_macOS-Universal.zip");
    EXPECT_EQ(PickAsset(names, Platform::Other), "");
    std::ranges::reverse(names);
  }
}

TEST(AutoUpdate, PicksTheFallbackAsset)
{
  // The installer, for a release without a zip.
  const std::vector<std::string> installers = {"Project_Rio_Windows_ARM64_Installer.exe",
                                               "Project_Rio_Windows_Installer.exe"};
  EXPECT_EQ(PickAsset(installers, Platform::WindowsX64), "Project_Rio_Windows_Installer.exe");
  EXPECT_EQ(PickAsset(installers, Platform::WindowsARM64),
            "Project_Rio_Windows_ARM64_Installer.exe");

  // Never a build for the wrong processor.
  EXPECT_EQ(PickAsset({"Project_Rio_Windows.zip"}, Platform::WindowsARM64), "");
  EXPECT_EQ(PickAsset({"Project_Rio_Windows_ARM64.zip"}, Platform::WindowsX64), "");
  EXPECT_EQ(PickAsset({"Project_Rio_macOS-Apple_silicon.zip"}, Platform::MacIntel), "");
  EXPECT_EQ(PickAsset({"Project_Rio_macOS-Intel.zip"}, Platform::MacAppleSilicon), "");

  EXPECT_EQ(PickAsset({"Project_Rio_macOS-Universal.zip"}, Platform::MacAppleSilicon),
            "Project_Rio_macOS-Universal.zip");
  EXPECT_EQ(PickAsset({"Project_Rio_macOS-Universal.zip", "Project_Rio_macOS-Intel.zip"},
                      Platform::MacIntel),
            "Project_Rio_macOS-Intel.zip");
}
