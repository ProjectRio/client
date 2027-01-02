// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include <gtest/gtest.h>

#include <algorithm>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <fmt/format.h>

#include "Common/FileUtil.h"
#include "Common/IniFile.h"
#include "Common/TagSet.h"
#include "Core/Core.h"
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

Names NewNames(const RioCodeChanges& changes)
{
  Names result;
  for (const auto& [old_name, new_name] : changes.new_names)
    result.push_back(old_name + " > " + new_name);
  return result;
}

void ExpectNoChanges(const RioCodeChanges& changes)
{
  EXPECT_EQ(changes.added, Names{});
  EXPECT_EQ(changes.updated, Names{});
  EXPECT_EQ(changes.removed, Names{});
  EXPECT_EQ(changes.renamed, Names{});
  EXPECT_EQ(NewNames(changes), Names{});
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

// What a netplay host checks for newer codes
TEST(RioGeckoCodes, GameModeVersions)
{
  const auto parse = [](const std::string& codes) {
    return ParseGameModeVersions(R"({"Tag Set": [{"id": 1, "gecko_codes": )" + codes + "}]}");
  };
  EXPECT_EQ(parse(R"([{"gecko_code_version_id": 80}, {"gecko_code_version_id": 50}])"),
            (std::vector<int>{80, 50}));
  // The game mode's codes can all be taken out
  EXPECT_EQ(parse("[]"), std::vector<int>{});

  // The host keeps the codes it has if it can't read every one of the new ones
  EXPECT_FALSE(parse(R"([{"gecko_code_version_id": 80}, {"name": "Clock"}])"));
  EXPECT_FALSE(parse("[80]"));
  EXPECT_FALSE(parse("null"));
  for (const char* const bad : {"", "<html>404</html>", "[]", "{}", R"({"Tag Set": []})",
                                R"({"Tag Set": [3]})", R"({"Tag Set": [{"id": 1}]})"})
    EXPECT_FALSE(ParseGameModeVersions(bad)) << bad;
}

// A netplay host's versions, which can be older or newer than the player's
TEST(RioGeckoCodes, ExactVersions)
{
  const std::string json = R"({"Gecko Codes": [
      {"id": 5, "name": "Clock", "versions": [
          {"id": 50, "version": "1.0", "code": "04000000 00000001"},
          {"id": 51, "version": "1.1", "code": "04000000 00000002\n04000004 00000003"}]},
      {"id": 6, "name": "Broken", "versions": [{"id": 60, "version": "1.0"}, 3]}, 7,
      {"id": 8, "name": "Reach", "versions": [
          {"id": 80, "version": "2.0", "code": "04000000 00000009"}]}]})";
  const auto describe = [&](const std::vector<int>& ids) {
    Names result;
    const auto codes = ParseGeckoCodeVersions(json, ids);
    for (const Tag::GeckoCode& c : codes.value_or(std::vector<Tag::GeckoCode>{}))
      result.push_back(fmt::format("{}/{} {} {} {}", c.code_id, c.version_id, c.name, c.version, c.code));
    return result;
  };

  // In the host's order, because that's the order they're loaded in
  EXPECT_EQ(describe({80, 50}),
            (Names{"8/80 Reach 2.0 04000000 00000009", "5/50 Clock 1.0 04000000 00000001"}));
  EXPECT_EQ(describe({51}), Names{"5/51 Clock 1.1 04000000 00000002\n04000004 00000003"});

  // Playing with only some of them would desync
  EXPECT_FALSE(ParseGeckoCodeVersions(json, {50, 60}));
  EXPECT_FALSE(ParseGeckoCodeVersions(json, {50, 99}));
  EXPECT_TRUE(ParseGeckoCodeVersions(json, {}));
  for (const char* const bad : {"", "<html>404</html>", "[]", "{}", R"({"Gecko Codes": {}})"})
    EXPECT_FALSE(ParseGeckoCodeVersions(bad, {50})) << bad;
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
  // One with the same name stays, under another name
  Player player;
  player.codes.push_back(Custom("Clock", 9));
  player.codes[0].enabled = true;
  ExpectNoChanges(player.Launch(list));
  const RioCodeChanges changes = player.Download(list);
  EXPECT_EQ(changes.renamed, Names{"Clock (local)"});
  EXPECT_EQ(changes.added, Names{"Clock"});
  EXPECT_EQ(player.Codes(), (Names{"+Clock (local) 9", "Clock 2"}));
  ExpectNoChanges(player.Download(list));

  // Even if that name is taken too
  player.codes[1].codes[0].data = 0x77;
  EXPECT_EQ(player.Download(list).renamed, Names{"Clock (local 2)"});
  EXPECT_EQ(player.Codes(), (Names{"+Clock (local) 9", "Clock (local 2) 77", "Clock 2"}));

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
  ExpectNoChanges(built_in.Download(list));
  EXPECT_EQ(built_in.Codes(), Names{"Clock 9"});
}

TEST(RioGeckoCodes, KeepsEditedNotes)
{
  Player player;
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}})});
  player.Download(list);
  player.codes[0].notes = {"Ask Sam before turning this on"};
  player.codes[0].creator = "Me";
  ExpectNoChanges(player.Launch(list));
  ExpectNoChanges(player.Download(list));
  EXPECT_EQ(player.codes[0].notes, Names{"Ask Sam before turning this on"});
  EXPECT_EQ(player.codes[0].creator, "Me");

  // It's still Rio's code, so it gets fixes, which come with their own notes
  EXPECT_EQ(player.Launch(List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}})})).updated,
            Names{"Clock"});
  EXPECT_EQ(player.codes[0].notes, (Names{"Version 1.1", "What it does", "More"}));
}

TEST(RioGeckoCodes, IsRioCode)
{
  Player player;
  player.codes = {Custom("Mine", 9)};
  player.Download(List({CodeJson(5, "Clock", {{1, 0, 1}})}));
  ASSERT_EQ(player.Codes(), (Names{"Mine 9", "Clock 1"}));
  EXPECT_FALSE(Gecko::IsRioCode(player.codes[0], player.records));
  EXPECT_TRUE(Gecko::IsRioCode(player.codes[1], player.records));

  Gecko::GeckoCode edited = player.codes[1];
  edited.notes = {"My note"};
  edited.creator = "Me";
  EXPECT_TRUE(Gecko::IsRioCode(edited, player.records));
  edited.name = "My clock";
  EXPECT_FALSE(Gecko::IsRioCode(edited, player.records));
  edited = player.codes[1];
  edited.codes[0].data ^= 1;
  EXPECT_FALSE(Gecko::IsRioCode(edited, player.records));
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

// These are their real texts, because older versions are recognized by that
TEST(RioGeckoCodes, OlderVersions)
{
  const auto code = [](const std::string& name, const Names& lines) {
    GeckoCode result = Custom(name, 0);
    result.codes.clear();
    for (const std::string& line : lines)
      result.codes.push_back(*DeserializeLine(line));
    return result;
  };
  const auto json = [](u32 id, const std::string& name, const std::string& text) {
    std::string result = CodeJson(id, name, {{1, 0, 1}});
    return result.replace(result.find("04000000 00000001"), 17, text);
  };
  const auto list =
      List({json(5, "Disable Music", R"(04062AB0 38000000\n046CCCB0 38000000)"),
            json(6, "No Captain Required", R"(046527E0 380000FF\n0464FDAC 7F40D378)")});
  const GeckoCode old_music =
      code("Disable Music", {"280E877D 00000000", "C263F970 00000003", "38000001 3DC0800E",
                             "61CEFBA0 99EE0000", "39C00000 00000000", "E2000001 00000000"});
  const GeckoCode music = code("Disable Music", {"04062AB0 38000000", "046CCCB0 38000000"});
  const GeckoCode old_captain =
      code("No Captain", {"046527E0 380000FF", "C264FDAC 00000001", "7F40D378 00000000"});

  Player player;
  player.codes = {old_music, old_captain};
  player.codes[1].enabled = true;
  const RioCodeChanges changes = player.Launch(list);
  EXPECT_EQ(changes.updated, Names{"Disable Music"});
  EXPECT_EQ(NewNames(changes), Names{"No Captain > No Captain Required"});
  EXPECT_EQ(player.codes[0].codes.size(), 2u);
  EXPECT_FALSE(player.codes[0].enabled);
  EXPECT_EQ(player.codes[1].codes.size(), 2u);
  EXPECT_TRUE(player.codes[1].enabled);
  ExpectNoChanges(player.Launch(list));

  // Next to the current version, in either order, only that one stays, with its notes
  for (const bool old_first : {true, false})
  {
    Player both;
    both.codes = {old_music, music};
    both.codes[1].notes = {"My note"};
    if (!old_first)
      std::swap(both.codes[0], both.codes[1]);
    ExpectNoChanges(both.Launch(list));
    ASSERT_EQ(both.codes.size(), 1u);
    EXPECT_EQ(both.codes[0].name, "Disable Music");
    EXPECT_EQ(both.codes[0].notes, Names{"My note"});
    EXPECT_TRUE(IsRioCode(both.codes[0], both.records));
  }

  // One that was on under its old name turns the current one on
  Player renamed;
  renamed.Download(list);
  renamed.codes.push_back(old_captain);
  renamed.codes.back().enabled = true;
  const RioCodeChanges merged = renamed.Launch(list);
  EXPECT_EQ(NewNames(merged), Names{"No Captain > No Captain Required"});
  EXPECT_EQ(merged.removed, Names{});
  ASSERT_EQ(renamed.codes.size(), 2u);
  EXPECT_EQ(renamed.codes[1].name, "No Captain Required");
  EXPECT_TRUE(renamed.codes[1].enabled);

  // A changed one is the player's
  Player edited;
  edited.codes = {old_captain};
  edited.codes[0].codes[0].data ^= 1;
  ExpectNoChanges(edited.Launch(list));
}

// Older clients could leave two versions of a code in the list under one name
TEST(RioGeckoCodes, SameNameAsRiosCopy)
{
  Player player;
  player.codes = {Custom("Clock", 9), Custom("Clock", 1), Custom("Clock", 8)};
  player.codes[0].enabled = player.codes[1].enabled = player.codes[2].enabled = true;
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}})});
  EXPECT_EQ(player.Launch(list).renamed, (Names{"Clock (local)", "Clock (local 2)"}));
  EXPECT_EQ(player.Codes(), (Names{"+Clock (local) 9", "+Clock 1", "+Clock (local 2) 8"}));
  ExpectNoChanges(player.Launch(list));

  // With Rio's under a new name, the player's can keep the old one
  Player renamed;
  renamed.codes = {Custom("Clock", 1)};
  renamed.Launch(list);
  renamed.codes.push_back(Custom("Clock", 9));
  EXPECT_EQ(renamed.Launch(List({CodeJson(5, "Timer", {{1, 0, 1}})})).renamed, Names{});
  EXPECT_EQ(renamed.Codes(), (Names{"Timer 1", "Clock 9"}));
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
  EXPECT_EQ(NewNames(changes), Names{"Monty 70 Speed > Monty Mole 70 Speed"});
  EXPECT_EQ(changes.updated, Names{});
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
  EXPECT_EQ(NewNames(changes), Names{"Clock v2 (Beta) > Clock"});
  EXPECT_EQ(changes.removed, Names{});
  EXPECT_EQ(player.Codes(), Names{"+Clock 3"});

  // Someone with only the beta keeps it, as the normal code
  Player only_beta = before;
  only_beta.codes.erase(only_beta.codes.begin());
  EXPECT_EQ(NewNames(only_beta.Launch(released)), Names{"Clock v2 (Beta) > Clock"});
  EXPECT_EQ(only_beta.Codes(), Names{"+Clock 3"});

  // A beta that didn't work out goes, and the next one is a separate code
  Player tester = before;
  changes = tester.Download(
      List({CodeJson(5, "Clock", {{1, 0, 1}, {2, 1, 3, true, true}, {3, 0, 4, true}})}));
  EXPECT_EQ(changes.removed, Names{"Clock v2 (Beta)"});
  EXPECT_EQ(changes.added, Names{"Clock v3 (Beta)"});
  EXPECT_EQ(tester.Codes(), (Names{"Clock 1", "Clock v3 (Beta) 4"}));
}

TEST(RioGeckoCodes, BackToBeta)
{
  Player player;
  player.Download(List({CodeJson(5, "Clock", {{1, 0, 1}})}));
  player.codes[0].enabled = true;
  const Player before = player;

  // The player's copy becomes the beta, still on, instead of getting a second one next to it
  const auto beta = List({CodeJson(5, "Clock", {{1, 0, 1, true}})});
  EXPECT_EQ(NewNames(player.Launch(beta)), Names{"Clock > Clock v1 (Beta)"});
  EXPECT_EQ(player.Codes(), Names{"+Clock v1 (Beta) 1"});
  ExpectNoChanges(player.Download(beta));

  // It gets the beta's fixes, and becomes the normal code again
  const auto fixed = List({CodeJson(5, "Clock", {{1, 0, 1, true}, {1, 1, 2, true}})});
  EXPECT_EQ(player.Launch(fixed).updated, Names{"Clock v1 (Beta)"});
  const auto released = List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}})});
  EXPECT_EQ(NewNames(player.Launch(released)), Names{"Clock v1 (Beta) > Clock"});
  EXPECT_EQ(player.Codes(), Names{"+Clock 2"});

  // Retired as well, it goes
  Player retired = before;
  retired.Launch(List({CodeJson(5, "Clock", {{1, 0, 1, true, true}})}));
  EXPECT_EQ(retired.Codes(), Names{});

  // With another version out, that takes its place
  Player other = before;
  other.Launch(List({CodeJson(5, "Clock", {{1, 0, 1, true}, {2, 0, 3}})}));
  EXPECT_EQ(other.Codes(), Names{"+Clock 3"});
}

TEST(RioGeckoCodes, Renamed)
{
  Player player;
  player.Download(List({CodeJson(5, "Clock", {{1, 0, 1}})}));
  const auto renamed = List({CodeJson(5, "Pitch = Clock", {{1, 0, 1}})});
  EXPECT_EQ(NewNames(player.Launch(renamed)), Names{"Clock > Pitch = Clock"});
  EXPECT_EQ(player.Codes(), Names{"Pitch = Clock 1"});

  // A code of the player's own gives up its name, and stays on
  player.codes.push_back(Custom("Timer", 9));
  player.codes[1].enabled = true;
  const auto timer = List({CodeJson(5, "Timer", {{1, 0, 1}, {1, 1, 2}})});
  const RioCodeChanges changes = player.Launch(timer);
  EXPECT_EQ(NewNames(changes), Names{"Pitch = Clock > Timer"});
  EXPECT_EQ(changes.updated, Names{});
  EXPECT_EQ(changes.renamed, Names{"Timer (local)"});
  EXPECT_EQ(player.Codes(), (Names{"Timer 2", "+Timer (local) 9"}));
  ExpectNoChanges(player.Launch(timer));

  // A built-in one can't, so the fix goes in under the old name
  Player built_in;
  built_in.Download(List({CodeJson(5, "Clock", {{1, 0, 1}})}));
  built_in.codes.push_back(Custom("Timer", 9));
  built_in.codes[1].built_in_code = true;
  EXPECT_EQ(built_in.Launch(timer).updated, Names{"Clock"});
  EXPECT_EQ(built_in.Codes(), (Names{"Clock 2", "Timer 9"}));
  ExpectNoChanges(built_in.Launch(timer));

  // When one of Rio's takes the name of another, neither counts as the player's
  Player both;
  both.Download(List({CodeJson(5, "A", {{1, 0, 1}}), CodeJson(6, "B", {{1, 0, 6}})}));
  const auto moved =
      List({CodeJson(5, "B", {{1, 0, 1}, {1, 1, 2}}), CodeJson(6, "C", {{1, 0, 6}})});
  EXPECT_EQ(both.Launch(moved).renamed, Names{});
  EXPECT_EQ(both.Codes(), (Names{"A 2", "C 6"}));
  EXPECT_EQ(NewNames(both.Launch(moved)), Names{"A > B"});
  EXPECT_EQ(both.Codes(), (Names{"B 2", "C 6"}));
}

TEST(RioGeckoCodes, UpdateAndSave)
{
  const std::string dir = File::CreateTempDir();
  ASSERT_FALSE(dir.empty());
  const auto list = List({CodeJson(5, "Clock", {{1, 0, 1}})});
  const auto fixed = List({CodeJson(5, "Clock", {{1, 0, 1}, {1, 1, 2}})});

  // The first download makes the file, and later updates go by the records in it
  const std::string path = dir + "/codes.ini";
  std::vector<GeckoCode> codes{Custom("Clock", 9)};
  ASSERT_TRUE(UpdateAndSaveRioCodes(list, true, path, &codes));
  const auto changes = UpdateAndSaveRioCodes(fixed, false, path, &codes);
  ASSERT_TRUE(changes);
  EXPECT_EQ(changes->updated, Names{"Clock"});
  Common::IniFile saved;
  ASSERT_TRUE(saved.Load(path));
  Player player;
  player.codes = LoadCodes(Common::IniFile{}, saved, "", false);
  player.records = LoadRioCodeRecords(saved);
  EXPECT_EQ(player.Codes(), (Names{"Clock (local) 9", "Clock 2"}));
  ExpectNoChanges(player.Launch(fixed));

  // Nothing changes if the file can't be written
  codes = {Custom("Clock", 1)};
  EXPECT_FALSE(UpdateAndSaveRioCodes(fixed, true, dir + "/missing/codes.ini", &codes));
  ASSERT_EQ(codes.size(), 1u);
  EXPECT_EQ(codes[0].codes[0].data, 1u);

  File::DeleteDirRecursively(dir);
}

TEST(RioGeckoCodes, GameModesCanDisableUnlimitedExtraInnings)
{
  const auto built_in = [](bool netplay) {
    const auto codes = LoadCodes(Common::IniFile{}, Common::IniFile{}, "GYQE01", netplay);
    return std::ranges::any_of(codes, [](const GeckoCode& code) {
      return code.name == "Unlimited Extra Innings" && code.built_in_code && code.enabled &&
             !code.codes.empty();
    });
  };
  // A Game Mode the way Rio Web sends it, with one tag
  const auto game_mode = [](int id, const std::string& name) {
    picojson::value json;
    const std::string error = picojson::parse(
        json, fmt::format(R"({{"id": 1, "name": "Mode", "gecko_codes": [], "tags": [{{"id": {}, )"
                          R"("name": "{}", "type": "Component", "active": true, "comm_id": 54, )"
                          R"("date_created": 0, "desc": ""}}]}})",
                          id, name));
    EXPECT_TRUE(error.empty()) << error;
    const auto parsed = Tag::convertPicoJsonTagSet(json);
    EXPECT_TRUE(parsed);
    return parsed;
  };

  EXPECT_TRUE(built_in(false));
  EXPECT_TRUE(built_in(true));

  // Local play and netplay each go by their own Game Mode
  Core::SetTagSet(game_mode(565, "Disable Unlimited Extra Innings"), false);
  EXPECT_FALSE(built_in(false));
  EXPECT_TRUE(built_in(true));
  Core::SetTagSet(std::nullopt, false);
  Core::SetTagSet(game_mode(565, "Disable Unlimited Extra Innings"), true);
  EXPECT_TRUE(built_in(false));
  EXPECT_FALSE(built_in(true));

  // It goes by the tag's ID, not its name
  Core::SetTagSet(game_mode(565, "Renamed"), true);
  EXPECT_FALSE(built_in(true));
  Core::SetTagSet(game_mode(566, "Disable Unlimited Extra Innings"), true);
  EXPECT_TRUE(built_in(true));
  Core::SetTagSet(std::nullopt, true);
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
