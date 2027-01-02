// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <gtest/gtest.h>

#include <string>
#include <utility>
#include <vector>

#include "Core/GeckoCode.h"
#include "Core/MSB_NewMatch.h"

namespace
{
// Captain bats fifth. No two lists are in the same order, so they can't be confused.
MSBRoster::Roster MakeRoster(u8 first_character)
{
  MSBRoster::Roster roster;
  roster.name = "Team";
  for (u8 i = 0; i < MSBRoster::PLAYERS_PER_ROSTER; i++)
  {
    MSBRoster::Player& player = roster.players[i];
    player.char_id = first_character + i;
    player.fielding_position = (i * 2 + 3) % 9;
    player.batting_hand = i % 2;
    player.fielding_hand = i % 3 == 0;
    player.superstar = i == 2 || i == 7;
  }
  roster.players[4].char_id = 0;  // Mario
  roster.players[4].captain = true;
  return roster;
}

// The Boot To Match settings in the generated code, from its marker on
std::vector<u8> GetPayload(const MSBQuickMatchGameState& state)
{
  std::vector<u8> bytes;
  for (const auto& code : MSBQuickMatchCodeBuilder::MSB_GenerateQuickMatchSetupGeckoCode(state))
  {
    if (code.name != "Boot To Match (HUD)")
      continue;
    bool found = false;
    for (const auto& line : code.codes)
    {
      for (const u32 word : {line.address, line.data})
      {
        found |= word == 0x52494F42;
        for (int shift = 24; found && shift >= 0; shift -= 8)
          bytes.push_back(static_cast<u8>(word >> shift));
      }
    }
  }
  return bytes;
}
}  // namespace

TEST(MSBNewMatch, StartsAtTheFirstPitch)
{
  const auto state = MSBNewMatch::Create(MakeRoster(10), MakeRoster(20), {.innings = 5});
  ASSERT_TRUE(state);
  EXPECT_TRUE(state->isNewMatch);
  EXPECT_EQ(state->inning, 1u);
  EXPECT_EQ(state->halfInning, 0);
  EXPECT_EQ(state->firstBatter, 0);
  EXPECT_EQ(state->inningsSelected, 5);

  const std::vector<u8> payload = GetPayload(*state);
  ASSERT_GE(payload.size(), 336u);
  EXPECT_EQ(payload[90], 1);  // apply_state
  EXPECT_EQ(payload[91], 1);  // inning
  for (const size_t i : {92, 94, 95, 96, 97, 98, 99, 100, 103})
    EXPECT_EQ(payload[i], 0) << i;  // half, score, count and star chance
  // Logos and stars are left to the game
  for (const size_t i : {80, 81, 101, 102})
    EXPECT_EQ(payload[i], 0xFF) << i;
  EXPECT_EQ(payload[141], 1);  // Both teams start with their leadoff hitter
  EXPECT_EQ(payload[142], 1);
}

TEST(MSBNewMatch, KeepsTheLineup)
{
  for (const bool player1_is_home : {false, true})
  {
    MSBRoster::Roster rosters[2] = {MakeRoster(10), MakeRoster(20)};
    rosters[1].logo = 7;
    const auto state =
        MSBNewMatch::Create(rosters[0], rosters[1], {.player1_is_home = player1_is_home});
    ASSERT_TRUE(state);
    const std::vector<u8> payload = GetPayload(*state);
    ASSERT_GE(payload.size(), 336u);
    EXPECT_EQ(payload[83], player1_is_home ? 1 : 0);
    EXPECT_EQ(payload[80], 0xFF);
    EXPECT_EQ(payload[81], 7);

    for (int team = 0; team < 2; team++)
    {
      const int side = player1_is_home ? 1 - team : team;
      EXPECT_EQ(payload[4 + team], 0);   // Captain's character
      EXPECT_EQ(payload[78 + team], 4);  // and place in the order
      EXPECT_EQ(payload[6 + team * 9], 0);
      for (int i = 0; i < 9; i++)
      {
        const MSBRoster::Player& player = rosters[team].players[i];
        EXPECT_EQ(payload[105 + side * 9 + i], *player.char_id);
        EXPECT_EQ(payload[123 + side * 9 + i], *player.fielding_position);
        EXPECT_EQ(payload[143 + team * 9 + i], *player.fielding_hand);
        EXPECT_EQ(payload[161 + team * 9 + i], *player.batting_hand);
        EXPECT_EQ(payload[179 + team * 9 + i], player.superstar ? 1 : 0);
      }
    }
  }
}

TEST(MSBNewMatch, StandsInForAMissingCaptain)
{
  const auto get_captain = [](const MSBRoster::Roster& roster) {
    const auto state = MSBNewMatch::Create(MakeRoster(20), roster, {});
    EXPECT_TRUE(state);
    const std::vector<u8> payload = state ? GetPayload(*state) : std::vector<u8>(336);
    // The character for the logo and chemistry, and the captain's place in the order
    return std::vector<u8>{payload.at(5), payload.at(79)};
  };

  MSBRoster::Roster roster = MakeRoster(20);
  roster.players[4].captain = false;
  roster.no_captain = true;
  roster.logo_and_chemistry_char_id = 9;
  EXPECT_EQ(get_captain(roster), (std::vector<u8>{9, 0}));
  // Skips players with captain star moves
  roster.players[0].char_id = 1;
  roster.players[1].char_id = 2;
  EXPECT_EQ(get_captain(roster), (std::vector<u8>{9, 2}));
  // Unless they all have them
  for (MSBRoster::Player& player : roster.players)
    player.char_id = 0;
  EXPECT_EQ(get_captain(roster), (std::vector<u8>{9, 0}));
}

// The game matches the draft to the batting order by character, so copies need the same order in
// both
TEST(MSBNewMatch, CopiesOfTheCaptainKeepTheirPositions)
{
  MSBRoster::Roster roster = MakeRoster(10);
  roster.players[1].char_id = 0;
  roster.players[6].char_id = 0;
  const auto state = MSBNewMatch::Create(roster, roster, {});
  ASSERT_TRUE(state);

  std::vector<u8> positions;
  for (int i = 0; i < 9; i++)
  {
    if (state->rosterCharP1BySlot[i] == 0)
      positions.push_back(*state->positionByRosterSlotP1[i]);
  }
  EXPECT_EQ(state->rosterCharP1BySlot[0], 0);
  EXPECT_EQ(positions, (std::vector<u8>{*roster.players[1].fielding_position,
                                        *roster.players[4].fielding_position,
                                        *roster.players[6].fielding_position}));
  EXPECT_EQ(state->captainPositionP1, *roster.players[4].fielding_position);

  // With no captain, the draft is in batting order
  roster.players[4].captain = false;
  roster.no_captain = true;
  roster.logo_and_chemistry_char_id = 9;
  const auto no_captain = MSBNewMatch::Create(roster, roster, {});
  ASSERT_TRUE(no_captain);
  for (int i = 0; i < 9; i++)
  {
    EXPECT_EQ(no_captain->rosterCharP1BySlot[i], *roster.players[i].char_id);
    EXPECT_EQ(no_captain->positionByRosterSlotP1[i], *roster.players[i].fielding_position);
  }
}

TEST(MSBNewMatch, NeedsCompleteRostersAndValidSettings)
{
  const MSBRoster::Roster roster = MakeRoster(10);
  MSBRoster::Roster incomplete = roster;
  incomplete.players[3].char_id.reset();
  EXPECT_FALSE(MSBNewMatch::Create(incomplete, roster, {}));
  EXPECT_FALSE(MSBNewMatch::Create(roster, incomplete, {}));
  MSBRoster::Roster newer = roster;
  newer.format = MSBRoster::CURRENT_FORMAT + 1;
  EXPECT_FALSE(MSBNewMatch::Create(roster, newer, {}));

  EXPECT_TRUE(MSBNewMatch::Create(roster, roster, {}));
  EXPECT_FALSE(MSBNewMatch::Create(roster, roster, {.stadium = 6}));
  EXPECT_FALSE(MSBNewMatch::Create(roster, roster, {.innings = 0}));
  EXPECT_FALSE(MSBNewMatch::Create(roster, roster, {.player2_port = 1}));
}

TEST(MSBNewMatch, SetsWhoTheCpuPlaysForAndItsLevels)
{
  const MSBRoster::Roster roster = MakeRoster(10);
  const auto get_players = [&](const MSBNewMatch::Settings& settings) {
    const auto state = MSBNewMatch::Create(roster, roster, settings);
    EXPECT_TRUE(state);
    const std::vector<u8> payload = GetPayload(*state);
    // Whether player 2 is the CPU, whether both are, and the levels
    return std::vector<u8>{payload.at(87), payload.at(336), payload.at(337), payload.at(338)};
  };
  EXPECT_EQ(get_players({}), (std::vector<u8>{0, 0, 0xFF, 0xFF}));
  EXPECT_EQ(get_players({.player2_cpu_level = 0}), (std::vector<u8>{1, 0, 0xFF, 0}));
  EXPECT_EQ(get_players({.player1_cpu_level = 3, .player2_cpu_level = 1}),
            (std::vector<u8>{1, 1, 3, 1}));

  EXPECT_FALSE(MSBNewMatch::Create(roster, roster, {.player2_cpu_level = 4}));
  EXPECT_FALSE(MSBNewMatch::Create(roster, roster, {.player1_cpu_level = 2}));
}

// The HUD file of a team with no captain has a captain who can't be one, which the game can't load
TEST(MSBNewMatch, ResumesATeamWithNoCaptain)
{
  auto state = MSBNewMatch::Create(MakeRoster(20), MakeRoster(20), {});
  ASSERT_TRUE(state);
  state->isNewMatch = false;
  state->captainCharacterP1 = 20;
  state->captainCharacterP2 = 20;
  for (const auto& [id, name] : MSBRoster::GetLogoNames())
  {
    state->logoP1 = id;
    state->logoP2 = 47 - id;
    const std::vector<u8> payload = GetPayload(*state);
    ASSERT_GE(payload.size(), 336u);
    // Logo names start with their captain's name. Bowser Jr.'s is shortened.
    for (const auto& [captain, logo] : {std::pair{payload[4], id}, std::pair{payload[5], 47 - id}})
    {
      const std::string captain_name = MSBRoster::GetCharacterNames().at(captain);
      const std::string& logo_name = MSBRoster::GetLogoNames().at(logo);
      EXPECT_TRUE(MSBRoster::CanBeCaptain(captain));
      EXPECT_TRUE(logo_name.starts_with(captain_name + " ") ||
                  (captain_name == "Bowser Jr" && logo_name.starts_with("Jr ")))
          << captain_name << ", " << logo_name;
    }
  }
}

// A HUD file without stars or logos still resumes with 0, as before
TEST(MSBNewMatch, ResumedMatchesAreUnchanged)
{
  auto state = MSBNewMatch::Create(MakeRoster(10), MakeRoster(20), {});
  ASSERT_TRUE(state);
  state->isNewMatch = false;
  const std::vector<u8> payload = GetPayload(*state);
  ASSERT_GE(payload.size(), 336u);
  for (const size_t i : {80, 81, 101, 102})
    EXPECT_EQ(payload[i], 0) << i;
}
