// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include <algorithm>
#include <cstring>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <fmt/format.h>
#include <fmt/ranges.h>
#include <gtest/gtest.h>

#include "Common/CommonTypes.h"
#include "Common/Crypto/SHA1.h"
#include "Common/Swap.h"

#include "DiscIO/RioGameHash.h"
#include "DiscIO/VolumeDisc.h"

#include "FakeGameDisc.h"

namespace
{
using Status = DiscIO::RioGameHash::HashStatus;

DiscIO::RioGameHash Hash(std::vector<u8> disc, const DiscIO::RioGameHashProgress& progress = {})
{
  const auto volume = DiscIO::CreateDisc(std::make_unique<MemoryBlobReader>(std::move(disc)));
  EXPECT_NE(volume, nullptr);
  return volume ? DiscIO::CalculateRioGameHash(*volume, progress) : DiscIO::RioGameHash{};
}

std::string ToHex(const Common::SHA1::Digest& digest)
{
  return fmt::format("{:02x}", fmt::join(digest, ""));
}
}  // namespace

// If this fails, what gets hashed has changed, so VANILLA_GAME_HASH in RioGameHash.cpp is out of
// date too. Generate both again.
TEST(RioGameHash, HashIsStable)
{
  const DiscIO::RioGameHash hash = Hash(FakeDisc{}.Build());
  ASSERT_EQ(hash.status, Status::Complete);
  EXPECT_EQ(ToHex(hash.game_hash), "c32156d2274f2c81a6d5a8f3c1f79a8f454baa21");
}

TEST(RioGameHash, CodeHashIsDOLThenAaaa)
{
  const FakeDisc disc;
  std::vector<u8> code = disc.DOL();
  code.insert(code.end(), disc.aaaa.begin(), disc.aaaa.end());
  EXPECT_EQ(Hash(disc.Build()).code_hash, Common::SHA1::CalculateDigest(code));
}

TEST(RioGameHash, LayoutDoesNotMatter)
{
  const DiscIO::RioGameHash original = Hash(FakeDisc{}.Build());

  FakeDisc moved;
  moved.dol_offset = 0x8000;
  moved.files_reversed = true;
  const DiscIO::RioGameHash hash = Hash(moved.Build());

  ASSERT_EQ(hash.status, Status::Complete);
  EXPECT_EQ(hash.game_hash, original.game_hash);
  EXPECT_EQ(hash.code_hash, original.code_hash);
}

TEST(RioGameHash, AnyChangedByteCounts)
{
  const DiscIO::RioGameHash original = Hash(FakeDisc{}.Build());

  const auto check = [&](std::vector<u8> FakeDisc::* file, size_t position, bool is_code) {
    SCOPED_TRACE(position);
    FakeDisc disc;
    (disc.*file)[position] ^= 1;
    const DiscIO::RioGameHash hash = Hash(disc.Build());
    ASSERT_EQ(hash.status, Status::Complete);
    EXPECT_NE(hash.game_hash, original.game_hash);
    EXPECT_EQ(hash.code_hash != original.code_hash, is_code);
  };

  check(&FakeDisc::dol_code, 0x3f, true);
  check(&FakeDisc::aaaa, 0, true);
  check(&FakeDisc::aaaa, 0x122, true);
  check(&FakeDisc::music, 0x40, false);
  check(&FakeDisc::zzzz, 0, false);
  check(&FakeDisc::zzzz, 0x3fffff, false);
  check(&FakeDisc::zzzz, 0x400000, false);
  check(&FakeDisc::zzzz, 0x400320, false);
}

TEST(RioGameHash, ChangedApploaderCounts)
{
  std::vector<u8> disc = FakeDisc{}.Build();
  const DiscIO::RioGameHash original = Hash(disc);
  disc[0x2440 + 0x20] ^= 1;
  EXPECT_NE(Hash(disc).game_hash, original.game_hash);
}

TEST(RioGameHash, MadeUpDiscIsNotVanilla)
{
  EXPECT_FALSE(Hash(FakeDisc{}.Build()).IsVanilla());
  EXPECT_FALSE(DiscIO::RioGameHash{}.IsVanilla());
}

TEST(RioGameHash, UnreadableFile)
{
  FakeDisc disc;
  std::vector<u8> data = disc.Build();
  // Point ZZZZ.dat past the end of the disc
  u32 fst_offset;
  std::memcpy(&fst_offset, data.data() + 0x424, sizeof(fst_offset));
  FakeDisc::Write32(&data, Common::swap32(fst_offset) + 4 * 0xc + 4, 0x7fffffff);

  const DiscIO::RioGameHash hash = Hash(data);
  EXPECT_EQ(hash.status, Status::Unreadable);
  EXPECT_FALSE(hash.IsVanilla());
}

TEST(RioGameHash, MissingCodeFile)
{
  FakeDisc disc;
  disc.aaaa_name = "bbbb.dat";
  EXPECT_EQ(Hash(disc.Build()).status, Status::Unreadable);
}

TEST(RioGameHash, ReportsProgress)
{
  const FakeDisc disc;
  const u64 expected_total =
      disc.DOL().size() + disc.aaaa.size() + disc.music.size() + disc.zzzz.size();

  std::vector<u64> steps;
  const DiscIO::RioGameHash hash = Hash(disc.Build(), [&](u64 done, u64 total) {
    EXPECT_EQ(total, expected_total);
    steps.push_back(done);
    return true;
  });

  EXPECT_EQ(hash.status, Status::Complete);
  ASSERT_FALSE(steps.empty());
  EXPECT_EQ(steps.front(), 0u);
  EXPECT_EQ(steps.back(), expected_total);
  EXPECT_TRUE(std::is_sorted(steps.begin(), steps.end()));
}

TEST(RioGameHash, CanBeCancelled)
{
  int calls = 0;
  const DiscIO::RioGameHash hash = Hash(FakeDisc{}.Build(), [&](u64, u64) { return ++calls < 3; });
  EXPECT_EQ(hash.status, Status::Cancelled);
  EXPECT_EQ(calls, 3);
  EXPECT_FALSE(hash.IsVanilla());
}
