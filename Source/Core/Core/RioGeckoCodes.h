// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <atomic>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "Common/CommonTypes.h"
#include "Common/TagSet.h"
#include "Core/GeckoCode.h"

namespace Common
{
class IniFile;
}

// Rio's Gecko codes for Mario Baseball come from Rio Web, and get fixed and retired there. A
// player's ini file keeps them among the codes they wrote themselves, so this also records which
// ones came from Rio Web and what their text was. Only those are ever updated or removed. A Rio
// code whose text or name the player has changed no longer matches its record, and counts as their
// own from then on. If one of Rio's codes has or needs the same name as a player's own code, the
// player's is renamed to end in (local).
//
// This is mostly about the codes in a player's own list. Game modes come from Rio Web with theirs.
// Netplay uses this to keep them current, and the same for everyone in the lobby.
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

struct RioCodeNewName
{
  std::string old_name;
  std::string new_name;
};

// The names of the codes that changed. Each change is only in one of these.
struct RioCodeChanges
{
  std::vector<std::string> added;
  std::vector<std::string> updated;
  std::vector<std::string> removed;
  // Rio's codes that have another name now, or that were merged into the player's copy that has it.
  // Their text may have changed too.
  std::vector<RioCodeNewName> new_names;
  // The player's own codes that had to give their name to one of Rio's. These are their new names.
  std::vector<std::string> renamed;
};

// The unit tests turn this off so that they never contact Rio Web. Fetches then fail, as they do
// without an internet connection.
void SetFetchingAllowed(bool allowed);

// Fetches Rio's codes from Rio Web. Blocks until it has them or gives up, so call it off the UI
// thread if nobody is waiting for it. Returns nothing if there's no usable reply.
std::optional<std::vector<RioCode>> FetchRioCodes();

// Parses Rio Web's /gecko_codes/ response. Codes with anything missing or malformed are left out,
// which leaves the player's copies of them alone. Returns nothing if no codes could be read.
std::optional<std::vector<RioCode>> ParseRioCodes(std::string_view json);

// Fetches the ids of the code versions that a game mode uses now. Blocks, and stops early once
// cancelled is set. Returns nothing if there's no usable reply.
std::optional<std::vector<int>> FetchGameModeVersions(int tagset_id,
                                                      const std::atomic<bool>& cancelled);
// Reads them from Rio Web's /tag_set/<id> response.
std::optional<std::vector<int>> ParseGameModeVersions(std::string_view json);

// Fetches exact versions of codes for a game mode, in the order of the ids. Blocks, and stops early
// once cancelled is set. Returns nothing unless it has all of them.
std::optional<std::vector<Tag::GeckoCode>>
FetchGeckoCodeVersions(const std::vector<int>& version_ids, const std::atomic<bool>& cancelled);
// Finds them in Rio Web's /gecko_codes/ response.
std::optional<std::vector<Tag::GeckoCode>>
ParseGeckoCodeVersions(std::string_view json, const std::vector<int>& version_ids);

std::vector<RioCodeRecord> LoadRioCodeRecords(const Common::IniFile& local_ini);
void SaveRioCodeRecords(Common::IniFile& local_ini, const std::vector<RioCodeRecord>& records);

// Whether a code in the player's list is one of Rio's, and so gets its updates. It isn't anymore
// once they change its name or text.
bool IsRioCode(const GeckoCode& code, const std::vector<RioCodeRecord>& records);

// Updates the player's copies of Rio's codes, and removes the ones Rio Web says are retired. A code
// that's just missing from the list is left alone. A code with no record counts as Rio's if it has
// the name and text of one of Rio's versions, which covers those downloaded before Rio kept
// records. So does one with the name and text it had on the pastebin that older clients used, and
// some older versions of those. If the player has two copies of the same code, they become one.
// With add_new, it also adds the codes offered for download that the player doesn't have.
RioCodeChanges UpdateRioCodes(const std::vector<RioCode>& rio_codes, bool add_new,
                              std::vector<GeckoCode>* codes, std::vector<RioCodeRecord>* records);

// Does the same with the records in the player's ini file, and saves the codes and records there.
// If that fails, it returns nothing and leaves the codes as they were.
std::optional<RioCodeChanges> UpdateAndSaveRioCodes(const std::vector<RioCode>& rio_codes,
                                                    bool add_new, const std::string& ini_path,
                                                    std::vector<GeckoCode>* codes);
}  // namespace Gecko
