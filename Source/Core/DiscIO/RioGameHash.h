// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <functional>
#include <string_view>

#include "Common/CommonTypes.h"
#include "Common/Crypto/SHA1.h"

namespace DiscIO
{
class Volume;

// The only game that Project Rio checks
bool IsMarioSuperstarBaseball(std::string_view game_id);

// Tells an original copy of Mario Superstar Baseball from a modified one. Only what's in the game
// counts, not how it's stored, so an ISO, RVZ, NKit image and extracted folder of the same game
// all give the same hashes.
struct RioGameHash
{
  // Not called Status, because that's a macro in X11's headers on Linux
  enum class HashStatus
  {
    Complete,
    Unreadable,  // Part of the game is missing or can't be read. The hashes aren't filled in.
    Cancelled,   // The progress callback stopped it. The hashes aren't filled in.
  };

  HashStatus status = HashStatus::Unreadable;
  // Everything in the game: Volume::GetSyncHash plus the contents of every file.
  Common::SHA1::Digest game_hash{};
  // Only the game's code: main.dol, then aaaa.dat.
  Common::SHA1::Digest code_hash{};

  // The one place that decides what counts as a modified game.
  bool IsVanilla() const;
};

// Called as the game's files are read. Return false to stop.
using RioGameHashProgress = std::function<bool(u64 bytes_done, u64 bytes_total)>;

// This function is slow, because it reads the whole game. Like Volume::Read, it must not run while
// another thread is reading from the same volume.
RioGameHash CalculateRioGameHash(const Volume& volume, const RioGameHashProgress& progress = {});
}  // namespace DiscIO
