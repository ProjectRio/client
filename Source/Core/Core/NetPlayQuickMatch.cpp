// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/NetPlayQuickMatch.h"

#include <utility>

#include <SFML/Network/Packet.hpp>
#include <fmt/format.h>

namespace NetPlay
{
namespace
{
// A roster is about 1 KB, plus any fields that other tools added to it
constexpr size_t MAX_ROSTER_SIZE = 16 * 1024;

std::optional<MSBRoster::Roster> ReadRoster(const std::string& json)
{
  if (json.size() > MAX_ROSTER_SIZE)
    return std::nullopt;
  std::string error;
  std::optional<MSBRoster::Roster> roster = MSBRoster::FromJson(json, &error);
  if (!roster || roster->IsReadOnly() || !MSBRoster::GetProblems(*roster).empty())
    return std::nullopt;
  // It's written again to send it on, which can make it longer. The others would refuse it then.
  if (MSBRoster::ToJson(*roster).size() > MAX_ROSTER_SIZE)
    return std::nullopt;
  return roster;
}
}  // namespace

std::string GetQuickMatchRosterJson(const MSBRoster::Roster& roster)
{
  if (roster.IsReadOnly() || !MSBRoster::GetProblems(roster).empty())
    return {};

  std::string json = MSBRoster::ToJson(roster);
  if (json.size() <= MAX_ROSTER_SIZE)
    return json;

  // The match doesn't need the fields this version doesn't know
  MSBRoster::Roster sent = roster;
  sent.unknown_fields.clear();
  for (MSBRoster::Player& player : sent.players)
    player.unknown_fields.clear();
  return MSBRoster::ToJson(sent);
}

void QuickMatch::OnChanged()
{
  m_revision++;
  for (Side& side : m_sides)
    side.ready = false;
}

bool QuickMatch::SetAllowed(bool allowed)
{
  m_allowed = allowed;
  return !allowed && SetEnabled(false);
}

bool QuickMatch::SetNoCaptainAllowed(bool allowed)
{
  if (m_no_captain_allowed == allowed)
    return false;
  m_no_captain_allowed = allowed;
  // The match that's starting was already made
  if (!m_locked)
    OnChanged();
  return true;
}

bool QuickMatch::NeedsCaptain(size_t side) const
{
  return !m_no_captain_allowed && m_sides[side].roster && m_sides[side].roster->no_captain;
}

bool QuickMatch::SetEnabled(bool enabled)
{
  if (m_locked || m_enabled == enabled || (enabled && !m_allowed))
    return false;
  m_enabled = enabled;
  OnChanged();
  return true;
}

bool QuickMatch::SetSettings(const MSBNewMatch::Settings& settings)
{
  if (m_locked || m_settings == settings)
    return false;
  m_settings = settings;
  OnChanged();
  return true;
}

bool QuickMatch::SetPlayers(const Players& players)
{
  // Allowed while locked. The match that's starting was already made, and whoever leaves shouldn't
  // still have a side afterwards.
  bool changed = false;
  for (size_t i = 0; i < NUM_SIDES; i++)
  {
    Side& side = m_sides[i];
    if (side.pid != players[i].pid)
      side.roster.reset();
    else if (side.port == players[i].port && side.player_name == players[i].player_name)
      continue;
    side.pid = players[i].pid;
    side.port = players[i].port;
    side.player_name = players[i].player_name;
    changed = true;
  }
  if (changed)
    OnChanged();
  return changed;
}

bool QuickMatch::CanChange(PlayerId sender, u8 side) const
{
  return m_enabled && !m_locked && side < NUM_SIDES && sender != 0 && m_sides[side].pid == sender;
}

bool QuickMatch::SetRoster(PlayerId sender, u8 side, const std::string& roster_json)
{
  if (!CanChange(sender, side))
    return false;

  std::optional<MSBRoster::Roster> roster = ReadRoster(roster_json);
  std::optional<MSBRoster::Roster>& current = m_sides[side].roster;
  if (roster.has_value() == current.has_value() &&
      (!roster || MSBRoster::ToJson(*roster) == MSBRoster::ToJson(*current)))
  {
    return false;
  }
  current = std::move(roster);
  OnChanged();
  return true;
}

bool QuickMatch::SetReady(PlayerId sender, u8 side, u32 revision, bool ready)
{
  if (!CanChange(sender, side) || revision != m_revision || m_sides[side].ready == ready ||
      (ready && (!m_sides[side].roster || NeedsCaptain(side))))
  {
    return false;
  }
  m_sides[side].ready = ready;
  return true;
}

std::string QuickMatch::GetProblem() const
{
  if (!m_allowed)
    return "This Game Mode doesn't allow Quick Match.";
  if (m_sides[0].pid == 0)
    return "Quick Match needs a player on port 1.";
  if (m_sides[1].pid == 0)
    return "Quick Match needs a second player, on port 2, 3 or 4.";

  const std::string& name1 = m_sides[0].player_name;
  const std::string& name2 = m_sides[1].player_name;
  if (!m_sides[0].roster && !m_sides[1].roster)
    return fmt::format("{} and {} haven't chosen rosters for the Quick Match.", name1, name2);
  if (!m_sides[0].roster || !m_sides[1].roster)
  {
    return fmt::format("{} hasn't chosen a roster for the Quick Match.",
                       !m_sides[0].roster ? name1 : name2);
  }
  for (size_t i = 0; i < NUM_SIDES; i++)
  {
    if (NeedsCaptain(i))
    {
      return fmt::format("This Game Mode needs a captain, and {}'s roster doesn't have one.",
                         m_sides[i].player_name);
    }
  }
  if (!m_sides[0].ready && !m_sides[1].ready)
    return fmt::format("{} and {} aren't ready for the Quick Match.", name1, name2);
  if (!m_sides[0].ready || !m_sides[1].ready)
  {
    return fmt::format("{} isn't ready for the Quick Match.", !m_sides[0].ready ? name1 : name2);
  }
  if (!CreateMatch())
    return "The Quick Match settings aren't valid.";
  return {};
}

bool QuickMatch::Unlock()
{
  if (!m_locked)
    return false;
  m_locked = false;
  // Everyone readies up again for the next game
  OnChanged();
  return true;
}

std::optional<MSBQuickMatchGameState> QuickMatch::CreateMatch() const
{
  if (!m_sides[0].roster || !m_sides[1].roster)
    return std::nullopt;

  MSBNewMatch::Settings settings = m_settings;
  settings.player1_cpu_level.reset();
  settings.player2_cpu_level.reset();
  settings.player2_port = m_sides[1].port;
  return MSBNewMatch::Create(*m_sides[0].roster, *m_sides[1].roster, settings);
}

void QuickMatch::Write(sf::Packet& packet) const
{
  packet << m_no_captain_allowed << m_enabled << m_locked << m_revision;
  packet << m_settings.stadium << m_settings.innings << m_settings.star_skills << m_settings.mercy
         << m_settings.player1_is_home;
  for (const Side& side : m_sides)
  {
    packet << side.pid << side.port << side.player_name << side.ready;
    packet << (side.roster ? MSBRoster::ToJson(*side.roster) : std::string{});
  }
}

bool QuickMatch::Read(sf::Packet& packet)
{
  QuickMatch match;
  packet >> match.m_no_captain_allowed >> match.m_enabled >> match.m_locked >> match.m_revision;
  packet >> match.m_settings.stadium >> match.m_settings.innings >> match.m_settings.star_skills >>
      match.m_settings.mercy >> match.m_settings.player1_is_home;
  for (Side& side : match.m_sides)
  {
    std::string json;
    packet >> side.pid >> side.port >> side.player_name >> side.ready;
    packet >> json;
    if (!json.empty())
    {
      side.roster = ReadRoster(json);
      if (!side.roster)
        return false;
    }
  }
  if (!packet)
    return false;
  *this = std::move(match);
  return true;
}
}  // namespace NetPlay
