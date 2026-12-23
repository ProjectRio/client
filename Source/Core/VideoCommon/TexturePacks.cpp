// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "VideoCommon/TexturePacks.h"

#include <algorithm>
#include <cctype>
#include <fstream>
#include <sstream>

#include <picojson.h>

#include "Common/CommonPaths.h"
#include "Common/Config/Config.h"
#include "Common/FileUtil.h"
#include "Common/Logging/Log.h"

#include "Core/Config/GraphicsSettings.h"

// Forward declaration; defined alongside the public helpers near the bottom of the file.
static TexturePackGame ReadPackDeclaredGame(const std::string& pack_root);

namespace
{
constexpr char kActivePackDelimiter = '|';

std::vector<std::string> SplitActivePacksString(const std::string& serialized)
{
  std::vector<std::string> packs;
  std::string current;
  for (const char c : serialized)
  {
    if (c == kActivePackDelimiter)
    {
      if (!current.empty())
        packs.push_back(current);
      current.clear();
    }
    else
    {
      current.push_back(c);
    }
  }
  if (!current.empty())
    packs.push_back(current);
  return packs;
}

std::string JoinActivePacksString(const std::vector<std::string>& packs)
{
  std::string out;
  for (size_t i = 0; i < packs.size(); ++i)
  {
    if (i > 0)
      out.push_back(kActivePackDelimiter);
    out += packs[i];
  }
  return out;
}

// One-time migration. Runs at most once per process and rolls forward in two steps:
//
//   1. Legacy GFX_TEXTURE_PACK (single-value, pre-priority-list) -> GFX_TEXTURE_PACKS_ACTIVE
//      (flat pipe-delimited list). This is the migration from the very first iteration.
//
//   2. GFX_TEXTURE_PACKS_ACTIVE (flat list, all games mixed) -> per-game lists
//      GFX_TEXTURE_PACKS_BASEBALL and GFX_TEXTURE_PACKS_GOLF. The legacy flat list is copied
//      into both per-game lists (so packs the user already had set keep working in whichever
//      game launches next) and then cleared.
//
// Either step is skipped if its destination is already populated.
void MigrateLegacyTexturePackSetting()
{
  static bool s_migrated = false;
  if (s_migrated)
    return;
  s_migrated = true;

  // Step 1: legacy single-pack -> flat list.
  if (Config::Get(Config::GFX_TEXTURE_PACKS_ACTIVE).empty())
  {
    const std::string legacy = Config::Get(Config::GFX_TEXTURE_PACK);
    if (!legacy.empty() && legacy != "Custom")
    {
      Config::SetBaseOrCurrent(Config::GFX_TEXTURE_PACKS_ACTIVE, legacy);
      Config::SetBaseOrCurrent(Config::GFX_TEXTURE_PACK, std::string{});
    }
  }

  // Step 2: flat list -> per-game lists. Only runs if BOTH per-game lists are empty (so an
  // already-migrated user doesn't get their per-game customization clobbered).
  const std::string flat = Config::Get(Config::GFX_TEXTURE_PACKS_ACTIVE);
  if (!flat.empty() && Config::Get(Config::GFX_TEXTURE_PACKS_BASEBALL).empty() &&
      Config::Get(Config::GFX_TEXTURE_PACKS_GOLF).empty())
  {
    Config::SetBaseOrCurrent(Config::GFX_TEXTURE_PACKS_BASEBALL, flat);
    Config::SetBaseOrCurrent(Config::GFX_TEXTURE_PACKS_GOLF, flat);
    Config::SetBaseOrCurrent(Config::GFX_TEXTURE_PACKS_ACTIVE, std::string{});
  }
}

const Config::Info<std::string>& ConfigKeyFor(TexturePackGame game)
{
  // We never call this with Any — caller must have resolved that already.
  return game == TexturePackGame::Golf ? Config::GFX_TEXTURE_PACKS_GOLF
                                       : Config::GFX_TEXTURE_PACKS_BASEBALL;
}
}  // namespace

std::vector<std::string> GetActiveTexturePacks(TexturePackGame game)
{
  MigrateLegacyTexturePackSetting();
  if (game == TexturePackGame::Any)
    return {};
  std::vector<std::string> result =
      SplitActivePacksString(Config::Get(ConfigKeyFor(game)));
  // Filter out packs whose effective tag is for the other game. This cleans up the artifact
  // of the legacy -> per-game migration (which seeded both lists with the same flat content)
  // without requiring the user to manually prune. We don't write back here — the dialog will
  // persist the cleaned list on Apply, and the loader is happy with the filtered view.
  result.erase(std::remove_if(result.begin(), result.end(),
                              [game](const std::string& name) {
                                const TexturePackGame tag = ResolvePackGame(name);
                                return tag != TexturePackGame::Any && tag != game;
                              }),
               result.end());
  return result;
}

void SetActiveTexturePacks(TexturePackGame game, const std::vector<std::string>& packs)
{
  if (game == TexturePackGame::Any)
    return;
  Config::SetBaseOrCurrent(ConfigKeyFor(game), JoinActivePacksString(packs));
}

std::string ResolveTexturePackPath(const std::string& pack_name)
{
  if (pack_name.empty())
    return {};

  // Defense-in-depth: reject anything that could escape the TexturePacks roots.
  if (pack_name.find(DIR_SEP_CHR) != std::string::npos ||
      pack_name.find('/') != std::string::npos || pack_name.find('\\') != std::string::npos ||
      pack_name.find(kActivePackDelimiter) != std::string::npos || pack_name == "." ||
      pack_name == ".." || pack_name.find("..") != std::string::npos)
  {
    return {};
  }

  const std::string user_candidate = File::GetUserPath(D_TEXTUREPACKS_IDX) + pack_name;
  if (File::IsDirectory(user_candidate))
    return user_candidate;

  const std::string sys_candidate =
      File::GetSysDirectory() + TEXTUREPACKS_DIR + DIR_SEP + pack_name;
  if (File::IsDirectory(sys_candidate))
    return sys_candidate;

  return {};
}

TexturePackGame ParseTexturePackGame(const std::string& s)
{
  std::string lower;
  lower.reserve(s.size());
  for (char c : s)
    lower.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(c))));

  // Friendly names.
  if (lower == "baseball" || lower == "msb" || lower == "mssb")
    return TexturePackGame::Baseball;
  if (lower == "golf" || lower == "mggt")
    return TexturePackGame::Golf;

  // Game-ID aliases. Accept the 3-char region-free prefix or any region-specific full ID.
  // Mario Superstar Baseball: GYQ / GYQE01 / GYQP01 / GYQJ01.
  // Mario Golf Toadstool Tour: GFT / GFTE01 / GFTP01 / GFTJ01.
  if (lower.rfind("gyq", 0) == 0)
    return TexturePackGame::Baseball;
  if (lower.rfind("gft", 0) == 0)
    return TexturePackGame::Golf;

  return TexturePackGame::Any;
}

std::string TexturePackGameToString(TexturePackGame g)
{
  switch (g)
  {
  case TexturePackGame::Baseball:
    return "baseball";
  case TexturePackGame::Golf:
    return "golf";
  case TexturePackGame::Any:
  default:
    return "";
  }
}

TexturePackGame DetectCurrentTexturePackGame(const std::string& game_id)
{
  if (game_id.size() < 3)
    return TexturePackGame::Any;
  const std::string prefix = game_id.substr(0, 3);
  // Mario Superstar Baseball: GYQE01 / GYQP01 / GYQJ01 -> prefix GYQ.
  // Mario Golf Toadstool Tour: GFTE01 / GFTP01 / GFTJ01 -> prefix GFT.
  if (prefix == "GYQ")
    return TexturePackGame::Baseball;
  if (prefix == "GFT")
    return TexturePackGame::Golf;
  return TexturePackGame::Any;
}

static TexturePackGame ReadPackDeclaredGame(const std::string& pack_root)
{
  if (pack_root.empty())
    return TexturePackGame::Any;
  const std::string manifest_path = pack_root + DIR_SEP + "pack.json";
  std::ifstream in(manifest_path);
  if (!in.good())
    return TexturePackGame::Any;
  std::stringstream buffer;
  buffer << in.rdbuf();
  picojson::value parsed;
  if (!picojson::parse(parsed, buffer.str()).empty() || !parsed.is<picojson::object>())
    return TexturePackGame::Any;
  const auto& obj = parsed.get<picojson::object>();
  auto it = obj.find("game");
  if (it == obj.end() || !it->second.is<std::string>())
    return TexturePackGame::Any;
  return ParseTexturePackGame(it->second.get<std::string>());
}

namespace
{
// User-side override dir for tagging built-in packs whose pack.json can't be edited in place.
std::string PackOverrideDir()
{
  return File::GetUserPath(D_USER_IDX) + "TexturePackOverrides" + DIR_SEP;
}

std::string PackOverridePath(const std::string& pack_name)
{
  return PackOverrideDir() + pack_name + ".json";
}
}  // namespace

TexturePackGame ReadPackGameOverride(const std::string& pack_name)
{
  if (pack_name.empty())
    return TexturePackGame::Any;
  std::ifstream in(PackOverridePath(pack_name));
  if (!in.good())
    return TexturePackGame::Any;
  std::stringstream buffer;
  buffer << in.rdbuf();
  picojson::value parsed;
  if (!picojson::parse(parsed, buffer.str()).empty() || !parsed.is<picojson::object>())
    return TexturePackGame::Any;
  const auto& obj = parsed.get<picojson::object>();
  auto it = obj.find("game");
  if (it == obj.end() || !it->second.is<std::string>())
    return TexturePackGame::Any;
  return ParseTexturePackGame(it->second.get<std::string>());
}

bool WritePackGameOverride(const std::string& pack_name, TexturePackGame tag)
{
  if (pack_name.empty())
    return false;
  const std::string path = PackOverridePath(pack_name);

  // Read-modify-write so we don't clobber other override keys (e.g. category) set by the UI.
  picojson::object obj;
  {
    std::ifstream in(path);
    if (in.good())
    {
      std::stringstream buffer;
      buffer << in.rdbuf();
      picojson::value parsed;
      if (picojson::parse(parsed, buffer.str()).empty() && parsed.is<picojson::object>())
        obj = parsed.get<picojson::object>();
    }
  }

  if (tag == TexturePackGame::Any)
    obj.erase("game");
  else
    obj["game"] = picojson::value(TexturePackGameToString(tag));

  // If the resulting object is empty, just delete the file rather than leaving a stub.
  if (obj.empty())
  {
    if (File::Exists(path))
      File::Delete(path);
    return true;
  }

  File::CreateFullPath(PackOverrideDir());
  std::ofstream out(path, std::ios::trunc);
  if (!out.good())
    return false;
  out << picojson::value(obj).serialize(/*prettify=*/true);
  return out.good();
}

TexturePackGame ResolvePackGame(const std::string& pack_name)
{
  // Resolution order matches the loader: explicit override > pack.json > built-in default.
  TexturePackGame tag = ReadPackGameOverride(pack_name);
  if (tag != TexturePackGame::Any)
    return tag;
  const std::string root = ResolveTexturePackPath(pack_name);
  if (!root.empty())
  {
    tag = ReadPackDeclaredGame(root);
    if (tag != TexturePackGame::Any)
      return tag;
  }
  return GetBuiltinDefaultGame(pack_name);
}

TexturePackGame GetBuiltinDefaultGame(const std::string& pack_name)
{
  // All currently shipped built-ins are Mario Superstar Baseball stadium/UI themes.
  // Update this list when new built-ins are added.
  static const char* const kBaseballBuiltins[] = {
      "Purple Theme", "Cyan Theme", "Golden Theme", "Red Theme", "Candy Land Theme",
  };
  for (const char* name : kBaseballBuiltins)
  {
    if (pack_name == name)
      return TexturePackGame::Baseball;
  }
  return TexturePackGame::Any;
}

std::vector<std::string> GetActiveTexturePackDirectories(const std::string& game_id)
{
  std::vector<std::string> texture_directories;

  const TexturePackGame current_game = DetectCurrentTexturePackGame(game_id);
  // Per-game active list. If we can't identify the running game (Any) we skip the user's
  // pack list entirely and fall back to the User/Load/Textures/<game_id>/ scan below — that
  // path is the legacy "drop textures in here" workflow and doesn't depend on the new
  // dialog's per-game state.
  std::vector<std::string> active_packs;
  if (current_game != TexturePackGame::Any)
    active_packs = GetActiveTexturePacks(current_game);
  std::vector<std::string> skipped_for_game;
  std::vector<std::string> missing_packs;
  for (const auto& pack_name : active_packs)
  {
    const std::string pack_root = ResolveTexturePackPath(pack_name);
    if (pack_root.empty())
    {
      missing_packs.push_back(pack_name);
      continue;
    }

    // Game filter still applies: a pack tagged for the other game could end up in this game's
    // list if the user moved it across after retagging. Skip mismatches so retags take effect
    // without requiring the user to also prune their lists manually.
    const TexturePackGame pack_game = ResolvePackGame(pack_name);
    if (pack_game != TexturePackGame::Any && pack_game != current_game)
    {
      skipped_for_game.push_back(pack_name);
      continue;
    }

    texture_directories.push_back(pack_root);
    INFO_LOG_FMT(VIDEO, "Texture pack active: '{}' -> {}", pack_name, pack_root);
  }
  for (const auto& name : missing_packs)
    WARN_LOG_FMT(VIDEO, "Texture pack '{}' could not be resolved (folder missing).", name);
  for (const auto& name : skipped_for_game)
    INFO_LOG_FMT(VIDEO, "Texture pack '{}' skipped: tagged for a different game.", name);

  return texture_directories;
}
