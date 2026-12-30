// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

// Records the memory the stat tracker works from while a game runs, and later runs the tracker on
// the recording with no game, disc or emulation. A game that takes ten seconds to play replays in
// a fraction of one, so a change to the tracker can be checked on every recorded game at once.
//
// A recording holds whole structures of the game (the client lists them, see tracker_memory.py),
// not only the fields the tracker reads today, so a tracker that reads more of them still replays.
// One that reads anything else gets an error naming the address, and needs new recordings.

#pragma once

#include <string>
#include <vector>

#include "Common/CommonTypes.h"

namespace Core
{
class CPUThreadGuard;
}

namespace Bullpen
{
struct MemoryRegion
{
  u32 address = 0;
  u32 size = 0;  // both multiples of 4
};

// Records to a file from the next frame on, until StopRecording. CPU thread, or holding a guard.
bool StartRecording(const std::string& path, std::vector<MemoryRegion> regions);
// Returns how many frames were recorded, or nothing recorded and why not in error
u64 StopRecording(std::string* error);

// CPU thread, around the stat tracker's run each frame. Neither does anything unless recording.
void BeforeTracker(const Core::CPUThreadGuard& guard);
void AfterTracker();

struct ReplayOptions
{
  std::string recording;
  std::string capture_dir;
  std::string hud_path;  // the HUD the recorded game was booted from, for its player names
};
// Runs a new stat tracker over a recording, in place of booting a game. Returns the exit code.
int Replay(const ReplayOptions& options);
}  // namespace Bullpen
