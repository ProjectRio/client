// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include <atomic>
#include <chrono>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include <gtest/gtest.h>

#include "Common/FileUtil.h"
#include "Common/StringUtil.h"

#include "DiscIO/RioGameHash.h"

#include "UICommon/RioGameHashCache.h"

#include "../DiscIO/FakeGameDisc.h"

namespace
{
using UICommon::RioGameHashCache;
using State = RioGameHashCache::State;
using Status = DiscIO::RioGameHash::HashStatus;

class RioGameHashCacheTest : public testing::Test
{
protected:
  void SetUp() override
  {
    m_directory = File::CreateTempDir();
    ASSERT_FALSE(m_directory.empty());
    m_cache_path = m_directory + "/cache/riogamehash.cache";
    m_game = m_directory + "/My Game \xc3\xa9.iso";
    Write(m_game, "original");
  }

  void TearDown() override
  {
    m_cache.reset();
    File::DeleteDirRecursively(m_directory);
  }

  // Files that contain "original" are original
  void Open()
  {
    m_cache.reset();
    m_cache = std::make_unique<RioGameHashCache>(
        m_cache_path, [this](const std::string&) { ++m_results; },
        [this](const std::string& path, const DiscIO::RioGameHashProgress& progress) {
          ++m_hashes;
          while (m_block)
          {
            if (!progress(0, 1))
              return DiscIO::RioGameHash{Status::Cancelled};
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
          }
          if (m_during_hash)
            m_during_hash();
          std::string contents;
          if (m_unreadable || !File::ReadFileToString(path, contents))
            return DiscIO::RioGameHash{Status::Unreadable};
          DiscIO::RioGameHash hash = OriginalRioGameHash();
          if (contents != "original")
            hash.game_hash = {};
          return hash;
        },
        m_retry_delay);
  }

  static void Write(const std::string& path, std::string_view contents)
  {
    ASSERT_TRUE(File::WriteStringToFile(path, contents));
  }

  static bool WaitFor(const std::function<bool()>& condition)
  {
    for (int i = 0; i < 10000; ++i)
    {
      if (condition())
        return true;
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
  }

  State Check(const std::string& path)
  {
    m_cache->Request(path);
    WaitFor([&] { return m_cache->GetState(path) != State::Unknown; });
    return m_cache->GetState(path);
  }

  std::string m_directory;
  std::string m_cache_path;
  std::string m_game;
  std::atomic<int> m_hashes = 0;
  std::atomic<int> m_results = 0;
  std::atomic<bool> m_block = false;
  std::atomic<bool> m_unreadable = false;
  std::function<void()> m_during_hash;
  std::chrono::milliseconds m_retry_delay = std::chrono::hours(1);
  std::unique_ptr<RioGameHashCache> m_cache;
};
}  // namespace

TEST_F(RioGameHashCacheTest, ResultIsSaved)
{
  const std::string modified = m_directory + "/modified.iso";
  Write(modified, "modified");

  Open();
  EXPECT_EQ(m_cache->GetState(m_game), State::Unknown);
  EXPECT_EQ(Check(m_game), State::Original);
  EXPECT_EQ(Check(modified), State::Modified);
  EXPECT_EQ(m_hashes, 2);

  Open();
  EXPECT_EQ(m_cache->GetState(m_game), State::Unknown);
  EXPECT_EQ(Check(m_game), State::Original);
  EXPECT_EQ(Check(modified), State::Modified);
  EXPECT_EQ(m_hashes, 2);
}

TEST_F(RioGameHashCacheTest, ChangedFileIsHashedAgain)
{
  Open();
  EXPECT_EQ(Check(m_game), State::Original);

  // A different size
  Write(m_game, "modified!");
  EXPECT_EQ(Check(m_game), State::Modified);
  EXPECT_EQ(m_hashes, 2);

  // The same size, with a different time
  Write(m_game, "original!");
  std::filesystem::last_write_time(
      StringToPath(m_game), std::filesystem::file_time_type::clock::now() + std::chrono::hours(1));
  Check(m_game);
  EXPECT_EQ(m_hashes, 3);
}

TEST_F(RioGameHashCacheTest, FileThatChangesDuringTheHashIsHashedAgain)
{
  m_during_hash = [this] {
    if (m_hashes == 1)
      Write(m_game, "modified!");
  };
  Open();
  EXPECT_EQ(Check(m_game), State::Modified);
  EXPECT_EQ(m_hashes, 2);
}

TEST_F(RioGameHashCacheTest, UnreadableIsNotSaved)
{
  m_unreadable = true;
  Open();
  EXPECT_EQ(Check(m_game), State::Unreadable);
  EXPECT_EQ(Check(m_directory + "/missing.iso"), State::Unreadable);

  m_unreadable = false;
  EXPECT_EQ(Check(m_game), State::Original);
}

TEST_F(RioGameHashCacheTest, UnreadableIsTriedAgain)
{
  m_retry_delay = std::chrono::milliseconds(20);
  m_unreadable = true;
  Open();
  EXPECT_EQ(Check(m_game), State::Unreadable);
  ASSERT_TRUE(WaitFor([&] { return m_hashes >= 2; }));
  EXPECT_EQ(m_cache->GetState(m_game), State::Unreadable);
  // Only changes are reported
  EXPECT_EQ(m_results, 1);

  m_unreadable = false;
  EXPECT_TRUE(WaitFor([&] { return m_cache->GetState(m_game) == State::Original; }));
  EXPECT_TRUE(WaitFor([&] { return m_results == 2; }));
}

TEST_F(RioGameHashCacheTest, DamagedCopyIsNotReadForever)
{
  m_retry_delay = std::chrono::milliseconds(1);
  m_unreadable = true;
  Open();
  EXPECT_EQ(Check(m_game), State::Unreadable);
  ASSERT_TRUE(WaitFor([&] { return m_hashes == 6; }));
  std::this_thread::sleep_for(std::chrono::milliseconds(200));
  EXPECT_EQ(m_hashes, 6);
}

TEST_F(RioGameHashCacheTest, PauseStopsHashingButNotSavedResults)
{
  const std::string other = m_directory + "/other.iso";
  Write(other, "original");

  Open();
  EXPECT_EQ(Check(other), State::Original);

  m_block = true;
  m_cache->Request(m_game);
  ASSERT_TRUE(WaitFor([&] { return m_hashes == 2; }));
  m_cache->SetPaused(true);
  EXPECT_EQ(Check(other), State::Original);
  EXPECT_EQ(m_cache->GetState(m_game), State::Unknown);
  EXPECT_EQ(m_hashes, 2);

  m_block = false;
  m_cache->SetPaused(false);
  EXPECT_TRUE(WaitFor([&] { return m_cache->GetState(m_game) == State::Original; }));
  EXPECT_EQ(m_hashes, 3);
}

TEST_F(RioGameHashCacheTest, RemovedAndClearedCopiesGetNoResult)
{
  Open();
  m_block = true;
  m_cache->Request(m_game);
  ASSERT_TRUE(WaitFor([&] { return m_hashes == 1; }));
  m_cache->Remove(m_game);
  m_block = false;

  const std::string other = m_directory + "/other.iso";
  Write(other, "original");
  EXPECT_EQ(Check(other), State::Original);
  EXPECT_EQ(m_cache->GetState(m_game), State::Unknown);

  m_cache->Clear();
  EXPECT_FALSE(File::Exists(m_cache_path));
  EXPECT_EQ(m_cache->GetState(other), State::Unknown);
  EXPECT_EQ(Check(other), State::Original);
  EXPECT_EQ(m_hashes, 3);
}

TEST_F(RioGameHashCacheTest, ClosingStopsTheHash)
{
  Open();
  m_block = true;
  m_cache->Request(m_game);
  ASSERT_TRUE(WaitFor([&] { return m_hashes == 1; }));
  m_cache.reset();
}

TEST_F(RioGameHashCacheTest, StoreSavesOnlyIfTheFileIsUnchanged)
{
  Open();
  const auto stamp = RioGameHashCache::GetFileStamp(m_game);
  ASSERT_TRUE(stamp.has_value());

  m_cache->Store(m_game, stamp, DiscIO::RioGameHash{Status::Cancelled});
  EXPECT_EQ(m_cache->GetState(m_game), State::Unknown);

  m_cache->Store(m_game, stamp, OriginalRioGameHash());
  EXPECT_EQ(m_cache->GetState(m_game), State::Original);
  EXPECT_EQ(Check(m_game), State::Original);
  EXPECT_EQ(m_hashes, 0);

  ASSERT_TRUE(m_cache->GetSavedHash(m_game).has_value());
  EXPECT_EQ(m_cache->GetSavedHash(m_game)->game_hash, OriginalRioGameHash().game_hash);

  Write(m_game, "modified!");
  EXPECT_FALSE(m_cache->GetSavedHash(m_game).has_value());
  m_cache->Request(m_game);
  m_cache->Store(m_game, stamp, OriginalRioGameHash());
  EXPECT_EQ(Check(m_game), State::Modified);
}

TEST_F(RioGameHashCacheTest, DamagedCacheIsIgnored)
{
  Open();
  EXPECT_EQ(Check(m_game), State::Original);
  m_cache.reset();

  std::string contents;
  ASSERT_TRUE(File::ReadFileToString(m_cache_path, contents));
  for (size_t length = 0; length < contents.size() - 1; ++length)
  {
    Write(m_cache_path, contents.substr(0, length));
    m_hashes = 0;
    Open();
    EXPECT_EQ(Check(m_game), State::Original);
    EXPECT_EQ(m_hashes, 1) << length;
  }
}

TEST_F(RioGameHashCacheTest, FolderStampCoversTheWholeGame)
{
  const std::string dol = m_directory + "/game/sys/main.dol";
  const std::string file = m_directory + "/game/files/snd/music.adp";
  ASSERT_TRUE(File::CreateFullPath(dol));
  ASSERT_TRUE(File::CreateFullPath(file));
  Write(dol, "dol");
  Write(file, "music");

  const auto before = RioGameHashCache::GetFileStamp(dol);
  ASSERT_TRUE(before.has_value());
  EXPECT_EQ(RioGameHashCache::GetFileStamp(dol), before);

  Write(file, "longer music");
  EXPECT_NE(RioGameHashCache::GetFileStamp(dol), before);

  EXPECT_FALSE(RioGameHashCache::GetFileStamp(m_directory + "/missing.iso").has_value());
}

TEST(CompareRioGameHash, Results)
{
  using Status = NetPlay::SyncIdentifierComparison;
  const DiscIO::RioGameHash original = OriginalRioGameHash();
  DiscIO::RioGameHash modified = OriginalRioGameHash();
  modified.game_hash[0] ^= 1;

  const auto compare = [&](State state, const std::optional<DiscIO::RioGameHash>& hash) {
    return UICommon::CompareRioGameHash(original.game_hash, state, hash);
  };
  EXPECT_EQ(compare(State::Original, original), Status::SameGame);
  EXPECT_EQ(compare(State::Modified, modified), Status::DifferentHash);
  // A Riivolution mod
  EXPECT_EQ(compare(State::Modified, std::nullopt), Status::DifferentHash);
  EXPECT_EQ(compare(State::Unreadable, std::nullopt), Status::DifferentGame);
  // Not checked yet, or changed since
  EXPECT_EQ(compare(State::Unknown, original), Status::Unknown);
  EXPECT_EQ(compare(State::Original, std::nullopt), Status::Unknown);

  // Two players with the same mod
  EXPECT_EQ(UICommon::CompareRioGameHash(modified.game_hash, State::Modified, modified),
            Status::SameGame);
  EXPECT_EQ(UICommon::CompareRioGameHash(modified.game_hash, State::Original, original),
            Status::DifferentHash);
}

TEST(ChooseLobbyCopy, PicksTheRightCopy)
{
  using Status = NetPlay::SyncIdentifierComparison;
  using UICommon::LobbyCopy;
  constexpr LobbyCopy same{Status::SameGame, State::Original};
  constexpr LobbyCopy modified{Status::DifferentHash, State::Modified};
  constexpr LobbyCopy original{Status::DifferentHash, State::Original};
  constexpr LobbyCopy checking{Status::Unknown, State::Unknown};
  constexpr LobbyCopy golf{Status::DifferentGame, State::Unknown};

  const auto expect = [](const std::vector<LobbyCopy>& copies, bool allow_different, Status status,
                         std::optional<size_t> index) {
    const auto choice = UICommon::ChooseLobbyCopy(copies, allow_different);
    EXPECT_EQ(choice.status, status);
    EXPECT_EQ(choice.index, index);
  };

  for (const bool allow_different : {false, true})
  {
    expect({}, allow_different, Status::DifferentGame, std::nullopt);
    expect({golf}, allow_different, Status::DifferentGame, std::nullopt);
    // The same copy as the host's always wins
    expect({modified, checking, golf, same}, allow_different, Status::SameGame, 3);
  }

  // With a game mode
  expect({golf, modified}, false, Status::DifferentHash, std::nullopt);
  expect({modified, checking}, false, Status::Unknown, std::nullopt);

  // Without one, preferably an original copy
  expect({golf, modified}, true, Status::DifferentHash, 1);
  expect({modified, original, original}, true, Status::DifferentHash, 1);
  expect({golf, modified, checking}, true, Status::Unknown, 1);
}

// Hashes a real file, instead of using the stand-in above
TEST_F(RioGameHashCacheTest, HashesDiscs)
{
  const std::vector<u8> disc = FakeDisc{}.Build();
  Write(m_game, std::string_view(reinterpret_cast<const char*>(disc.data()), disc.size()));

  m_cache = std::make_unique<RioGameHashCache>(m_cache_path, [](const std::string&) {});
  EXPECT_EQ(Check(m_game), State::Modified);
  // Only complete hashes are saved
  EXPECT_TRUE(File::Exists(m_cache_path));
}
