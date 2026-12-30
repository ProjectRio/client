// Copyright 2020 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <string>

#include "Common/CommonTypes.h"

namespace NetPlay
{
struct SyncIdentifier
{
  u64 dol_elf_size = 0;
  std::string game_id;
  u16 revision = 0;
  u8 disc_number = 0;
  bool is_datel = false;

  // This hash is intended to be (but is not guaranteed to be):
  // 1. Identical for discs with no differences that affect netplay/TAS sync
  // 2. Different for discs with differences that affect netplay/TAS sync
  // 3. Much faster than hashing the entire disc
  // The way the hash is calculated may change with updates to Dolphin.
  std::array<u8, 20> sync_hash{};

  // The hash of everything in the game, from DiscIO::RioGameHash. Only set for copies of Mario
  // Superstar Baseball that have been checked, and all zeros otherwise. sync_hash doesn't cover the
  // contents of the game's files, so most mods don't change it.
  std::array<u8, 20> rio_game_hash{};
  // The host's copy is still being checked, so it can't be compared with yet. Copies that never get
  // a hash, like Riivolution mods, are compared without one.
  bool rio_game_is_checking = false;

  bool operator==(const SyncIdentifier&) const = default;
};

// The order of entries in this enum matters, as the lowest value is
// treated as the "best" available option.
enum class SyncIdentifierComparison : u8
{
  SameGame,
  DifferentHash,
  DifferentDiscNumber,
  DifferentRevision,
  DifferentRegion,
  DifferentGame,
  Unknown,
};

}  // namespace NetPlay
