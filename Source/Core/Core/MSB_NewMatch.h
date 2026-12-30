// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <optional>

#include "Common/CommonTypes.h"
#include "Core/MSB_GenerateQuickMatchSetupGeckoCode.h"
#include "Core/MSB_Roster.h"

// Starts a Mario Superstar Baseball match from two saved rosters, without going through the menus.
//
// It uses Boot To Match, the code Fast Reset resumes games with, but starts at the first pitch.
namespace MSBNewMatch
{
struct Settings
{
  // The stadium select screen's order, not the game's stadium IDs. Toy Field isn't supported.
  u8 stadium = 0;  // 0=Mario 1=Peach 2=Wario 3=Yoshi 4=DK 5=Bowser
  u8 innings = 9;
  bool star_skills = true;
  bool mercy = true;
  bool player1_is_home = false;
  // Set if the CPU plays that team: 0=Special 1=Strong 2=Normal 3=Weak. The CPU can play both teams,
  // but not only player 1's.
  std::optional<u8> player1_cpu_level;
  std::optional<u8> player2_cpu_level;
  u8 player2_port = 2;  // 2-4. Not used against the CPU.

  bool operator==(const Settings&) const = default;
};

// Returns nullopt if either roster isn't complete (see MSBRoster::GetProblems) or a setting is out
// of range.
std::optional<MSBQuickMatchGameState> Create(const MSBRoster::Roster& player1,
                                             const MSBRoster::Roster& player2,
                                             const Settings& settings);
}  // namespace MSBNewMatch
