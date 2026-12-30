// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <functional>
#include <memory>
#include <string>

#include "Common/CommonTypes.h"

struct BootParameters;

// Netplay for Bullpen: two headless emulators on this machine play each other, one hosting and one
// joining, through the client's own netplay code. The lobby runs itself: once both are in and have
// the game, the host starts it.
namespace BullpenNetPlay
{
struct Options
{
  bool host = false;
  u16 port = 0;
  std::string player_name;
  std::string game_path;
  // The host's: resume from the HUD in its user folder with Fast Reset, and Disable Replays
  bool from_hud = false;
  // Everyone's: a Quick Match file (Bullpen::LoadQuickMatch). The host turns Quick Match on with its
  // settings, and each player sends the roster of the side they play and readies up
  std::string quick_match_path;
  bool no_replays = false;
  // The host's: Auto Golf Mode, as in the client's netplay window, instead of Fair Input Delay
  bool golf = false;
  // Called from any thread when the netplay session ends
  std::function<void()> on_end;
};

// Host thread. Waits in the lobby and returns what to boot, or null with a message on stderr
std::unique_ptr<BootParameters> Join(Options options);
// Host thread, before the core stops: lets go of the inputs the game may be waiting for
void Stop();
// Host thread, after the core has stopped
void Shutdown();
}  // namespace BullpenNetPlay
