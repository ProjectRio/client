// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <fmt/format.h>

#include "Common/IniFile.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/RioGeckoCodes.h"

using namespace Gecko;
using Names = std::vector<std::string>;

namespace
{
struct Version
{
  u32 major;
  u32 minor;
  u32 data;  // What the code writes, so that versions differ
  bool beta = false;
  bool retired = false;
};

// One code the way Rio Web sends it.
std::string CodeJson(u32 id, const std::string& name, const std::vector<Version>& versions,
                     bool in_download_list = true)
{
  std::string majors, history;
  for (size_t i = 0; i < versions.size(); ++i)
  {
    const Version& v = versions[i];
    history += fmt::format(
        R"({}{{"id": 1, "major": {}, "version": "{}.{}", "code": "04000000 {:08x}\n", )"
        R"("authors": "A, B", "description": "What it does\n\nMore"}})",
        i ? "," : "", v.major, v.major, v.minor, v.data);
    if (i + 1 == versions.size() || versions[i + 1].major != v.major)
    {
      majors += fmt::format(R"({}{{"major": {}, "retired": {}, "beta": {}}})",
                            majors.empty() ? "" : ",", v.major, v.retired, v.beta);
    }
  }
  return fmt::format(
      R"({{"id": {}, "name": "{}", "in_download_list": {}, "majors": [{}], "versions": [{}]}})", id,
      name, in_download_list, majors, history);
}

std::vector<RioCode> List(const Names& codes)
{
  std::string json;
  for (const std::string& code : codes)
    json += (json.empty() ? "" : ",") + code;
  return ParseRioCodes(R"({"Gecko Codes": [)" + json + "]}").value_or(std::vector<RioCode>{});
}

GeckoCode Custom(const std::string& name, u32 data)
{
  GeckoCode code;
  code.name = name;
  code.user_defined = true;
  code.codes.push_back({0x04000000, data, fmt::format("04000000 {:08X}", data)});
  return code;
}

class Player
{
public:
  RioCodeChanges Download(const std::vector<RioCode>& list)
  {
    return UpdateRioCodes(list, true, &codes, &records);
  }
  RioCodeChanges Launch(const std::vector<RioCode>& list)
  {
    return UpdateRioCodes(list, false, &codes, &records);
  }
  // Each code's name and what it writes, with a + if it's on
  Names Codes() const
  {
    Names result;
    for (const GeckoCode& c : codes)
      result.push_back(fmt::format("{}{} {:X}", c.enabled ? "+" : "", c.name, c.codes[0].data));
    return result;
  }

  std::vector<GeckoCode> codes;
  std::vector<RioCodeRecord> records;
};

void ExpectNoChanges(const RioCodeChanges& changes)
{
  EXPECT_EQ(changes.added, Names{});
  EXPECT_EQ(changes.updated, Names{});
  EXPECT_EQ(changes.removed, Names{});
}
}  // namespace

TEST(RioGeckoCodes, Parse)
{
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}, {2, 0, 3, true}})});
  ASSERT_EQ(list.size(), 1u);
  ASSERT_EQ(list[0].majors.size(), 2u);
  const RioCodeMajor* const current = list[0].Current();
  ASSERT_TRUE(current);
  EXPECT_EQ(current->version, "1.1");
  EXPECT_EQ(current->code.name, "Clock");
  EXPECT_EQ(current->code.creator, "A, B");
  EXPECT_EQ(current->code.notes, (Names{"Version 1.1", "What it does", "More"}));
  ASSERT_TRUE(list[0].Beta());
  EXPECT_EQ(list[0].Beta()->code.name, "Clock v2 (Beta)");

  for (const char* const bad :
       {"", "<html>404</html>", "[]", "{}", "null", R"({"Gecko Codes": {}})",
        R"({"Gecko Codes": []})", R"({"Gecko Codes": [3, {"id": 1}]})"})
  {
    EXPECT_FALSE(ParseRioCodes(bad)) << bad;
  }

  // One that can't be read is left out, and the rest still work
  std::string broken = CodeJson(6, "Broken", {{1, 0, 1}});
  broken.replace(broken.find("04000000"), 8, "not code");
  EXPECT_EQ(List({broken, CodeJson(5, "Clock", {{1, 0, 1}})}).size(), 1u);
}

TEST(RioGeckoCodes, DownloadAndUpdate)
{
  Player player;
  player.codes.push_back(Custom("Mine", 9));
  const auto first =
      List({CodeJson(5, "Clock", {{1, 0, 1}}), CodeJson(6, "Hidden", {{1, 0, 6}}, false)});
  EXPECT_EQ(player.Download(first).added, Names{"Clock"});
  EXPECT_EQ(player.Codes(), (Names{"Mine 9", "Clock 1"}));
  ExpectNoChanges(player.Download(first));

  // A fix keeps the code on and in its place. New codes wait until the player downloads again.
  player.codes[1].enabled = true;
  player.codes.push_back(Custom("Also mine", 8));
  const auto fixed =
      List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}}), CodeJson(7, "New", {{1, 0, 7}})});
  EXPECT_EQ(player.Launch(fixed).updated, Names{"Clock"});
  EXPECT_EQ(player.Codes(), (Names{"Mine 9", "+Clock 2", "Also mine 8"}));
  ExpectNoChanges(player.Launch(fixed));

  // A code the player removed doesn't come back by itself
  player.codes.erase(player.codes.begin() + 1);
  ExpectNoChanges(player.Launch(first));
  EXPECT_TRUE(player.records.empty());
  EXPECT_EQ(player.Download(first).added, Names{"Clock"});
}

TEST(RioGeckoCodes, LeavesCustomCodesAlone)
{
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}})});
  // One with the same name is never replaced
  Player player;
  player.codes.push_back(Custom("Clock", 9));
  const RioCodeChanges changes = player.Download(list);
  EXPECT_EQ(changes.skipped, Names{"Clock"});
  ExpectNoChanges(changes);
  EXPECT_EQ(player.Codes(), Names{"Clock 9"});

  // An edited or renamed one counts as the player's own, even when Rio retires the code
  const auto retired =
      List({CodeJson(5, "Clock", {{1, 0, 1, false, true}, {1, 1, 2, false, true}})});
  Player editor;
  editor.Download(list);
  editor.codes[0].codes[0].data = 0x77;
  ExpectNoChanges(editor.Launch(retired));
  EXPECT_EQ(editor.Codes(), Names{"Clock 77"});
  Player renamer;
  renamer.Download(list);
  renamer.codes[0].name = "My clock";
  ExpectNoChanges(renamer.Launch(retired));
  EXPECT_EQ(renamer.Codes(), Names{"My clock 2"});

  // One the client itself adds isn't the player's, so there's nothing to tell them
  Player built_in;
  built_in.codes.push_back(Custom("Clock", 9));
  built_in.codes[0].built_in_code = true;
  const RioCodeChanges built_in_changes = built_in.Download(list);
  EXPECT_EQ(built_in_changes.skipped, Names{});
  ExpectNoChanges(built_in_changes);
}

TEST(RioGeckoCodes, CopiesFromBeforeRioKeptRecords)
{
  // Any of Rio's versions is recognized, not just the newest
  Player player;
  player.codes.push_back(Custom("Clock", 1));
  player.codes.push_back(Custom("Reach", 6));
  player.codes.push_back(Custom("My clock", 1));
  player.codes[0].enabled = true;
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}}),
                          CodeJson(6, "Reach", {{1, 0, 6, false, true}})});
  const RioCodeChanges changes = player.Launch(list);
  EXPECT_EQ(changes.updated, Names{"Clock"});
  EXPECT_EQ(changes.removed, Names{"Reach"});
  EXPECT_EQ(player.Codes(), (Names{"+Clock 2", "My clock 1"}));

  // A retired version with the same text as the current one is taken for the current one
  Player same;
  same.codes.push_back(Custom("Clock", 1));
  ExpectNoChanges(same.Launch(List({CodeJson(5, "Clock", {{1, 0, 1, false, true}, {2, 0, 1}})})));
  EXPECT_EQ(same.Codes(), Names{"Clock 1"});
}

TEST(RioGeckoCodes, CopiesFromThePastebin)
{
  // The pastebin had another name for this one
  GeckoCode monty = Custom("Monty 70 Speed", 0x46);
  monty.codes[0].address = 0x0034F50F;
  monty.enabled = true;
  Player player;
  player.codes = {monty, Custom("Monty 70 Speed", 9)};
  player.codes[1].name = "Pitch Clock v2.1";  // Not the text it had there, so it's the player's

  std::string json = CodeJson(5, "Monty Mole 70 Speed", {{1, 0, 0x46}, {1, 1, 0x47}});
  json.replace(json.find("04000000"), 8, "0034F50F");
  const auto list = List({json, CodeJson(6, "Pitch Clock", {{1, 0, 9}})});
  const RioCodeChanges changes = player.Launch(list);
  EXPECT_EQ(changes.updated, Names{"Monty Mole 70 Speed"});
  EXPECT_EQ(player.Codes(), (Names{"+Monty Mole 70 Speed 47", "Pitch Clock v2.1 9"}));
  ExpectNoChanges(player.Launch(list));
}

TEST(RioGeckoCodes, Retired)
{
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}}), CodeJson(6, "Reach", {{1, 0, 6}})});
  Player player;
  player.Download(list);
  // A retired code goes, or becomes its newer version if it has one
  const auto retired = List({CodeJson(5, "Clock", {{1, 0, 1, false, true}}),
                             CodeJson(6, "Reach", {{1, 0, 6, false, true}, {2, 0, 7}})});
  const RioCodeChanges changes = player.Launch(retired);
  EXPECT_EQ(changes.removed, Names{"Clock"});
  EXPECT_EQ(changes.updated, Names{"Reach"});
  EXPECT_EQ(player.Codes(), Names{"Reach 7"});

  // One that's missing, or no longer offered, stays as it is
  ExpectNoChanges(player.Launch(List({CodeJson(5, "Clock", {{1, 0, 1}})})));
  ExpectNoChanges(player.Launch(List({CodeJson(6, "Reach", {{2, 0, 7}, {2, 1, 8}}, false)})));
  EXPECT_EQ(player.Codes(), Names{"Reach 7"});
  EXPECT_EQ(player.records.size(), 1u);
}

TEST(RioGeckoCodes, Betas)
{
  const auto beta = List({CodeJson(5, "Clock", {{1, 0, 1}, {2, 0, 2, true}})});
  Player player;
  EXPECT_EQ(player.Download(beta).added, (Names{"Clock", "Clock v2 (Beta)"}));
  player.codes[1].enabled = true;
  const auto fixed_beta =
      List({CodeJson(5, "Clock", {{1, 0, 1}, {2, 0, 2, true}, {2, 1, 3, true}})});
  EXPECT_EQ(player.Launch(fixed_beta).updated, Names{"Clock v2 (Beta)"});
  EXPECT_EQ(player.Codes(), (Names{"Clock 1", "+Clock v2 (Beta) 3"}));

  // Once it's released there's one Clock again, still on
  const Player before = player;
  const auto released = List({CodeJson(5, "Clock", {{1, 0, 1}, {2, 1, 3}})});
  RioCodeChanges changes = player.Launch(released);
  EXPECT_EQ(changes.updated, Names{"Clock"});
  EXPECT_EQ(changes.removed, Names{"Clock v2 (Beta)"});
  EXPECT_EQ(player.Codes(), Names{"+Clock 3"});

  // Someone with only the beta keeps it, as the normal code
  Player only_beta = before;
  only_beta.codes.erase(only_beta.codes.begin());
  EXPECT_EQ(only_beta.Launch(released).updated, Names{"Clock"});
  EXPECT_EQ(only_beta.Codes(), Names{"+Clock 3"});

  // A beta that didn't work out goes, and the next one is a separate code
  Player tester = before;
  changes = tester.Download(
      List({CodeJson(5, "Clock", {{1, 0, 1}, {2, 1, 3, true, true}, {3, 0, 4, true}})}));
  EXPECT_EQ(changes.removed, Names{"Clock v2 (Beta)"});
  EXPECT_EQ(changes.added, Names{"Clock v3 (Beta)"});
  EXPECT_EQ(tester.Codes(), (Names{"Clock 1", "Clock v3 (Beta) 4"}));
}

TEST(RioGeckoCodes, Renamed)
{
  Player player;
  player.Download(List({CodeJson(5, "Clock", {{1, 0, 1}})}));
  const auto renamed = List({CodeJson(5, "Pitch = Clock", {{1, 0, 1}})});
  EXPECT_EQ(player.Launch(renamed).updated, Names{"Pitch = Clock"});
  EXPECT_EQ(player.Codes(), Names{"Pitch = Clock 1"});

  // Unless the player already uses that name
  player.codes.push_back(Custom("Timer", 9));
  ExpectNoChanges(player.Launch(List({CodeJson(5, "Timer", {{1, 0, 1}, {1, 1, 2}})})));
  EXPECT_EQ(player.Codes(), (Names{"Pitch = Clock 1", "Timer 9"}));
}

TEST(RioGeckoCodes, RecordsSurviveTheIniFile)
{
  const auto list = List({CodeJson(5, "Pitch = Clock; #1", {{1, 0, 1}, {2, 0, 2, true}})});
  Player player;
  player.codes.push_back(Custom("Mine", 9));
  player.Download(list);
  player.codes[1].enabled = true;
  Common::IniFile ini;
  SaveCodes(ini, player.codes);
  SaveRioCodeRecords(ini, player.records);

  const std::string path = testing::TempDir() + "RioGeckoCodesTest.ini";
  ASSERT_TRUE(ini.Save(path));
  Common::IniFile loaded;
  ASSERT_TRUE(loaded.Load(path));
  std::remove(path.c_str());

  Player again;
  again.codes = LoadCodes(Common::IniFile{}, loaded, "", false);
  again.records = LoadRioCodeRecords(loaded);
  EXPECT_EQ(again.Codes(), player.Codes());
  ASSERT_EQ(again.records.size(), 2u);
  EXPECT_EQ(again.records[1].name, "Pitch = Clock; #1 v2 (Beta)");
  EXPECT_TRUE(again.records[1].beta);
  ExpectNoChanges(again.Download(list));
}
