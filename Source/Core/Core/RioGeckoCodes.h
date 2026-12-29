// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "Common/CommonTypes.h"
#include "Core/GeckoCode.h"

namespace Common
{
class IniFile;
}

// Rio's Gecko codes for Mario Baseball come from Rio Web, and get fixed and retired there. A
// player's ini file keeps them among the codes they wrote themselves, so this also records which
// ones came from Rio Web and what their text was. Only those are ever updated or removed. A Rio
// code that the player has edited or renamed no longer matches its record, and counts as their own
// from then on.
//
// This is only about the codes in a player's own list. Game modes get theirs from Rio Web directly.
namespace Gecko
{
constexpr char RIO_CODES_GAME_ID[] = "GYQE01";

// The newest version within a major version of one of Rio's codes.
struct RioCodeMajor
{
  u32 major = 0;
  bool retired = false;
  bool beta = false;
  std::string version;
  // A beta's name says so, as in "Clock v2 (Beta)", so it can sit next to the normal code.
  GeckoCode code;
  // Of the text of every version within this major version, to recognize a player's older copy.
  std::vector<std::string> hashes;
};

struct RioCode
{
  u32 id = 0;
  bool in_download_list = false;
  std::vector<RioCodeMajor> majors;  // Oldest first

  const RioCodeMajor* Find(u32 major) const;
  // The newest version that isn't retired or in beta, or null if there isn't one.
  const RioCodeMajor* Current() const;
  // The newest version, if it's a beta that hasn't been retired. Null otherwise.
  const RioCodeMajor* Beta() const;
};

// A code in the player's list that came from Rio Web.
struct RioCodeRecord
{
  u32 id = 0;
  u32 major = 0;
  bool beta = false;
  std::string hash;  // Of its text when it was downloaded
  std::string name;
};

// The names of the codes that changed.
struct RioCodeChanges
{
  std::vector<std::string> added;
  std::vector<std::string> updated;
  std::vector<std::string> removed;
  // Not downloaded, because the player has a different code with the same name.
  std::vector<std::string> skipped;
};

// Fetches Rio's codes from Rio Web. Blocks until it has them or gives up, so call it off the UI
// thread if nobody is waiting for it. Returns nothing if there's no usable reply.
std::optional<std::vector<RioCode>> FetchRioCodes();

// Parses Rio Web's /gecko_codes/ response. Codes with anything missing or malformed are left out,
// which leaves the player's copies of them alone. Returns nothing if no codes could be read.
std::optional<std::vector<RioCode>> ParseRioCodes(std::string_view json);

std::vector<RioCodeRecord> LoadRioCodeRecords(const Common::IniFile& local_ini);
void SaveRioCodeRecords(Common::IniFile& local_ini, const std::vector<RioCodeRecord>& records);

// Updates the player's copies of Rio's codes, and removes the ones Rio Web says are retired. A code
// that's just missing from the list is left alone. A code with no record counts as Rio's if it has
// the name and text of one of Rio's versions, which covers those downloaded before Rio kept
// records. So does one with the name and text it had on the pastebin that older clients used. With
// add_new, it also adds the codes offered for download that the player doesn't have.
RioCodeChanges UpdateRioCodes(const std::vector<RioCode>& rio_codes, bool add_new,
                              std::vector<GeckoCode>* codes, std::vector<RioCodeRecord>* records);
}  // namespace Gecko
