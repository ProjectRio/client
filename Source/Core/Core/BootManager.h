// Copyright 2008 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <memory>
#include <optional>
#include <string>

namespace Core
{
class System;
}
struct BootParameters;
struct WindowSystemInfo;

namespace BootManager
{
bool BootCore(Core::System& system, std::unique_ptr<BootParameters> parameters,
              const WindowSystemInfo& wsi);

// Remembers whether a Mario Superstar Baseball disc is an original copy. If a game mode is on and
// it isn't, returns the reason that it can't boot. BootCore calls this too, and shows the reason.
//
// With a game mode on, this hashes the disc unless BootParameters::Disc::rio_game_hash is set to a
// hash that isn't a saved one. Without a game mode it never hashes, because nothing is blocked or
// uploaded, and tools like Bullpen boot the game many times without the GUI. The stat file's hashes
// are then empty, unless the caller set the hash.
std::optional<std::string> GetRioGameBootError(BootParameters* boot);

// Synchronise Dolphin's configuration with the SYSCONF (which may have changed during emulation),
// and restore settings that were overridden by per-game INIs or for some other reason.
void RestoreConfig();
}  // namespace BootManager
