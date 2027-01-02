// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/RioGeckoCodes.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <map>
#include <sstream>

#include <fmt/format.h>
#include <picojson.h>

#include "Common/Crypto/SHA1.h"
#include "Common/HttpRequest.h"
#include "Common/IniFile.h"
#include "Common/Logging/Log.h"
#include "Common/StringUtil.h"
#include "Core/GeckoCodeConfig.h"

namespace Gecko
{
namespace
{
constexpr char RIO_CODES_URL[] =
    "https://api.projectrio.app/gecko_codes/"
    "?game=GYQE01&community_name=ProjectRio&history=true&text=true";
// Game modes can use any community's codes
constexpr char ALL_CODES_URL[] =
    "https://api.projectrio.app/gecko_codes/?game=GYQE01&history=true&text=true";
constexpr char GAME_MODE_URL[] = "https://api.projectrio.app/tag_set/";
constexpr std::chrono::seconds FETCH_DEADLINE{15};
constexpr s64 MAX_RESPONSE_BYTES = 16 * 1024 * 1024;

std::atomic<bool> s_fetching_allowed = true;

constexpr char RECORDS_SECTION[] = "Rio_Gecko";

// Clients before 2.3.1 downloaded codes from a pastebin. These are the ones that have a different
// name or text on Rio Web, and some older versions that players still have, so that their copies of
// them are recognized too.
struct OldCode
{
  std::string_view name;
  std::string_view hash;
  // Of the text on Rio Web that takes its place, if that's different
  std::string_view replacement_hash = {};
};
constexpr OldCode OLD_CODES[] = {
    {"Batter Lag Reduction + Positional Correction v1.2",
     "ed2d8f0dc0d02822d64a932bc6761c752f55e44b"},
    {"Monty 70 Speed", "b8e913e5fc13c05393b6c3bc135c3685a2eac06c"},
    {"Pitch Clock v2.1", "c1127d8ca9861fa2ebe2754ef5bcd430c9fb8e7b"},
    {"Remove Ground Bobbles", "546ce65626719ee68d251d348fb8b5bc163c2904"},
    {"Star Swing is Always -1 Star v2", "b84084a113f4351a5939a447266f7ce008c95b19"},
    {"$Widescreen", "a57a2c1a9813b237074098c14d4007601a60bedf"},
    {"Instant Randoms",
     "224802df8c679837a559f670a7f299b5ca4ebe07",
     "1bbd82c3620f30ac2c7004f6faa3241bb27c819c"},
    {"Manual Fielder Select",
     "83c474a722d8d2bf9f2687aa4c0048f897c1dc99",
     "75166f3ee7b5509085d0d568b9f020824b2bb95f"},
    // Older versions
    {"Ban Slice", "4890a120a12e7cb85c86dfab6156be676d9d5f14"},
    {"No Captain",
     "e2649ae5642f31291be9423ace032b127af5f06b",
     "48efdab49780f46457bc933f19540c153a2db957"},
    {"Batter Lag Reduction + Positional Correction v1.1",
     "a9e452bd5808c398da0db338d804037e36f3cf1d",
     "ed2d8f0dc0d02822d64a932bc6761c752f55e44b"},
    {"Unlock Everything",
     "0827d6f8c97c43121320f9136079748cb7dc3fa1",
     "fce415fbf5b73b1ec72ec8cd688602ad056c74bb"},
    {"Toy Field Exhibition Game",
     "4aa361fdb4261b4b49ce0ae7ac42fa562f7e50d8",
     "4eeb1ec29b066ab844a3891a4726e02371d79361"},
    {"Disable Music",
     "c3a1aec258a54922002b5d22887fa2649ae6f774",
     "9311d29d1a1f6143d7d64e7989b762672a659152"},
    {"Dictionary Mode replaces Records",
     "4c513ded8a070f46cc75a8585f83b7afc29881c1",
     "f6531a2c3732be7c0bab30165f285b81739ac8cd"},
    {"Manual Fielder Select 4.0",
     "4f2a6213cbf57f78595def591cc493d9f16bf49e",
     "75166f3ee7b5509085d0d568b9f020824b2bb95f"},
};

template <typename T>
const T* Get(const picojson::object& object, const std::string& key)
{
  const auto it = object.find(key);
  return it != object.end() && it->second.is<T>() ? &it->second.get<T>() : nullptr;
}

std::optional<u32> GetU32(const picojson::object& object, const std::string& key)
{
  const double* const value = Get<double>(object, key);
  if (!value || !(*value >= 0 && *value <= std::numeric_limits<u32>::max()) ||
      *value != std::floor(*value))
  {
    return std::nullopt;
  }
  return static_cast<u32>(*value);
}

std::optional<std::string> Fetch(const std::string& url,
                                 const std::atomic<bool>* cancelled = nullptr)
{
  if (!s_fetching_allowed)
    return std::nullopt;

  // A server that trickles bytes would never hit the request's own timeouts.
  const auto deadline = std::chrono::steady_clock::now() + FETCH_DEADLINE;
  Common::HttpRequest request{std::chrono::seconds{5}, [=](s64, s64 dlnow, s64, s64) {
                                return std::chrono::steady_clock::now() < deadline &&
                                       dlnow <= MAX_RESPONSE_BYTES && !(cancelled && *cancelled);
                              }};
  const Common::HttpRequest::Response response = request.Get(url);
  if (!response)
  {
    WARN_LOG_FMT(COMMON, "Rio's Gecko codes: no reply from Rio Web (status {})",
                 request.GetLastResponseCode());
    return std::nullopt;
  }
  return std::string(response->begin(), response->end());
}

// Returns null if it isn't a usable response.
const picojson::array* GetCodeList(const picojson::value& root)
{
  return root.is<picojson::object>() ?
             Get<picojson::array>(root.get<picojson::object>(), "Gecko Codes") :
             nullptr;
}

std::vector<std::string> NonEmptyLines(const std::string& text)
{
  std::vector<std::string> lines;
  for (const std::string& line : SplitString(text, '\n'))
  {
    std::string stripped(StripWhitespace(line));
    if (!stripped.empty())
      lines.push_back(std::move(stripped));
  }
  return lines;
}

// Hashes what the code does rather than how it's typed, so spaces and capitals don't matter.
std::string HashCode(const GeckoCode& code)
{
  std::string text;
  for (const GeckoCode::Code& line : code.codes)
    text += fmt::format("{:08X} {:08X}\n", line.address, line.data);

  std::string hash;
  for (const u8 byte : Common::SHA1::CalculateDigest(std::string_view(text)))
    hash += fmt::format("{:02x}", byte);
  return hash;
}

std::optional<RioCodeMajor> ParseVersion(const picojson::object& object)
{
  const std::optional<u32> major = GetU32(object, "major");
  const std::string* const version = Get<std::string>(object, "version");
  const std::string* const text = Get<std::string>(object, "code");
  if (!major || !version || !text)
    return std::nullopt;

  RioCodeMajor result;
  result.major = *major;
  result.version = *version;
  result.code.user_defined = true;
  for (const std::string& line : NonEmptyLines(*text))
  {
    std::optional<GeckoCode::Code> code = DeserializeLine(line);
    if (!code)
      return std::nullopt;
    result.code.codes.push_back(std::move(*code));
  }
  if (result.code.codes.empty())
    return std::nullopt;
  result.hashes.push_back(HashCode(result.code));

  if (const std::string* const authors = Get<std::string>(object, "authors"))
    result.code.creator = *authors;
  result.code.notes.push_back("Version " + *version);
  if (const std::string* const description = Get<std::string>(object, "description"))
  {
    for (std::string& line : NonEmptyLines(*description))
      result.code.notes.push_back(std::move(line));
  }
  return result;
}

std::optional<RioCode> ParseCode(const picojson::object& object)
{
  const std::optional<u32> id = GetU32(object, "id");
  const std::string* const name = Get<std::string>(object, "name");
  const bool* const in_download_list = Get<bool>(object, "in_download_list");
  const picojson::array* const majors = Get<picojson::array>(object, "majors");
  const picojson::array* const versions = Get<picojson::array>(object, "versions");
  if (!id || !name || name->empty() || !in_download_list || !majors || !versions)
    return std::nullopt;

  RioCode result;
  result.id = *id;
  result.in_download_list = *in_download_list;
  // Both lists are oldest first, so the last version of each major version is its newest.
  for (const picojson::value& value : *versions)
  {
    if (!value.is<picojson::object>())
      return std::nullopt;
    std::optional<RioCodeMajor> version = ParseVersion(value.get<picojson::object>());
    if (!version)
      return std::nullopt;
    if (!result.majors.empty() && result.majors.back().major == version->major)
    {
      std::vector<std::string> hashes = std::move(result.majors.back().hashes);
      hashes.push_back(std::move(version->hashes.back()));
      version->hashes = std::move(hashes);
      result.majors.back() = std::move(*version);
    }
    else
    {
      result.majors.push_back(std::move(*version));
    }
  }

  if (result.majors.empty() || result.majors.size() != majors->size())
    return std::nullopt;
  for (size_t i = 0; i < majors->size(); ++i)
  {
    if (!(*majors)[i].is<picojson::object>())
      return std::nullopt;
    const picojson::object& major = (*majors)[i].get<picojson::object>();
    const bool* const retired = Get<bool>(major, "retired");
    const bool* const beta = Get<bool>(major, "beta");
    RioCodeMajor& target = result.majors[i];
    if (!retired || !beta || GetU32(major, "major") != target.major)
      return std::nullopt;
    target.retired = *retired;
    target.beta = *beta;
    target.code.name = *beta ? fmt::format("{} v{} (Beta)", *name, target.major) : *name;
  }
  return result;
}

bool IsCopy(const GeckoCode& code, const RioCodeRecord& record)
{
  return code.user_defined && !code.built_in_code && code.name == record.name &&
         HashCode(code) == record.hash;
}

RioCodeRecord MakeRecord(u32 id, const RioCodeMajor& version)
{
  return {id, version.major, version.beta, version.hashes.back(), version.code.name};
}

// Finds which of Rio's versions a code in the player's list is a copy of, if it's one of them.
std::optional<RioCodeRecord> RecognizeCopy(const GeckoCode& code,
                                           const std::vector<RioCode>& rio_codes)
{
  const std::string hash = HashCode(code);
  const auto old_code = std::ranges::find_if(OLD_CODES, [&](const OldCode& old) {
    return old.name == code.name && old.hash == hash;
  });
  const bool is_old_code = old_code != std::end(OLD_CODES);
  const std::string_view rio_hash = is_old_code && !old_code->replacement_hash.empty() ?
                                        old_code->replacement_hash :
                                        std::string_view(hash);
  for (const RioCode& rio_code : rio_codes)
  {
    // Newest first, because an old major version can have the same text as a newer one
    for (auto it = rio_code.majors.rbegin(); it != rio_code.majors.rend(); ++it)
    {
      if ((is_old_code || it->code.name == code.name) &&
          std::find(it->hashes.begin(), it->hashes.end(), rio_hash) != it->hashes.end())
      {
        return RioCodeRecord{rio_code.id, it->major, it->beta, hash, code.name};
      }
    }
  }
  return std::nullopt;
}
}  // namespace

const RioCodeMajor* RioCode::Find(u32 major) const
{
  const auto it = std::find_if(majors.begin(), majors.end(),
                               [major](const RioCodeMajor& m) { return m.major == major; });
  return it != majors.end() ? &*it : nullptr;
}

const RioCodeMajor* RioCode::Current() const
{
  const auto it = std::find_if(majors.rbegin(), majors.rend(),
                               [](const RioCodeMajor& m) { return !m.retired && !m.beta; });
  return it != majors.rend() ? &*it : nullptr;
}

const RioCodeMajor* RioCode::Beta() const
{
  const auto it = std::find_if(majors.rbegin(), majors.rend(),
                               [](const RioCodeMajor& m) { return !m.retired; });
  return it != majors.rend() && it->beta ? &*it : nullptr;
}

void SetFetchingAllowed(bool allowed)
{
  s_fetching_allowed = allowed;
}

std::optional<std::vector<RioCode>> FetchRioCodes()
{
  const std::optional<std::string> json = Fetch(RIO_CODES_URL);
  return json ? ParseRioCodes(*json) : std::nullopt;
}

std::optional<std::vector<int>> FetchGameModeVersions(int tagset_id,
                                                      const std::atomic<bool>& cancelled)
{
  const std::optional<std::string> json =
      Fetch(GAME_MODE_URL + std::to_string(tagset_id), &cancelled);
  return json ? ParseGameModeVersions(*json) : std::nullopt;
}

std::optional<std::vector<int>> ParseGameModeVersions(std::string_view json)
{
  picojson::value root;
  if (!picojson::parse(root, std::string(json)).empty() || !root.is<picojson::object>())
    return std::nullopt;
  // A list with just the one game mode
  const picojson::array* const modes =
      Get<picojson::array>(root.get<picojson::object>(), "Tag Set");
  if (!modes || modes->size() != 1 || !modes->front().is<picojson::object>())
    return std::nullopt;
  const picojson::array* const codes =
      Get<picojson::array>(modes->front().get<picojson::object>(), "gecko_codes");
  if (!codes)
    return std::nullopt;

  std::vector<int> result;
  for (const picojson::value& code : *codes)
  {
    const std::optional<u32> id =
        code.is<picojson::object>() ?
            GetU32(code.get<picojson::object>(), "gecko_code_version_id") :
            std::nullopt;
    if (!id)
      return std::nullopt;
    result.push_back(static_cast<int>(*id));
  }
  return result;
}

std::optional<std::vector<Tag::GeckoCode>>
FetchGeckoCodeVersions(const std::vector<int>& version_ids, const std::atomic<bool>& cancelled)
{
  const std::optional<std::string> json = Fetch(ALL_CODES_URL, &cancelled);
  return json ? ParseGeckoCodeVersions(*json, version_ids) : std::nullopt;
}

std::optional<std::vector<Tag::GeckoCode>>
ParseGeckoCodeVersions(std::string_view json, const std::vector<int>& version_ids)
{
  picojson::value root;
  const std::string error = picojson::parse(root, std::string(json));
  const picojson::array* const list = error.empty() ? GetCodeList(root) : nullptr;
  if (!list)
    return std::nullopt;

  std::map<int, Tag::GeckoCode> found;
  for (const picojson::value& code : *list)
  {
    if (!code.is<picojson::object>())
      continue;
    const std::optional<u32> code_id = GetU32(code.get<picojson::object>(), "id");
    const std::string* const name = Get<std::string>(code.get<picojson::object>(), "name");
    const picojson::array* const versions =
        Get<picojson::array>(code.get<picojson::object>(), "versions");
    if (!code_id || !name || !versions)
      continue;
    for (const picojson::value& value : *versions)
    {
      if (!value.is<picojson::object>())
        continue;
      const picojson::object& object = value.get<picojson::object>();
      const std::optional<u32> id = GetU32(object, "id");
      const std::string* const version = Get<std::string>(object, "version");
      const std::string* const text = Get<std::string>(object, "code");
      if (id && version && text)
      {
        found[static_cast<int>(*id)] = {static_cast<int>(*code_id), static_cast<int>(*id), *name,
                                        *version, *text};
      }
    }
  }

  std::vector<Tag::GeckoCode> result;
  for (const int id : version_ids)
  {
    const auto it = found.find(id);
    if (it == found.end())
      return std::nullopt;
    result.push_back(it->second);
  }
  return result;
}

std::optional<std::vector<RioCode>> ParseRioCodes(std::string_view json)
{
  picojson::value root;
  const std::string error = picojson::parse(root, std::string(json));
  const picojson::array* const list = error.empty() ? GetCodeList(root) : nullptr;
  if (!list)
    return std::nullopt;

  std::vector<RioCode> result;
  for (const picojson::value& value : *list)
  {
    std::optional<RioCode> code;
    if (value.is<picojson::object>())
      code = ParseCode(value.get<picojson::object>());
    if (code)
      result.push_back(std::move(*code));
    else
      WARN_LOG_FMT(COMMON, "Rio's Gecko codes: skipped a code that couldn't be read");
  }
  if (result.empty())
    return std::nullopt;
  return result;
}

// Each record is a line, "$<id> <major> <1 if it's a beta> <hash> <name>". The $ makes IniFile keep
// the line as it is.
std::vector<RioCodeRecord> LoadRioCodeRecords(const Common::IniFile& local_ini)
{
  std::vector<std::string> lines;
  local_ini.GetLines(RECORDS_SECTION, &lines, false);

  std::vector<RioCodeRecord> records;
  for (const std::string& line : lines)
  {
    if (line.empty() || line[0] != '$')
      continue;
    std::istringstream stream(line.substr(1));
    stream.imbue(std::locale::classic());
    RioCodeRecord record;
    if (stream >> record.id >> record.major >> record.beta >> record.hash &&
        std::getline(stream >> std::ws, record.name))
    {
      records.push_back(std::move(record));
    }
  }
  return records;
}

void SaveRioCodeRecords(Common::IniFile& local_ini, const std::vector<RioCodeRecord>& records)
{
  std::vector<std::string> lines;
  for (const RioCodeRecord& record : records)
  {
    lines.push_back(fmt::format("${} {} {} {} {}", record.id, record.major, record.beta ? 1 : 0,
                                record.hash, record.name));
  }
  local_ini.SetLines(RECORDS_SECTION, lines);
}

bool IsRioCode(const GeckoCode& code, const std::vector<RioCodeRecord>& records)
{
  return std::any_of(records.begin(), records.end(),
                     [&code](const RioCodeRecord& record) { return IsCopy(code, record); });
}

RioCodeChanges UpdateRioCodes(const std::vector<RioCode>& rio_codes, bool add_new,
                              std::vector<GeckoCode>* codes, std::vector<RioCodeRecord>* records)
{
  RioCodeChanges changes;
  const auto find_copy = [codes](const RioCodeRecord& record) {
    return std::find_if(codes->begin(), codes->end(),
                        [&record](const GeckoCode& code) { return IsCopy(code, record); });
  };
  // Adds (local) to the names of the player's own codes that have this name
  const auto rename_own = [&](const std::string& name, const GeckoCode* rio_copy) {
    const auto has_name = [codes](const std::string& wanted) {
      return std::any_of(codes->begin(), codes->end(),
                         [&wanted](const GeckoCode& code) { return code.name == wanted; });
    };
    for (GeckoCode& code : *codes)
    {
      if (code.name != name || &code == rio_copy || !code.user_defined || code.built_in_code)
        continue;
      std::string local_name = name + " (local)";
      for (int i = 2; has_name(local_name); ++i)
        local_name = fmt::format("{} (local {})", name, i);
      code.name = local_name;
      changes.renamed.push_back(std::move(local_name));
    }
  };
  // Makes a name available for one of Rio's codes. Returns false if a code that isn't the player's
  // has it.
  const auto free_name = [&](const std::string& name) {
    if (std::any_of(records->begin(), records->end(),
                    [&name](const RioCodeRecord& record) { return record.name == name; }) ||
        std::any_of(codes->begin(), codes->end(), [&name](const GeckoCode& code) {
          return code.name == name && (!code.user_defined || code.built_in_code);
        }))
    {
      return false;
    }
    rename_own(name, nullptr);
    return true;
  };

  // Forget the ones the player has deleted or changed
  std::erase_if(*records,
                [&](const RioCodeRecord& record) { return find_copy(record) == codes->end(); });

  for (const GeckoCode& code : *codes)
  {
    if (!code.user_defined || code.built_in_code || IsRioCode(code, *records))
      continue;
    if (std::optional<RioCodeRecord> record = RecognizeCopy(code, rio_codes))
      records->push_back(std::move(*record));
  }

  for (size_t i = 0; i < records->size();)
  {
    RioCodeRecord& record = (*records)[i];
    const auto copy = find_copy(record);
    const auto rio_code = std::find_if(rio_codes.begin(), rio_codes.end(),
                                       [&](const RioCode& c) { return c.id == record.id; });
    const RioCodeMajor* const now =
        rio_code != rio_codes.end() ? rio_code->Find(record.major) : nullptr;
    if (copy == codes->end() || !now)
    {
      ++i;
      continue;
    }

    // A beta only gets its own fixes, until it's released and becomes the normal code. If the
    // normal code goes back to beta with nothing to take its place, the player's copy does too.
    const RioCodeMajor* const current = rio_code->Current();
    const bool stays_beta = now->beta && (record.beta || (!current && !now->retired));
    const RioCodeMajor* const target = stays_beta ? now : current;
    const auto remove = [&] {
      codes->erase(copy);
      records->erase(records->begin() + i);
    };
    if (now->retired && (record.beta || !target || !rio_code->in_download_list))
    {
      changes.removed.push_back(record.name);
      remove();
      continue;
    }
    if (!target || !rio_code->in_download_list)
    {
      ++i;
      continue;
    }

    RioCodeRecord new_record = MakeRecord(record.id, *target);
    // A released beta or an older version, next to the player's copy of the normal code
    const auto same_code =
        std::find_if(records->begin(), records->end(), [&](const RioCodeRecord& other) {
          return &other != &record && other.id == record.id && other.name == new_record.name;
        });
    const bool is_current = record.name == new_record.name && record.hash == new_record.hash;
    if (same_code != records->end() && !is_current)
    {
      find_copy(*same_code)->enabled |= copy->enabled;
      if (record.name != new_record.name)
        changes.new_names.push_back({record.name, new_record.name});
      remove();
      continue;
    }
    // It still gets its fixes if it can't have its new name yet
    if (new_record.name != record.name && !free_name(new_record.name))
      new_record.name = record.name;

    if (new_record.name != record.name)
      changes.new_names.push_back({record.name, new_record.name});
    else if (new_record.hash != record.hash)
      changes.updated.push_back(new_record.name);
    // Otherwise the player's copy keeps its notes and creator, which they may have edited
    if (new_record.hash != record.hash)
    {
      GeckoCode updated = target->code;
      updated.enabled = copy->enabled;
      updated.default_enabled = copy->default_enabled;
      *copy = std::move(updated);
    }
    copy->name = new_record.name;
    record = std::move(new_record);
    ++i;
  }

  // The ini file turns codes on and off by name, so a code of the player's with the same name as
  // one of Rio's would go on and off with it. Often it's an older copy of the same code.
  for (const RioCodeRecord& record : *records)
  {
    if (const auto copy = find_copy(record); copy != codes->end())
      rename_own(record.name, &*copy);
  }

  if (!add_new)
    return changes;

  for (const RioCode& rio_code : rio_codes)
  {
    if (!rio_code.in_download_list)
      continue;
    for (const RioCodeMajor* const offered : {rio_code.Current(), rio_code.Beta()})
    {
      if (!offered)
        continue;
      const RioCodeRecord record = MakeRecord(rio_code.id, *offered);
      if (std::any_of(records->begin(), records->end(), [&](const RioCodeRecord& other) {
            return other.id == record.id && other.beta == record.beta &&
                   (!record.beta || other.major == record.major);
          }))
      {
        continue;
      }

      if (!free_name(record.name))
        continue;
      codes->push_back(offered->code);
      records->push_back(record);
      changes.added.push_back(record.name);
    }
  }
  return changes;
}

std::optional<RioCodeChanges> UpdateAndSaveRioCodes(const std::vector<RioCode>& rio_codes,
                                                    bool add_new, const std::string& ini_path,
                                                    std::vector<GeckoCode>* codes)
{
  Common::IniFile local_ini;
  local_ini.Load(ini_path);
  std::vector<GeckoCode> new_codes = *codes;
  std::vector<RioCodeRecord> records = LoadRioCodeRecords(local_ini);
  RioCodeChanges changes = UpdateRioCodes(rio_codes, add_new, &new_codes, &records);
  SaveCodes(local_ini, new_codes);
  SaveRioCodeRecords(local_ini, records);
  if (!local_ini.Save(ini_path))
  {
    ERROR_LOG_FMT(COMMON, "Rio's Gecko codes: couldn't save {}", ini_path);
    return std::nullopt;
  }
  *codes = std::move(new_codes);
  return changes;
}
}  // namespace Gecko
