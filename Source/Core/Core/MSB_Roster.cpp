// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/MSB_Roster.h"

#include <algorithm>
#include <array>
#include <filesystem>
#include <set>
#include <string_view>
#include <system_error>
#include <utility>

#include <fmt/format.h>

#include "Common/CommonPaths.h"
#include "Common/FileSearch.h"
#include "Common/FileUtil.h"
#include "Common/Logging/Log.h"
#include "Common/Random.h"
#include "Common/StringUtil.h"
#include "Core/MSB_SafeJson.h"
#include "Core/MSB_StatTracker.h"

namespace MSBRoster
{
namespace
{
constexpr char KEY_FORMAT[] = "Roster Format";
constexpr char KEY_ID[] = "ID";
constexpr char KEY_NAME[] = "Name";
constexpr char KEY_LOGO[] = "Logo";
constexpr char KEY_PLAYERS[] = "Players";
constexpr char KEY_NO_CAPTAIN[] = "No Captain";
constexpr char KEY_LOGO_AND_CHEMISTRY[] = "Logo and Chemistry CharID";

// The stat tracker's names. See "Away Roster N" in StatTracker::getHUDJSON.
constexpr char KEY_CHAR_ID[] = "CharID";
constexpr char KEY_POSITION[] = "Fielding Position";
constexpr char KEY_BATTING_HAND[] = "Batting Hand";
constexpr char KEY_FIELDING_HAND[] = "Fielding Hand";
constexpr char KEY_SUPERSTAR[] = "Superstar";
constexpr char KEY_CAPTAIN[] = "Captain";

constexpr u8 MAX_CHAR_ID = 0x35;
constexpr u8 MAX_LOGO = 0x2F;

// A roster is about 1 KB. Anything near this isn't one.
constexpr u64 MAX_FILE_SIZE = 1024 * 1024;

picojson::value Number(int value)
{
  return picojson::value(static_cast<double>(value));
}

// Takes key out of fields. Leaves out unset if the key is missing, and fails if the value isn't a
// whole number from 0 to max.
bool TakeOptional(picojson::object* fields, const char* key, u8 max, std::optional<u8>* out,
                  std::string* error)
{
  const auto it = fields->find(key);
  if (it == fields->end())
    return true;

  const double number = it->second.is<double>() ? it->second.get<double>() : -1;
  if (!(number >= 0 && number <= max) || number != static_cast<u8>(number))
  {
    *error = fmt::format("\"{}\" has to be a whole number from 0 to {}", key, max);
    return false;
  }

  *out = static_cast<u8>(number);
  fields->erase(it);
  return true;
}

bool TakeFlag(picojson::object* fields, const char* key, bool* out, std::string* error)
{
  std::optional<u8> value;
  if (!TakeOptional(fields, key, 1, &value, error))
    return false;
  *out = value.value_or(0) == 1;
  return true;
}

bool TakeString(picojson::object* fields, const char* key, std::string* out, std::string* error)
{
  const auto it = fields->find(key);
  if (it == fields->end())
    return true;
  if (!it->second.is<std::string>())
  {
    *error = fmt::format("\"{}\" has to be text", key);
    return false;
  }
  *out = it->second.get<std::string>();
  fields->erase(it);
  return true;
}

bool ReadPlayer(const picojson::value& value, Player* player, std::string* error)
{
  if (!value.is<picojson::object>())
  {
    *error = "a player isn't an object";
    return false;
  }

  player->unknown_fields = value.get<picojson::object>();
  picojson::object* fields = &player->unknown_fields;
  return TakeOptional(fields, KEY_CHAR_ID, MAX_CHAR_ID, &player->char_id, error) &&
         TakeOptional(fields, KEY_POSITION, NUM_POSITIONS - 1, &player->fielding_position, error) &&
         TakeOptional(fields, KEY_BATTING_HAND, 1, &player->batting_hand, error) &&
         TakeOptional(fields, KEY_FIELDING_HAND, 1, &player->fielding_hand, error) &&
         TakeFlag(fields, KEY_SUPERSTAR, &player->superstar, error) &&
         TakeFlag(fields, KEY_CAPTAIN, &player->captain, error);
}

picojson::value WritePlayer(const Player& player)
{
  picojson::object fields = player.unknown_fields;
  const auto write = [&fields](const char* key, const std::optional<u8>& value) {
    if (value)
      fields[key] = Number(*value);
  };
  write(KEY_CHAR_ID, player.char_id);
  write(KEY_POSITION, player.fielding_position);
  write(KEY_BATTING_HAND, player.batting_hand);
  write(KEY_FIELDING_HAND, player.fielding_hand);
  fields[KEY_SUPERSTAR] = Number(player.superstar ? 1 : 0);
  fields[KEY_CAPTAIN] = Number(player.captain ? 1 : 0);
  return picojson::value(fields);
}

std::string FileName(const std::string& path)
{
  std::string name;
  std::string extension;
  SplitPath(path, nullptr, &name, &extension);
  return name + extension;
}

std::string FileStem(const std::string& path)
{
  std::string name;
  SplitPath(path, nullptr, &name, nullptr);
  return name;
}

std::string Lowercase(std::string text)
{
  Common::ToLower(&text);
  return text;
}

// The roster's name, changed where a file can't have it. Rosters are shared between computers, so
// this follows Windows's rules everywhere.
std::string FileStemForName(const std::string& name)
{
  if (name.empty())
    return "Roster";

  std::string stem = name;
  for (char& c : stem)
  {
    if (static_cast<unsigned char>(c) < 0x20 ||
        std::string_view("<>:\"/\\|?*").find(c) != std::string_view::npos)
    {
      c = '_';
    }
  }
  // Would be a hidden file on Mac and Linux
  if (stem.front() == '.')
    stem.front() = '_';

  static const std::set<std::string> reserved = {
      "con",  "prn",  "aux",  "nul",  "com1", "com2", "com3", "com4", "com5", "com6", "com7",
      "com8", "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9"};
  if (reserved.contains(Lowercase(stem.substr(0, stem.find('.')))))
    stem.insert(0, "_");
  return stem;
}

// Where a roster with this name belongs: its own file if that already fits, or else one that isn't
// taken. current_path is empty for a new roster.
std::string ChoosePath(const std::string& directory, const std::string& name,
                       const std::string& current_path)
{
  const std::string stem = FileStemForName(name);
  for (int i = 1;; i++)
  {
    const std::string path =
        directory + (i == 1 ? stem : fmt::format("{} ({})", stem, i)) + ".json";
    // Compares the files and not the paths, because changing only a name's case can lead to the same
    // file.
    std::error_code error;
    if (!File::Exists(path) ||
        (!current_path.empty() &&
         std::filesystem::equivalent(StringToPath(path), StringToPath(current_path), error)))
    {
      return path;
    }
  }
}

// Writes next to the file and renames over it, so a crash can't leave half a roster behind.
bool WriteFile(const std::string& path, const std::string& contents)
{
  const std::string temp_path = File::GetTempFilenameForAtomicWrite(path);
  if (!File::WriteStringToFile(temp_path, contents) || !File::RenameSync(temp_path, path))
  {
    ERROR_LOG_FMT(COMMON, "Failed to save the roster {}", path);
    File::Delete(temp_path, File::IfAbsentBehavior::NoConsoleWarning);
    return false;
  }
  return true;
}
}  // namespace

std::string ToJson(const Roster& roster)
{
  picojson::array players;
  for (const Player& player : roster.players)
    players.push_back(WritePlayer(player));

  picojson::object root = roster.unknown_fields;
  root[KEY_FORMAT] = Number(roster.format);
  root[KEY_ID] = picojson::value(roster.id);
  root[KEY_NAME] = picojson::value(roster.name);
  if (roster.logo)
    root[KEY_LOGO] = Number(*roster.logo);
  root[KEY_PLAYERS] = picojson::value(players);
  if (roster.no_captain)
  {
    root[KEY_NO_CAPTAIN] = Number(1);
    if (roster.logo_and_chemistry_char_id)
      root[KEY_LOGO_AND_CHEMISTRY] = Number(*roster.logo_and_chemistry_char_id);
  }
  return picojson::value(root).serialize(true);
}

std::optional<Roster> FromJson(const std::string& json, std::string* error)
{
  picojson::value value;
  const picojson::object* root = MSBSafeJson::ParseObject(json, value);
  if (!root)
  {
    *error = "it isn't valid JSON";
    return std::nullopt;
  }

  Roster roster;
  if (!root->count(KEY_FORMAT) || !MSBSafeJson::TryGetInt(*root, KEY_FORMAT, &roster.format) ||
      roster.format < 1)
  {
    *error = fmt::format("\"{}\" is missing or isn't a number", KEY_FORMAT);
    return std::nullopt;
  }

  roster.unknown_fields = *root;
  picojson::object* fields = &roster.unknown_fields;
  fields->erase(KEY_FORMAT);
  if (!TakeString(fields, KEY_ID, &roster.id, error) ||
      !TakeString(fields, KEY_NAME, &roster.name, error))
  {
    return std::nullopt;
  }
  roster.name = std::string(StripWhitespace(roster.name));

  // Nothing else in a newer format can be relied on.
  if (roster.IsReadOnly())
    return roster;

  if (!TakeOptional(fields, KEY_LOGO, MAX_LOGO, &roster.logo, error) ||
      !TakeFlag(fields, KEY_NO_CAPTAIN, &roster.no_captain, error) ||
      !TakeOptional(fields, KEY_LOGO_AND_CHEMISTRY, MAX_CHAR_ID,
                    &roster.logo_and_chemistry_char_id, error))
  {
    return std::nullopt;
  }

  const auto players = fields->find(KEY_PLAYERS);
  if (players == fields->end() || !players->second.is<picojson::array>())
  {
    *error = fmt::format("\"{}\" is missing or isn't a list", KEY_PLAYERS);
    return std::nullopt;
  }

  const picojson::array& list = players->second.get<picojson::array>();
  if (list.size() > PLAYERS_PER_ROSTER)
  {
    *error = fmt::format("it has {} players, and a roster has {}", list.size(), PLAYERS_PER_ROSTER);
    return std::nullopt;
  }

  // A shorter list leaves the end of the batting order empty.
  for (size_t i = 0; i < list.size(); i++)
  {
    if (!ReadPlayer(list[i], &roster.players[i], error))
      return std::nullopt;
  }
  fields->erase(KEY_PLAYERS);

  const auto captains = std::ranges::count_if(roster.players, &Player::captain);
  if (captains > 1)
  {
    *error = "it has more than one captain";
    return std::nullopt;
  }
  if (captains > 0 && roster.no_captain)
  {
    *error = fmt::format("it has a captain and \"{}\"", KEY_NO_CAPTAIN);
    return std::nullopt;
  }

  return roster;
}

std::optional<std::array<GameTeam, 2>> TeamsFromHud(const std::string& json)
{
  picojson::value value;
  const picojson::object* root = MSBSafeJson::ParseObject(json, value);
  if (!root)
    return std::nullopt;

  picojson::object fields = *root;
  std::array<GameTeam, 2> teams;
  std::string error;
  for (size_t i = 0; i < teams.size(); i++)
  {
    const std::string side = i == 0 ? "Away" : "Home";
    Roster& roster = teams[i].roster;
    bool valid =
        TakeString(&fields, (side + " Player").c_str(), &teams[i].player, &error) &&
        TakeOptional(&fields, (side + " Logo").c_str(), MAX_LOGO, &roster.logo, &error);

    for (size_t j = 0; valid && j < PLAYERS_PER_ROSTER; j++)
    {
      Player& player = roster.players[j];
      const auto it = fields.find(fmt::format("{} Roster {}", side, j));
      valid = it != fields.end() && ReadPlayer(it->second, &player, &error) && player.char_id;
      // The rest is about the game, such as the player's stats
      player.unknown_fields.clear();
      // The game always has a captain. One that can't be is standing in on a team without one.
      if (valid && player.captain && !CanBeCaptain(*player.char_id))
      {
        player.captain = false;
        roster.no_captain = true;
      }
    }

    if (!valid)
    {
      WARN_LOG_FMT(COMMON, "Couldn't read the {} team from the HUD file: {}", side,
                   error.empty() ? "it's missing a player" : error);
      return std::nullopt;
    }
  }
  return teams;
}

std::vector<Problem> GetProblems(const Roster& roster)
{
  std::vector<Problem> problems;
  if (roster.name.empty())
    problems.push_back({ProblemType::NoName});

  int missing_characters = 0;
  int missing_hands = 0;
  std::array<int, NUM_POSITIONS> players_at{};
  const Player* captain = nullptr;
  for (const Player& player : roster.players)
  {
    if (!player.char_id)
      missing_characters++;
    else if (!player.batting_hand || !player.fielding_hand)
      missing_hands++;
    if (player.fielding_position && *player.fielding_position < NUM_POSITIONS)
      players_at[*player.fielding_position]++;
    if (player.captain)
      captain = &player;
  }

  if (missing_characters > 0)
    problems.push_back({ProblemType::MissingCharacters, missing_characters});
  if (missing_hands > 0)
    problems.push_back({ProblemType::MissingHands, missing_hands});
  for (int position = 0; position < NUM_POSITIONS; position++)
  {
    if (players_at[position] == 0)
      problems.push_back({ProblemType::EmptyPosition, position});
    else if (players_at[position] > 1)
      problems.push_back({ProblemType::DuplicatePosition, position});
  }

  const std::optional<u8>& logo_and_chemistry = roster.logo_and_chemistry_char_id;
  if (roster.no_captain)
  {
    if (!logo_and_chemistry)
      problems.push_back({ProblemType::NoLogoAndChemistryCharacter});
    else if (!CanBeCaptain(*logo_and_chemistry))
      problems.push_back({ProblemType::CharacterCantCaptain, *logo_and_chemistry});
    else if (std::ranges::find(roster.players, logo_and_chemistry, &Player::char_id) !=
             roster.players.end())
    {
      // The game makes them the captain when they're drafted
      problems.push_back({ProblemType::LogoAndChemistryCharacterOnTeam, *logo_and_chemistry});
    }
  }
  else if (!captain || !captain->char_id)
    problems.push_back({ProblemType::NoCaptain});
  else if (!CanBeCaptain(*captain->char_id))
    problems.push_back({ProblemType::CharacterCantCaptain, *captain->char_id});

  return problems;
}

bool HasDuplicateCharacters(const Roster& roster)
{
  std::set<u8> seen;
  return std::ranges::any_of(roster.players, [&seen](const Player& player) {
    return player.char_id && !seen.insert(*player.char_id).second;
  });
}

size_t GetCaptainIndex(const Roster& roster)
{
  auto it = std::ranges::find(roster.players, true, &Player::captain);
  if (it == roster.players.end())
  {
    it = std::ranges::find_if(roster.players, [](const Player& player) {
      return player.char_id && !CanBeCaptain(*player.char_id);
    });
  }
  // If they all have captain star moves, one of them has to get the discount
  return it == roster.players.end() ? 0 : it - roster.players.begin();
}

void SetPosition(Roster* roster, size_t index, std::optional<u8> position)
{
  Player& player = roster->players[index];
  if (position)
  {
    const auto other = std::ranges::find(roster->players, position, &Player::fielding_position);
    if (other != roster->players.end())
      other->fielding_position = player.fielding_position;
  }
  player.fielding_position = position;
}

bool MovePlayer(Roster* roster, int from, int to)
{
  const int count = static_cast<int>(roster->players.size());
  if (from < 0 || to < 0 || from >= count || to >= count || from == to)
    return false;

  const auto begin = roster->players.begin();
  if (from < to)
    std::rotate(begin + from, begin + from + 1, begin + to + 1);
  else
    std::rotate(begin + to, begin + from, begin + from + 1);
  return true;
}

std::string GenerateId()
{
  std::array<u8, 16> bytes;
  Common::Random::Generate(bytes.data(), bytes.size());
  return Common::BytesToHexString(bytes);
}

LoadResult LoadAll()
{
  LoadResult result;
  std::vector<std::string> paths =
      Common::DoFileSearch({File::GetUserPath(D_ROSTERS_IDX)}, {".json"});
  std::ranges::sort(paths);

  for (const std::string& path : paths)
  {
    std::string json;
    std::string error;
    if (File::GetSize(path) > MAX_FILE_SIZE)
      error = "it's too big to be a roster";
    else if (!File::ReadFileToString(path, json))
      error = "it couldn't be opened";

    std::optional<Roster> roster;
    if (error.empty())
      roster = FromJson(json, &error);
    if (!roster)
    {
      WARN_LOG_FMT(COMMON, "Skipped the roster {}: {}", path, error);
      result.errors.push_back({path, error});
      continue;
    }

    roster->path = path;
    if (roster->name.empty() && roster->IsReadOnly())
      roster->name = FileName(path);
    result.rosters.push_back(std::move(*roster));
  }

  // Copying a file copies its id too. The file named after the roster keeps it, and the others get
  // their own.
  std::ranges::stable_partition(result.rosters, [](const Roster& roster) {
    return FileStem(roster.path) == FileStemForName(roster.name);
  });
  std::set<std::string> ids;
  for (Roster& roster : result.rosters)
  {
    if (!roster.id.empty() && ids.insert(roster.id).second)
      continue;
    if (roster.IsReadOnly())
      continue;
    roster.id = GenerateId();
    ids.insert(roster.id);
    WriteFile(roster.path, ToJson(roster));
  }

  std::ranges::stable_sort(result.rosters, [](const Roster& a, const Roster& b) {
    return Lowercase(a.name) < Lowercase(b.name);
  });
  return result;
}

bool Save(Roster* roster)
{
  if (roster->IsReadOnly())
    return false;

  Roster saved = *roster;
  if (saved.id.empty())
    saved.id = GenerateId();
  const bool is_new = saved.path.empty();
  if (is_new)
    saved.path = ChoosePath(File::GetUserPath(D_ROSTERS_IDX), saved.name, {});

  if (!File::CreateFullPath(saved.path) || !WriteFile(saved.path, ToJson(saved)))
    return false;

  if (!is_new)
  {
    // The roster is already saved, so if this fails it only keeps its old file name.
    std::string directory;
    SplitPath(saved.path, &directory, nullptr, nullptr);
    const std::string path = ChoosePath(directory, saved.name, saved.path);
    if (path != saved.path && File::Rename(saved.path, path))
      saved.path = path;
  }

  *roster = std::move(saved);
  return true;
}

bool Delete(const Roster& roster)
{
  return !roster.path.empty() && File::Delete(roster.path);
}

const std::map<u8, std::string>& GetCharacterNames()
{
  return cCharIdToCharName;
}

const std::map<u8, std::string>& GetPositionNames()
{
  static const std::map<u8, std::string> names = [] {
    std::map<u8, std::string> positions = cPosition;
    std::erase_if(positions, [](const auto& entry) { return entry.first >= NUM_POSITIONS; });
    return positions;
  }();
  return names;
}

const std::map<u32, std::string>& GetLogoNames()
{
  return cLogoIdToTeamName;
}

bool CanBeCaptain(u8 char_id)
{
  return cCaptainTypeCharIds.contains(char_id);
}

// The game's own values: Batting Stance and Fielding Arm in pyrio's character_attributes.csv.
u8 GetDefaultBattingHand(u8 char_id)
{
  static const std::set<u8> left_handed = {
      1,  2,  3,  5,  6,  8,  9,  11, 12, 14, 16, 18, 20, 24, 25, 26,
      33, 34, 35, 36, 38, 39, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51};
  return left_handed.contains(char_id) ? 1 : 0;
}

u8 GetDefaultFieldingHand(u8 char_id)
{
  static const std::set<u8> left_handed = {11, 14, 16, 19, 38, 44, 45, 46, 47, 48, 49, 50, 51};
  return left_handed.contains(char_id) ? 1 : 0;
}
}  // namespace MSBRoster
