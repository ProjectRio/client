// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/RioGeckoCodes.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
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
constexpr std::chrono::seconds FETCH_DEADLINE{15};
constexpr s64 MAX_RESPONSE_BYTES = 16 * 1024 * 1024;

constexpr char RECORDS_SECTION[] = "Rio_Gecko";

// Clients before 2.3.1 downloaded codes from a pastebin. These are the ones that have a different
// name or text on Rio Web, so that players' copies of them are recognized too.
struct PastebinCode
{
  std::string_view name;
  std::string_view hash;
  // Of the text on Rio Web that takes its place, if that's different
  std::string_view replacement_hash = {};
};
constexpr PastebinCode PASTEBIN_CODES[] = {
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

RioCodeRecord MakeRecord(u32 id, const RioCodeMajor& version)
{
  return {id, version.major, version.beta, version.hashes.back(), version.code.name};
}

// Finds which of Rio's versions a code in the player's list is a copy of, if it's one of them.
std::optional<RioCodeRecord> RecognizeCopy(const GeckoCode& code,
                                           const std::vector<RioCode>& rio_codes)
{
  const std::string hash = HashCode(code);
  const auto pastebin_code = std::ranges::find_if(PASTEBIN_CODES, [&](const PastebinCode& p) {
    return p.name == code.name && p.hash == hash;
  });
  const bool from_pastebin = pastebin_code != std::end(PASTEBIN_CODES);
  const std::string_view rio_hash = from_pastebin && !pastebin_code->replacement_hash.empty() ?
                                        pastebin_code->replacement_hash :
                                        std::string_view(hash);
  for (const RioCode& rio_code : rio_codes)
  {
    // Newest first, because an old major version can have the same text as a newer one
    for (auto it = rio_code.majors.rbegin(); it != rio_code.majors.rend(); ++it)
    {
      if ((from_pastebin || it->code.name == code.name) &&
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

std::optional<std::vector<RioCode>> FetchRioCodes()
{
  // A server that trickles bytes would never hit the request's own timeouts.
  const auto deadline = std::chrono::steady_clock::now() + FETCH_DEADLINE;
  Common::HttpRequest request{std::chrono::seconds{5}, [deadline](s64, s64 dlnow, s64, s64) {
                                return std::chrono::steady_clock::now() < deadline &&
                                       dlnow <= MAX_RESPONSE_BYTES;
                              }};
  const Common::HttpRequest::Response response = request.Get(RIO_CODES_URL);
  if (!response)
  {
    WARN_LOG_FMT(COMMON, "Rio's Gecko codes: no reply from Rio Web (status {})",
                 request.GetLastResponseCode());
    return std::nullopt;
  }
  return ParseRioCodes(
      std::string_view(reinterpret_cast<const char*>(response->data()), response->size()));
}

std::optional<std::vector<RioCode>> ParseRioCodes(std::string_view json)
{
  picojson::value root;
  const std::string error = picojson::parse(root, std::string(json));
  if (!error.empty() || !root.is<picojson::object>())
    return std::nullopt;
  const picojson::array* const list =
      Get<picojson::array>(root.get<picojson::object>(), "Gecko Codes");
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

RioCodeChanges UpdateRioCodes(const std::vector<RioCode>& rio_codes, bool add_new,
                              std::vector<GeckoCode>* codes, std::vector<RioCodeRecord>* records)
{
  RioCodeChanges changes;
  const auto find_copy = [codes](const RioCodeRecord& record) {
    return std::find_if(codes->begin(), codes->end(), [&record](const GeckoCode& code) {
      return code.user_defined && !code.built_in_code && code.name == record.name &&
             HashCode(code) == record.hash;
    });
  };

  // Forget the ones the player has deleted or changed
  std::erase_if(*records,
                [&](const RioCodeRecord& record) { return find_copy(record) == codes->end(); });

  for (const GeckoCode& code : *codes)
  {
    if (!code.user_defined || code.built_in_code ||
        std::any_of(records->begin(), records->end(),
                    [&](const RioCodeRecord& record) { return record.name == code.name; }))
    {
      continue;
    }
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

    // A beta only gets its own fixes, until it's released and becomes the normal code
    const RioCodeMajor* const target = record.beta && now->beta ? now : rio_code->Current();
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

    const RioCodeRecord new_record = MakeRecord(record.id, *target);
    if (new_record.name != record.name)
    {
      const auto same_name = std::find_if(codes->begin(), codes->end(), [&](const GeckoCode& c) {
        return c.name == new_record.name;
      });
      if (same_name != codes->end())
      {
        // Usually a released beta, next to the player's copy of the normal code
        const bool is_same_code =
            std::any_of(records->begin(), records->end(), [&](const RioCodeRecord& other) {
              return other.id == record.id && other.name == new_record.name;
            });
        if (!is_same_code)
        {
          ++i;
          continue;
        }
        same_name->enabled |= copy->enabled;
        changes.removed.push_back(record.name);
        remove();
        continue;
      }
    }

    if (new_record.name != record.name || new_record.hash != record.hash)
      changes.updated.push_back(new_record.name);
    GeckoCode updated = target->code;
    updated.enabled = copy->enabled;
    updated.default_enabled = copy->default_enabled;
    *copy = std::move(updated);
    record = new_record;
    ++i;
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

      const auto same_name = std::find_if(codes->begin(), codes->end(), [&](const GeckoCode& c) {
        return c.name == record.name;
      });
      if (same_name == codes->end())
      {
        codes->push_back(offered->code);
        records->push_back(record);
        changes.added.push_back(record.name);
      }
      else if (!same_name->built_in_code)
      {
        changes.skipped.push_back(record.name);
      }
    }
  }
  return changes;
}
}  // namespace Gecko
