// Copyright 2010 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <expected>
#include <optional>
#include <span>
#include <string>
#include <vector>

#include "Core/GeckoCode.h"
#include "Core/MSB_GenerateQuickMatchSetupGeckoCode.h"

namespace Common
{
class IniFile;
}

namespace Gecko
{
// Project Rio: also returns the built-in codes of the game, and the codes that start a match from a
// HUD file
std::vector<GeckoCode> LoadCodes(const Common::IniFile& globalIni, const Common::IniFile& localIni,
                                 std::string gameId, bool is_netplay);
std::expected<std::vector<GeckoCode>, int> DownloadCodes(std::string_view gametdb_id);
void SaveCodes(Common::IniFile& inifile, std::span<const GeckoCode> gcodes);

std::optional<GeckoCode::Code> DeserializeLine(const std::string& line);
void ReadLines(std::vector<GeckoCode>& gcodes, std::vector<std::string>& lines, bool user_defined);

// Project Rio's game options
// Night Mario Stadium / Disable Replays are exposed both in local play (via the Local Players
// widget) and in netplay (host-controlled, synced to clients). The two contexts are kept in
// completely separate state so a persisted local setting can never leak into a netplay match and
// cause a desync. LoadCodes() selects which set to honor based on its is_netplay argument.
extern bool isNightStadiumLocal;
extern bool isNightStadiumNetplay;
void setNightStadiumLocal(bool is_night);
void setNightStadiumNetplay(bool is_night);

extern bool isDisableReplaysLocal;
extern bool isDisableReplaysNetplay;
void setDisableReplaysLocal(bool disable);
void setDisableReplaysNetplay(bool disable);

// Resets the netplay-only options to their defaults (off). Called at the start of a netplay
// session so a previous session's state can't carry over before the host syncs values.
void resetNetplayGameOptions();

extern bool isLoadingFromHUD;
extern MSBQuickMatchGameState HUDState;
void setFastResetFromHUD(bool load_from_hud);
}  // namespace Gecko
