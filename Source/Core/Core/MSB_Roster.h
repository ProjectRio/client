// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <cstddef>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <picojson.h>

#include "Common/CommonTypes.h"

// Saved Mario Superstar Baseball rosters. Each is one JSON file in the Rosters user folder.
//
// A player's keys and values are the ones the stat tracker writes for "Away Roster N" in hud.json,
// which MSB_HUDStateLoader reads. Players are in batting order.
//
// To add a field, read and write it in MSB_Roster.cpp. Older clients keep keys they don't know, so
// CURRENT_FORMAT only has to go up when an older client would misread the file.
namespace MSBRoster
{
constexpr int CURRENT_FORMAT = 1;
constexpr size_t PLAYERS_PER_ROSTER = 9;
constexpr u8 NUM_POSITIONS = 9;

// Unset means not chosen yet: a roster can be saved before it's finished.
struct Player
{
  std::optional<u8> char_id;
  std::optional<u8> fielding_position;  // 0=P 1=C 2=1B 3=2B 4=3B 5=SS 6=LF 7=CF 8=RF
  std::optional<u8> batting_hand;       // 0=right 1=left
  std::optional<u8> fielding_hand;      // 0=right 1=left
  bool superstar = false;
  bool captain = false;

  // Keys this version doesn't know, written back as they were.
  picojson::object unknown_fields;
};

struct Roster
{
  int format = CURRENT_FORMAT;
  std::string id;  // Never changes, so other things can point to a roster that gets renamed.
  std::string name;
  std::optional<u8> logo;  // Unset leaves the choice to the game.
  std::vector<Player> players = std::vector<Player>(PLAYERS_PER_ROSTER);

  picojson::object unknown_fields;

  // Where the roster was loaded from or last saved. Empty for a new one.
  std::string path;

  // Saved by a newer client in a format this one can't read. Only id and name are filled in.
  bool IsReadOnly() const { return format > CURRENT_FORMAT; }
};

enum class ProblemType
{
  NoName,
  MissingCharacters,    // value = how many
  EmptyPosition,        // value = the position
  DuplicatePosition,    // value = the position
  MissingHands,         // value = how many players
  NoCaptain,
  CharacterCantCaptain  // value = the character
};

struct Problem
{
  ProblemType type;
  int value = 0;

  bool operator==(const Problem&) const = default;
};

struct LoadError
{
  std::string path;
  std::string reason;
};

struct LoadResult
{
  std::vector<Roster> rosters;  // Sorted by name
  std::vector<LoadError> errors;
};

std::string ToJson(const Roster& roster);
// On failure, returns nullopt and explains why in error.
std::optional<Roster> FromJson(const std::string& json, std::string* error);

// Everything that keeps a roster from being played. Empty when it's complete.
std::vector<Problem> GetProblems(const Roster& roster);
// Some game modes don't allow duplicates, so this is worth pointing out but isn't a problem.
bool HasDuplicateCharacters(const Roster& roster);

std::string GenerateId();

// Reads every roster in the Rosters folder. Files that can't be read are listed in errors and left
// alone.
LoadResult LoadAll();
// Writes the roster to its own file, giving it an id and a path if it's new.
bool Save(Roster* roster);
bool Delete(const Roster& roster);

const std::map<u8, std::string>& GetCharacterNames();
const std::map<u8, std::string>& GetPositionNames();
const std::map<u32, std::string>& GetLogoNames();
bool CanBeCaptain(u8 char_id);
u8 GetDefaultBattingHand(u8 char_id);
u8 GetDefaultFieldingHand(u8 char_id);
}  // namespace MSBRoster
