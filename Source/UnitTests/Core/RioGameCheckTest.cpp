// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include <cstring>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>
#include <picojson.h>

#include "Common/TagSet.h"

#include "Core/Boot/Boot.h"
#include "Core/BootManager.h"
#include "Core/Core.h"
#include "Core/MSB_StatTracker.h"

#include "DiscIO/RioGameHash.h"
#include "DiscIO/VolumeDisc.h"

#include "../DiscIO/FakeGameDisc.h"

namespace
{
BootParameters MakeBoot(std::vector<u8> data, std::optional<DiscIO::RioGameHash> hash = {})
{
  return BootParameters(
      BootParameters::Disc{"game.iso",
                           DiscIO::CreateDisc(std::make_unique<MemoryBlobReader>(std::move(data))),
                           {},
                           hash});
}

class RioGameCheck : public testing::Test
{
protected:
  void SetUp() override
  {
    Core::SetTagSet(std::nullopt, false);
    // Left over from the last game
    Core::SetRunningGameHash(OriginalRioGameHash());
  }

  void TearDown() override
  {
    Core::SetTagSet(std::nullopt, false);
    Core::SetRunningGameHash(std::nullopt);
  }

  static void ExpectError(BootParameters* boot, const std::string& text)
  {
    const auto error = BootManager::GetRioGameBootError(boot);
    ASSERT_TRUE(error.has_value());
    EXPECT_NE(error->find(text), std::string::npos) << *error;
  }

  static void TurnOnGameMode() { Core::SetTagSet(Tag::TagSet(1, "Test mode", {}, {}), false); }
};
}  // namespace

TEST_F(RioGameCheck, ModifiedGameBootsWithoutGameMode)
{
  BootParameters boot = MakeBoot(FakeDisc{}.Build());
  EXPECT_EQ(BootManager::GetRioGameBootError(&boot), std::nullopt);
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

// Tools like Bullpen boot the game many times without the GUI, which is what sets the hash
TEST_F(RioGameCheck, NothingIsHashedWithoutGameMode)
{
  BootParameters boot = MakeBoot(FakeDisc{}.Build());
  EXPECT_EQ(BootManager::GetRioGameBootError(&boot), std::nullopt);
  EXPECT_FALSE(std::get<BootParameters::Disc>(boot.parameters).rio_game_hash.has_value());
  EXPECT_FALSE(Core::GetRunningGameHash().has_value());

  // A game mode that's picked afterwards doesn't count
  TurnOnGameMode();
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

TEST_F(RioGameCheck, ModifiedGameIsBlockedWithGameMode)
{
  TurnOnGameMode();
  BootParameters boot = MakeBoot(FakeDisc{}.Build());
  ExpectError(&boot, "is modified");
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

TEST_F(RioGameCheck, UnreadableGameIsBlockedWithGameMode)
{
  TurnOnGameMode();
  FakeDisc disc;
  disc.aaaa_name = "bbbb.dat";
  BootParameters boot = MakeBoot(disc.Build());
  ExpectError(&boot, "can't be read");
}

TEST_F(RioGameCheck, OriginalGameBootsWithGameMode)
{
  TurnOnGameMode();
  BootParameters boot = MakeBoot(FakeDisc{}.Build(), OriginalRioGameHash());
  EXPECT_EQ(BootManager::GetRioGameBootError(&boot), std::nullopt);
  EXPECT_TRUE(Core::IsRunningOriginalGame());
}

TEST_F(RioGameCheck, RiivolutionPatchesCountAsModified)
{
  TurnOnGameMode();
  BootParameters boot = MakeBoot(FakeDisc{}.Build(), OriginalRioGameHash());
  boot.riivolution_patches.emplace_back();
  ExpectError(&boot, "is modified");
  EXPECT_FALSE(Core::IsRunningOriginalGame());
  EXPECT_FALSE(Core::GetRunningGameHash().has_value());
}

TEST_F(RioGameCheck, KnownHashIsKeptWithoutGameMode)
{
  BootParameters boot = MakeBoot(FakeDisc{}.Build(), OriginalRioGameHash());
  EXPECT_EQ(BootManager::GetRioGameBootError(&boot), std::nullopt);
  ASSERT_TRUE(Core::GetRunningGameHash().has_value());
  EXPECT_EQ(Core::GetRunningGameHash()->game_hash, OriginalRioGameHash().game_hash);

  // A game mode that's picked afterwards doesn't count
  TurnOnGameMode();
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

// The disc isn't hashed again when its hash is known, because that's slow on a hard drive
TEST_F(RioGameCheck, KnownHashIsUsedWithGameMode)
{
  TurnOnGameMode();
  DiscIO::RioGameHash modified = OriginalRioGameHash();
  modified.game_hash[0] ^= 1;
  BootParameters boot = MakeBoot(FakeDisc{}.Build(), modified);
  ExpectError(&boot, "is modified");
  EXPECT_EQ(std::get<BootParameters::Disc>(boot.parameters).rio_game_hash->game_hash,
            modified.game_hash);
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

TEST_F(RioGameCheck, OtherGamesAreNotChecked)
{
  TurnOnGameMode();
  std::vector<u8> disc = FakeDisc{}.Build();
  std::memcpy(disc.data(), "GFTE01", 6);
  BootParameters boot = MakeBoot(std::move(disc));
  EXPECT_EQ(BootManager::GetRioGameBootError(&boot), std::nullopt);
  EXPECT_FALSE(std::get<BootParameters::Disc>(boot.parameters).rio_game_hash.has_value());
  EXPECT_FALSE(Core::IsRunningOriginalGame());
}

TEST_F(RioGameCheck, StatFileHasHashes)
{
  const auto read = [](bool decoded) {
    StatTracker tracker;
    tracker.init();
    picojson::value json;
    EXPECT_EQ(picojson::parse(json, tracker.getStatJSON(decoded)), "");
    return std::pair(json.get("Code Hash").to_str(), json.get("Game Hash").to_str());
  };
  const std::pair<std::string, std::string> original{"9e2365a54b77493c9a10a59063e52f332f1b4fe7",
                                                     "71445b8b8835f9269d63558922f745b84663de77"};

  Core::SetRunningGameHash(OriginalRioGameHash());
  EXPECT_EQ(read(false), original);
  EXPECT_EQ(read(true), original);

  Core::SetRunningGameHash(std::nullopt);
  EXPECT_EQ(read(false), (std::pair<std::string, std::string>{}));
}
