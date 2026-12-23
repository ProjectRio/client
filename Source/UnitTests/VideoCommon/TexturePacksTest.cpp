// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <gtest/gtest.h>

#include <string>
#include <vector>

#include "Common/CommonPaths.h"
#include "Common/Config/Config.h"
#include "Common/FileUtil.h"
#include "Core/Config/GraphicsSettings.h"
#include "Core/ConfigLoaders/BaseConfigLoader.h"
#include "UICommon/UICommon.h"
#include "VideoCommon/TexturePacks.h"

using Packs = std::vector<std::string>;

class TexturePacksTest : public testing::Test
{
protected:
  // The migration runs at most once per process, on the first read of a list. So start the suite
  // from the settings file of an old version, and keep what the migration made of it for the
  // Migration test.
  static void SetUpTestSuite()
  {
    s_old_user_directory = File::GetUserPath(D_USER_IDX);
    s_user_directory = File::CreateTempDir();
    ASSERT_FALSE(s_user_directory.empty());
    UICommon::SetUserDirectory(s_user_directory);
    MakePack("Old Pack", "");
    ASSERT_TRUE(File::CreateFullPath(File::GetUserPath(D_CONFIG_IDX)));
    ASSERT_TRUE(File::WriteStringToFile(File::GetUserPath(F_GFXCONFIG_IDX),
                                        "[Settings]\nTexturePack = Old Pack\n"));

    Config::Init();
    Config::AddLayer(ConfigLoaders::GenerateBaseConfigLoader());

    s_migrated_baseball = GetActiveTexturePacks(TexturePackGame::Baseball);
    s_migrated_golf = GetActiveTexturePacks(TexturePackGame::Golf);
    s_legacy_after_migration = Config::Get(Config::GFX_TEXTURE_PACK);
    s_flat_after_migration = Config::Get(Config::GFX_TEXTURE_PACKS_ACTIVE);
  }

  static void TearDownTestSuite()
  {
    // Shutdown deadlocks if a layer still has something to save.
    Config::Save();
    Config::Shutdown();
    if (!s_user_directory.empty())
      File::DeleteDirRecursively(s_user_directory);
    File::SetUserPath(D_USER_IDX, s_old_user_directory);
  }

  void SetUp() override
  {
    SetActiveTexturePacks(TexturePackGame::Baseball, {});
    SetActiveTexturePacks(TexturePackGame::Golf, {});
  }

  static std::string PackPath(const std::string& name)
  {
    return File::GetUserPath(D_TEXTUREPACKS_IDX) + name;
  }

  static void MakePack(const std::string& name, const std::string& manifest)
  {
    ASSERT_TRUE(File::CreateFullPath(PackPath(name) + DIR_SEP));
    if (!manifest.empty())
    {
      ASSERT_TRUE(File::WriteStringToFile(PackPath(name) + DIR_SEP + "pack.json", manifest));
    }
  }

  static inline std::string s_old_user_directory;
  static inline std::string s_user_directory;
  static inline Packs s_migrated_baseball;
  static inline Packs s_migrated_golf;
  static inline std::string s_legacy_after_migration;
  static inline std::string s_flat_after_migration;
};

TEST_F(TexturePacksTest, Migration)
{
  // The single pack of the oldest versions ends up in both games' lists.
  EXPECT_EQ(s_migrated_baseball, Packs{"Old Pack"});
  EXPECT_EQ(s_migrated_golf, Packs{"Old Pack"});
  EXPECT_EQ(s_legacy_after_migration, "");
  EXPECT_EQ(s_flat_after_migration, "");
}

TEST_F(TexturePacksTest, ListKeepsOrderPerGame)
{
  SetActiveTexturePacks(TexturePackGame::Baseball, {"B", "A", "C"});
  SetActiveTexturePacks(TexturePackGame::Golf, {"G"});

  EXPECT_EQ(Config::Get(Config::GFX_TEXTURE_PACKS_BASEBALL), "B|A|C");
  EXPECT_EQ(Config::Get(Config::GFX_TEXTURE_PACKS_GOLF), "G");
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Baseball), (Packs{"B", "A", "C"}));
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Golf), Packs{"G"});

  // There is no list for "Any"
  SetActiveTexturePacks(TexturePackGame::Any, {"X"});
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Any), Packs{});
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Baseball), (Packs{"B", "A", "C"}));
}

TEST_F(TexturePacksTest, ListIgnoresEmptyEntries)
{
  Config::SetBase(Config::GFX_TEXTURE_PACKS_BASEBALL, std::string("|A||B|"));
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Baseball), (Packs{"A", "B"}));
}

TEST_F(TexturePacksTest, ListLeavesOutPacksOfTheOtherGame)
{
  MakePack("Golf Pack", R"({"name": "Golf Pack", "game": "MGGT"})");
  MakePack("Baseball Pack", R"({"game": "gyqe01"})");
  const Packs all{"Golf Pack", "Purple Theme", "Baseball Pack", "Untagged"};
  SetActiveTexturePacks(TexturePackGame::Baseball, all);
  SetActiveTexturePacks(TexturePackGame::Golf, all);

  // "Purple Theme" comes with Rio and has no pack.json; it's known to be for baseball.
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Baseball),
            (Packs{"Purple Theme", "Baseball Pack", "Untagged"}));
  EXPECT_EQ(GetActiveTexturePacks(TexturePackGame::Golf), (Packs{"Golf Pack", "Untagged"}));
}

TEST_F(TexturePacksTest, DirectoriesFollowTheRunningGame)
{
  MakePack("First", "");
  MakePack("Second", R"({"game": "baseball"})");
  MakePack("Links", R"({"game": "golf"})");
  SetActiveTexturePacks(TexturePackGame::Baseball, {"Second", "Missing", "Links", "First"});
  SetActiveTexturePacks(TexturePackGame::Golf, {"Links", "First"});

  EXPECT_EQ(GetActiveTexturePackDirectories("GYQE01"),
            (Packs{PackPath("Second"), PackPath("First")}));
  EXPECT_EQ(GetActiveTexturePackDirectories("GFTE01"),
            (Packs{PackPath("Links"), PackPath("First")}));
  EXPECT_EQ(GetActiveTexturePackDirectories("GALE01"), Packs{});
  EXPECT_EQ(GetActiveTexturePackDirectories(""), Packs{});
}

TEST_F(TexturePacksTest, OverrideWinsOverManifest)
{
  MakePack("Retagged", R"({"game": "golf"})");
  EXPECT_EQ(ResolvePackGame("Retagged"), TexturePackGame::Golf);

  EXPECT_TRUE(WritePackGameOverride("Retagged", TexturePackGame::Baseball));
  EXPECT_EQ(ReadPackGameOverride("Retagged"), TexturePackGame::Baseball);
  EXPECT_EQ(ResolvePackGame("Retagged"), TexturePackGame::Baseball);

  EXPECT_TRUE(WritePackGameOverride("Retagged", TexturePackGame::Any));
  EXPECT_EQ(ReadPackGameOverride("Retagged"), TexturePackGame::Any);
  EXPECT_EQ(ResolvePackGame("Retagged"), TexturePackGame::Golf);
}

TEST_F(TexturePacksTest, OverrideKeepsOtherKeys)
{
  const std::string directory =
      File::GetUserPath(D_USER_IDX) + "TexturePackOverrides" + DIR_SEP;
  const std::string path = directory + "Stadiums.json";
  ASSERT_TRUE(File::CreateFullPath(directory));
  ASSERT_TRUE(File::WriteStringToFile(path, R"({"category": "Stadium"})"));

  EXPECT_TRUE(WritePackGameOverride("Stadiums", TexturePackGame::Golf));
  EXPECT_EQ(ReadPackGameOverride("Stadiums"), TexturePackGame::Golf);
  EXPECT_TRUE(WritePackGameOverride("Stadiums", TexturePackGame::Any));

  std::string text;
  ASSERT_TRUE(File::ReadFileToString(path, text));
  EXPECT_NE(text.find("\"category\": \"Stadium\""), std::string::npos);
  EXPECT_EQ(text.find("game"), std::string::npos);
}

TEST_F(TexturePacksTest, PathStaysInsideTheTexturePacksFolders)
{
  MakePack("Real", "");
  EXPECT_EQ(ResolveTexturePackPath("Real"), PackPath("Real"));
  EXPECT_EQ(ResolveTexturePackPath("Not There"), "");
  for (const char* name : {"", ".", "..", "../Real", "a/b", "a\\b", "Real|Real", "Re..al"})
    EXPECT_EQ(ResolveTexturePackPath(name), "") << name;
}

TEST_F(TexturePacksTest, GameNames)
{
  for (const char* name : {"baseball", "MSB", "mssb", "GYQ", "gyqe01", "GYQP01"})
    EXPECT_EQ(ParseTexturePackGame(name), TexturePackGame::Baseball) << name;
  for (const char* name : {"Golf", "mggt", "GFT", "GFTE01"})
    EXPECT_EQ(ParseTexturePackGame(name), TexturePackGame::Golf) << name;
  for (const char* name : {"", "melee", "GALE01"})
    EXPECT_EQ(ParseTexturePackGame(name), TexturePackGame::Any) << name;

  EXPECT_EQ(DetectCurrentTexturePackGame("GYQE01"), TexturePackGame::Baseball);
  EXPECT_EQ(DetectCurrentTexturePackGame("GFTE01"), TexturePackGame::Golf);
  EXPECT_EQ(DetectCurrentTexturePackGame("GALE01"), TexturePackGame::Any);
  EXPECT_EQ(DetectCurrentTexturePackGame("GY"), TexturePackGame::Any);

  EXPECT_EQ(TexturePackGameToString(TexturePackGame::Baseball), "baseball");
  EXPECT_EQ(TexturePackGameToString(TexturePackGame::Golf), "golf");
  EXPECT_EQ(TexturePackGameToString(TexturePackGame::Any), "");
}
