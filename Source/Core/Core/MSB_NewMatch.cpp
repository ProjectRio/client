// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/MSB_NewMatch.h"

#include <algorithm>
#include <vector>

namespace MSBNewMatch
{
namespace
{
using ByPosition = std::optional<uint8_t>[9];

// MSBQuickMatchGameState keeps each player's team in separate fields
struct TeamFields
{
  std::optional<uint32_t>& captain_character;
  std::optional<uint8_t>& captain_position;
  ByPosition& characters;
  ByPosition& batting_hands;
  ByPosition& fielding_hands;
  ByPosition& superstars;
  ByPosition& draft_characters;
  ByPosition& draft_positions;
  std::optional<uint32_t>& logo;
  std::optional<uint32_t> (&batting_order)[9];
};

void FillTeam(const MSBRoster::Roster& roster, const TeamFields& team)
{
  // The character select screen puts the captain first and the others in the order they're picked.
  // The game then finds the players in the batting order by their characters. So the first player
  // with the captain's character goes here, even if another copy is the captain. Otherwise the
  // copies would swap places on the field. A team with no captain stays in batting order.
  std::vector<const MSBRoster::Player*> draft;
  for (const MSBRoster::Player& player : roster.players)
    draft.push_back(&player);
  const auto captain_player = std::ranges::find(roster.players, true, &MSBRoster::Player::captain);
  if (captain_player != roster.players.end())
  {
    const MSBRoster::Player* first = &*std::ranges::find(roster.players, captain_player->char_id,
                                                         &MSBRoster::Player::char_id);
    std::ranges::stable_partition(
        draft, [first](const MSBRoster::Player* player) { return player == first; });
  }

  for (size_t i = 0; i < MSBRoster::PLAYERS_PER_ROSTER; i++)
  {
    team.draft_characters[i] = draft[i]->char_id;
    team.draft_positions[i] = draft[i]->fielding_position;

    const MSBRoster::Player& player = roster.players[i];
    const u8 position = *player.fielding_position;
    team.batting_order[i] = position;
    team.characters[position] = player.char_id;
    team.batting_hands[position] = player.batting_hand;
    team.fielding_hands[position] = player.fielding_hand;
    team.superstars[position] = player.superstar ? 1 : 0;
  }

  const MSBRoster::Player& captain = roster.players[MSBRoster::GetCaptainIndex(roster)];
  team.captain_character =
      roster.no_captain ? *roster.logo_and_chemistry_char_id : *captain.char_id;
  team.captain_position = *captain.fielding_position;

  if (roster.logo)
    team.logo = *roster.logo;
}
}  // namespace

std::optional<MSBQuickMatchGameState> Create(const MSBRoster::Roster& player1,
                                             const MSBRoster::Roster& player2,
                                             const Settings& settings)
{
  for (const MSBRoster::Roster* roster : {&player1, &player2})
  {
    if (roster->IsReadOnly() || !MSBRoster::GetProblems(*roster).empty())
      return std::nullopt;
  }
  if (settings.stadium > 5 || settings.innings < 1 || settings.innings > 9 ||
      settings.player2_port < 2 || settings.player2_port > 4)
  {
    return std::nullopt;
  }
  if (settings.player1_cpu_level.value_or(0) > 3 || settings.player2_cpu_level.value_or(0) > 3 ||
      (settings.player1_cpu_level && !settings.player2_cpu_level))
  {
    return std::nullopt;
  }

  MSBQuickMatchGameState state;
  state.isNewMatch = true;

  auto& player1_order = settings.player1_is_home ? state.homePositionByBattingOrder :
                                                   state.awayPositionByBattingOrder;
  auto& player2_order = settings.player1_is_home ? state.awayPositionByBattingOrder :
                                                   state.homePositionByBattingOrder;
  FillTeam(player1, {state.captainCharacterP1, state.captainPositionP1, state.charactersP1ByPosition,
                     state.battingHandP1ByPosition, state.fieldingHandP1ByPosition,
                     state.superstarP1ByPosition, state.rosterCharP1BySlot,
                     state.positionByRosterSlotP1, state.logoP1, player1_order});
  FillTeam(player2, {state.captainCharacterP2, state.captainPositionP2, state.charactersP2ByPosition,
                     state.battingHandP2ByPosition, state.fieldingHandP2ByPosition,
                     state.superstarP2ByPosition, state.rosterCharP2BySlot,
                     state.positionByRosterSlotP2, state.logoP2, player2_order});

  state.stadium = settings.stadium;
  state.inningsSelected = settings.innings;
  state.starSkills = settings.star_skills ? 1 : 0;
  state.mercy = settings.mercy ? 1 : 0;
  state.isCpuMatch = settings.player2_cpu_level ? 1 : 0;
  state.cpuVsCpu = settings.player1_cpu_level && settings.player2_cpu_level;
  state.cpuLevelP1 = settings.player1_cpu_level;
  state.cpuLevelP2 = settings.player2_cpu_level;
  state.p2Port = settings.player2_port;

  // The away team's leadoff hitter bats first, with nothing on the board
  state.firstBatter = settings.player1_is_home ? 1 : 0;
  state.inning = 1;
  state.halfInning = 0;
  state.awayBatterRosterLoc = 0;
  state.homeBatterRosterLoc = 0;
  state.awayScore = 0;
  state.homeScore = 0;
  return state;
}
}  // namespace MSBNewMatch
