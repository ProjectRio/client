// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <gtest/gtest.h>

#include <string>

#include "Common/TagSet.h"
#include "Core/NetPlayQuickMatch.h"

using NetPlay::NetPacket;
using NetPlay::QuickMatch;

namespace
{
MSBRoster::Roster MakeRoster(const std::string& name)
{
  MSBRoster::Roster roster;
  roster.name = name;
  for (u8 i = 0; i < MSBRoster::PLAYERS_PER_ROSTER; i++)
  {
    MSBRoster::Player& player = roster.players[i];
    player.char_id = i;
    player.fielding_position = i;
    player.batting_hand = 0;
    player.fielding_hand = 0;
  }
  roster.players[0].captain = true;
  return roster;
}

std::string MakeJson(const std::string& name)
{
  return NetPlay::GetQuickMatchRosterJson(MakeRoster(name));
}

QuickMatch::Players MakePlayers()
{
  QuickMatch::Players players;
  players[0].pid = 1;
  players[0].port = 1;
  players[0].player_name = "Host";
  players[1].pid = 2;
  players[1].port = 3;
  players[1].player_name = "Guest";
  return players;
}

QuickMatch MakeReadyMatch()
{
  QuickMatch match;
  EXPECT_TRUE(match.SetEnabled(true));
  EXPECT_TRUE(match.SetPlayers(MakePlayers()));
  EXPECT_TRUE(match.SetRoster(1, 0, MakeJson("One")));
  EXPECT_TRUE(match.SetRoster(2, 1, MakeJson("Two")));
  EXPECT_TRUE(match.SetReady(1, 0, match.GetRevision(), true));
  EXPECT_TRUE(match.SetReady(2, 1, match.GetRevision(), true));
  EXPECT_EQ(match.GetProblem(), "");
  return match;
}

bool AnyReady(const QuickMatch& match)
{
  return match.GetSide(0).ready || match.GetSide(1).ready;
}
}  // namespace

TEST(NetPlayQuickMatch, UsesThePlayersPorts)
{
  const auto state = MakeReadyMatch().CreateMatch();
  ASSERT_TRUE(state);
  EXPECT_TRUE(state->isNewMatch);
  EXPECT_EQ(state->p2Port, 3);
  EXPECT_EQ(state->isCpuMatch, 0);
}

TEST(NetPlayQuickMatch, ChangesClearBothReadyMarks)
{
  QuickMatch match = MakeReadyMatch();
  MSBRoster::Roster roster = MakeRoster("One");
  roster.players[3].batting_hand = 1;
  EXPECT_TRUE(match.SetRoster(1, 0, NetPlay::GetQuickMatchRosterJson(roster)));
  EXPECT_FALSE(AnyReady(match));

  match = MakeReadyMatch();
  EXPECT_TRUE(match.SetSettings({.innings = 3}));
  EXPECT_FALSE(AnyReady(match));

  match = MakeReadyMatch();
  QuickMatch::Players players = MakePlayers();
  players[1].port = 2;
  EXPECT_TRUE(match.SetPlayers(players));
  EXPECT_FALSE(AnyReady(match));
  EXPECT_TRUE(match.GetSide(1).roster);
}

TEST(NetPlayQuickMatch, SendingTheSameThingChangesNothing)
{
  QuickMatch match = MakeReadyMatch();
  const u32 revision = match.GetRevision();
  EXPECT_FALSE(match.SetRoster(1, 0, MakeJson("One")));
  EXPECT_FALSE(match.SetSettings({}));
  EXPECT_FALSE(match.SetPlayers(MakePlayers()));
  EXPECT_FALSE(match.SetEnabled(true));
  EXPECT_EQ(match.GetRevision(), revision);
  EXPECT_EQ(match.GetProblem(), "");
}

TEST(NetPlayQuickMatch, ReadyOnlyCountsForTheMatchThePlayerSaw)
{
  QuickMatch match = MakeReadyMatch();
  const u32 seen = match.GetRevision();
  EXPECT_TRUE(match.SetRoster(1, 0, MakeJson("Changed")));
  EXPECT_FALSE(match.SetReady(2, 1, seen, true));
  EXPECT_FALSE(match.GetSide(1).ready);
}

TEST(NetPlayQuickMatch, PlayersOnlyControlTheirOwnSide)
{
  QuickMatch match = MakeReadyMatch();
  EXPECT_FALSE(match.SetRoster(2, 0, MakeJson("Stolen")));
  EXPECT_FALSE(match.SetRoster(3, 1, MakeJson("Spectator")));
  EXPECT_FALSE(match.SetRoster(1, 2, MakeJson("No such side")));
  EXPECT_FALSE(match.SetReady(2, 0, match.GetRevision(), false));
  // An empty side has pid 0
  EXPECT_TRUE(match.SetPlayers({}));
  EXPECT_FALSE(match.SetRoster(0, 0, MakeJson("Nobody")));
}

TEST(NetPlayQuickMatch, ANewPlayerDoesntGetTheOldRoster)
{
  QuickMatch match = MakeReadyMatch();
  QuickMatch::Players players = MakePlayers();
  players[1].pid = 4;
  EXPECT_TRUE(match.SetPlayers(players));
  EXPECT_FALSE(match.GetSide(1).roster);
  EXPECT_TRUE(match.GetSide(0).roster);
  EXPECT_NE(match.GetProblem(), "");
}

TEST(NetPlayQuickMatch, RejectsRostersThatCantBePlayed)
{
  QuickMatch match = MakeReadyMatch();
  MSBRoster::Roster unfinished = MakeRoster("One");
  unfinished.players[8].char_id.reset();
  EXPECT_EQ(NetPlay::GetQuickMatchRosterJson(unfinished), "");

  EXPECT_TRUE(match.SetRoster(1, 0, MSBRoster::ToJson(unfinished)));
  EXPECT_FALSE(match.GetSide(0).roster);
  EXPECT_FALSE(match.SetReady(1, 0, match.GetRevision(), true));

  EXPECT_TRUE(match.SetRoster(2, 1, "not json"));
  EXPECT_FALSE(match.GetSide(1).roster);

  EXPECT_FALSE(match.SetRoster(1, 0, MakeJson(std::string(20000, 'x'))));
  EXPECT_FALSE(match.CreateMatch());
}

TEST(NetPlayQuickMatch, SaysWhoTheGameIsWaitingFor)
{
  QuickMatch match = MakeReadyMatch();
  match.SetReady(2, 1, match.GetRevision(), false);
  EXPECT_EQ(match.GetProblem(), "Guest isn't ready for the Quick Match.");
  match.SetReady(1, 0, match.GetRevision(), false);
  EXPECT_EQ(match.GetProblem(), "Host and Guest aren't ready for the Quick Match.");
  match.SetRoster(1, 0, "");
  EXPECT_EQ(match.GetProblem(), "Host hasn't chosen a roster for the Quick Match.");
  match.SetRoster(2, 1, "");
  EXPECT_EQ(match.GetProblem(), "Host and Guest haven't chosen rosters for the Quick Match.");
}

TEST(NetPlayQuickMatch, SuperstarsReachTheMatch)
{
  QuickMatch match = MakeReadyMatch();
  MSBRoster::Roster roster = MakeRoster("Two");
  roster.players[6].superstar = true;
  EXPECT_TRUE(match.SetRoster(2, 1, NetPlay::GetQuickMatchRosterJson(roster)));
  const auto state = match.CreateMatch();
  ASSERT_TRUE(state);
  EXPECT_EQ(state->superstarP2ByPosition[6], 1);
  EXPECT_EQ(state->superstarP2ByPosition[5], 0);
  EXPECT_EQ(state->superstarP1ByPosition[6], 0);
}

TEST(NetPlayQuickMatch, KeepsFieldsFromOtherTools)
{
  MSBRoster::Roster roster = MakeRoster("One");
  roster.unknown_fields["Texture Pack"] = picojson::value(picojson::object{
      {"Name", picojson::value("Valley Test")}, {"SHA256", picojson::value(std::string(64, 'a'))}});
  picojson::object& player = roster.players[2].unknown_fields;
  player["Player ID"] = picojson::value("d6698fee-b67c-4e36-b4f4-ac25e9264b7f");
  player["Player Name"] = picojson::value("Ren\u00e9 \"Ace\"");
  player["Home Uniform"] = picojson::value("White");
  player["Away Uniform"] = picojson::value("Dark blue");
  const std::string json = NetPlay::GetQuickMatchRosterJson(roster);

  QuickMatch match = MakeReadyMatch();
  EXPECT_TRUE(match.SetRoster(1, 0, json));
  NetPacket packet;
  match.Write(packet);
  QuickMatch read;
  ASSERT_TRUE(read.Read(packet));
  ASSERT_TRUE(read.GetSide(0).roster);
  EXPECT_EQ(read.GetSide(0).roster->unknown_fields, roster.unknown_fields);
  EXPECT_EQ(read.GetSide(0).roster->players[2].unknown_fields, roster.players[2].unknown_fields);
  // The lobby compares these before it lets the player ready up
  EXPECT_EQ(NetPlay::GetQuickMatchRosterJson(*read.GetSide(0).roster), json);
}

TEST(NetPlayQuickMatch, DropsFieldsThatMakeTheRosterTooBig)
{
  MSBRoster::Roster roster = MakeRoster("One");
  roster.players[0].unknown_fields["Home Uniform"] = picojson::value(std::string(20000, 'x'));
  EXPECT_EQ(NetPlay::GetQuickMatchRosterJson(roster), MakeJson("One"));

  // Small enough as it arrives, but not once it's indented to send it on
  QuickMatch match = MakeReadyMatch();
  std::string json = MakeJson("Two");
  std::string list = "0";
  for (int i = 0; i < 6000; i++)
    list += ",0";
  json.insert(json.find('{') + 1, "\"List\":[" + list + "],");
  EXPECT_LT(json.size(), 16u * 1024);
  EXPECT_TRUE(match.SetRoster(1, 0, json));
  EXPECT_FALSE(match.GetSide(0).roster);
}

TEST(NetPlayQuickMatch, NothingChangesWhileLocked)
{
  QuickMatch match = MakeReadyMatch();
  match.Lock();
  EXPECT_FALSE(match.SetRoster(1, 0, MakeJson("Late")));
  EXPECT_FALSE(match.SetReady(1, 0, match.GetRevision(), false));
  EXPECT_FALSE(match.SetSettings({.innings = 1}));
  EXPECT_FALSE(match.SetEnabled(false));

  EXPECT_TRUE(match.Unlock());
  EXPECT_FALSE(match.Unlock());
  EXPECT_FALSE(AnyReady(match));
  EXPECT_TRUE(match.SetRoster(1, 0, MakeJson("Next")));
}

TEST(NetPlayQuickMatch, SurvivesAPacket)
{
  QuickMatch match = MakeReadyMatch();
  match.SetSettings({.stadium = 4,
                     .innings = 5,
                     .star_skills = false,
                     .mercy = false,
                     .player1_is_home = true});
  match.SetReady(2, 1, match.GetRevision(), true);
  match.Lock();

  NetPacket packet;
  match.Write(packet);
  QuickMatch read;
  ASSERT_TRUE(read.Read(packet));
  // Nothing is left to read
  u8 extra;
  EXPECT_FALSE(packet >> extra);

  EXPECT_TRUE(read.IsEnabled());
  EXPECT_TRUE(read.IsLocked());
  EXPECT_EQ(read.GetRevision(), match.GetRevision());
  EXPECT_EQ(read.GetSettings(), match.GetSettings());
  for (size_t i = 0; i < QuickMatch::NUM_SIDES; i++)
  {
    EXPECT_EQ(read.GetSide(i).pid, match.GetSide(i).pid);
    EXPECT_EQ(read.GetSide(i).port, match.GetSide(i).port);
    EXPECT_EQ(read.GetSide(i).player_name, match.GetSide(i).player_name);
    EXPECT_EQ(read.GetSide(i).ready, match.GetSide(i).ready);
    EXPECT_EQ(MSBRoster::ToJson(*read.GetSide(i).roster),
              MSBRoster::ToJson(*match.GetSide(i).roster));
  }
}

TEST(NetPlayQuickMatch, NeedsAGameModeThatAllowsIt)
{
  Tag::Tag other;
  other.id = 66;
  other.name = "Quick Match Allowed";  // Only the ID counts
  Tag::Tag allowed;
  allowed.id = 428;
  EXPECT_TRUE(Tag::AllowsQuickMatch(std::nullopt));
  EXPECT_FALSE(Tag::AllowsQuickMatch(Tag::TagSet(1, "Mode", {}, {})));
  EXPECT_FALSE(Tag::AllowsQuickMatch(Tag::TagSet(1, "Mode", {other}, {})));
  EXPECT_TRUE(Tag::AllowsQuickMatch(Tag::TagSet(1, "Mode", {other, allowed}, {})));

  QuickMatch match;
  EXPECT_FALSE(match.SetAllowed(false));
  EXPECT_FALSE(match.SetEnabled(true));
  EXPECT_FALSE(match.IsEnabled());
  EXPECT_FALSE(match.GetProblem().empty());
  EXPECT_FALSE(match.SetAllowed(true));
  EXPECT_TRUE(match.SetEnabled(true));

  match = MakeReadyMatch();
  EXPECT_TRUE(match.SetAllowed(false));
  EXPECT_FALSE(match.IsEnabled());
  EXPECT_FALSE(AnyReady(match));

  // The match that's starting keeps going, but can't be the next one too
  match = MakeReadyMatch();
  match.Lock();
  EXPECT_FALSE(match.SetAllowed(false));
  EXPECT_TRUE(match.IsEnabled());
  EXPECT_TRUE(match.Unlock());
  EXPECT_NE(match.GetProblem(), "");
}

// By the code's own ID. Its version's changes with every update, and its name can too.
TEST(NetPlayQuickMatch, KnowsWhichGameModesNeedACaptain)
{
  const auto parse = [](const std::string& code) {
    picojson::value value;
    EXPECT_EQ(picojson::parse(value, R"({"id": 1, "name": "Mode", "tags": [], "gecko_codes": [)" +
                                         code + "]}"),
              "");
    return Tag::convertPicoJsonTagSet(value);
  };
  const std::string rest = R"("version": "3.2", "code": "04000000 00000000"})";
  EXPECT_TRUE(Tag::AllowsNoCaptain(std::nullopt));

  auto mode = parse(R"({"gecko_code_id": 48, "gecko_code_version_id": 900, "name": "New name",)" + rest);
  ASSERT_TRUE(mode);
  EXPECT_TRUE(Tag::AllowsNoCaptain(mode));

  mode = parse(R"({"gecko_code_id": 7, "gecko_code_version_id": 48, "name": "No Captain Required",)" +
               rest);
  ASSERT_TRUE(mode);
  EXPECT_FALSE(Tag::AllowsNoCaptain(mode));

  mode = parse("");
  ASSERT_TRUE(mode);
  EXPECT_FALSE(Tag::AllowsNoCaptain(mode));
  EXPECT_FALSE(parse(R"({"gecko_code_version_id": 900, "name": "No ID",)" + rest));
}

TEST(NetPlayQuickMatch, RefusesNoCaptainIfTheGameModeNeedsOne)
{
  MSBRoster::Roster roster = MakeRoster("No captain");
  roster.players[0].captain = false;
  roster.players[0].char_id = 20;
  roster.no_captain = true;
  roster.logo_and_chemistry_char_id = 0;
  const std::string json = NetPlay::GetQuickMatchRosterJson(roster);
  ASSERT_FALSE(json.empty());

  QuickMatch match = MakeReadyMatch();
  EXPECT_TRUE(match.SetRoster(2, 1, json));
  EXPECT_TRUE(match.SetReady(1, 0, match.GetRevision(), true));
  EXPECT_TRUE(match.SetReady(2, 1, match.GetRevision(), true));
  EXPECT_EQ(match.GetProblem(), "");
  EXPECT_TRUE(match.CreateMatch());

  // The host changes the Game Mode
  EXPECT_TRUE(match.SetNoCaptainAllowed(false));
  EXPECT_FALSE(match.SetNoCaptainAllowed(false));
  EXPECT_FALSE(AnyReady(match));
  EXPECT_FALSE(match.NeedsCaptain(0));
  EXPECT_TRUE(match.NeedsCaptain(1));
  EXPECT_NE(match.GetProblem().find("Guest"), std::string::npos);
  EXPECT_TRUE(match.SetReady(1, 0, match.GetRevision(), true));
  EXPECT_FALSE(match.SetReady(2, 1, match.GetRevision(), true));

  // The players see it too
  NetPacket packet;
  match.Write(packet);
  QuickMatch read;
  ASSERT_TRUE(read.Read(packet));
  EXPECT_FALSE(read.IsNoCaptainAllowed());
  EXPECT_TRUE(read.NeedsCaptain(1));

  EXPECT_TRUE(match.SetRoster(2, 1, MakeJson("Captain")));
  EXPECT_TRUE(match.SetReady(1, 0, match.GetRevision(), true));
  EXPECT_TRUE(match.SetReady(2, 1, match.GetRevision(), true));
  EXPECT_EQ(match.GetProblem(), "");
}

TEST(NetPlayQuickMatch, RejectsADamagedPacket)
{
  NetPacket full;
  MakeReadyMatch().Write(full);
  NetPacket cut;
  cut.append({full.data(), full.size() / 2});
  QuickMatch match;
  EXPECT_FALSE(match.Read(cut));
  EXPECT_FALSE(match.IsEnabled());
}
