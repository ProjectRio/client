// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <optional>
#include <string>

#include "Common/CommonTypes.h"
#include "Core/MSB_NewMatch.h"
#include "Core/MSB_Roster.h"
#include "Core/NetPlayProto.h"

namespace sf
{
class Packet;
}

namespace NetPlay
{
// A match from two saved rosters being set up in the lobby (see MSBNewMatch).
//
// The server has the only copy that counts. It sends the whole thing to everyone after each change,
// so all clients see the same lineups and start the same match.
class QuickMatch
{
public:
  struct Side
  {
    PlayerId pid = 0;  // 0 means nobody has the port
    u8 port = 0;       // Counts from 1
    std::string player_name;
    // Always complete when set
    std::optional<MSBRoster::Roster> roster;
    bool ready = false;
  };

  // Player 1 is on port 1. Player 2 is on the first of the other ports that's taken.
  static constexpr size_t NUM_SIDES = 2;
  using Players = std::array<Side, NUM_SIDES>;

  // Whether the lobby's Game Mode lets it be enabled
  bool IsAllowed() const { return m_allowed; }
  // Whether the Game Mode lets a team have no captain
  bool IsNoCaptainAllowed() const { return m_no_captain_allowed; }
  bool IsEnabled() const { return m_enabled; }
  // From when the host starts the game until it ends. Nothing can be changed.
  bool IsLocked() const { return m_locked; }
  u32 GetRevision() const { return m_revision; }
  const MSBNewMatch::Settings& GetSettings() const { return m_settings; }
  const Side& GetSide(size_t side) const { return m_sides[side]; }

  // Each returns whether anything changed. Any change to the match clears both ready marks and
  // gives it a new revision.
  bool SetAllowed(bool allowed);
  bool SetNoCaptainAllowed(bool allowed);
  bool SetEnabled(bool enabled);
  bool SetSettings(const MSBNewMatch::Settings& settings);
  // Only pid, port and player_name are used. A side with a new player loses its roster.
  bool SetPlayers(const Players& players);
  bool SetRoster(PlayerId sender, u8 side, const std::string& roster_json);
  // revision is the one the player was looking at. If the match has changed since, they haven't
  // agreed to it, so this does nothing.
  bool SetReady(PlayerId sender, u8 side, u32 revision, bool ready);

  // Whether the side has a roster that the Game Mode doesn't allow
  bool NeedsCaptain(size_t side) const;
  // What still has to happen before the match can start. Empty when it's ready.
  std::string GetProblem() const;
  void Lock() { m_locked = true; }
  bool Unlock();

  std::optional<MSBQuickMatchGameState> CreateMatch() const;

  void Write(sf::Packet& packet) const;
  // Returns false if the packet is damaged
  bool Read(sf::Packet& packet);

private:
  void OnChanged();
  bool CanChange(PlayerId sender, u8 side) const;

  bool m_allowed = true;  // Only the server uses this, so it isn't sent
  bool m_no_captain_allowed = true;
  bool m_enabled = false;
  bool m_locked = false;
  u32 m_revision = 0;
  MSBNewMatch::Settings m_settings;
  Players m_sides;
};

// The roster as it's sent to other players, or an empty string if it can't be played. Fields this
// version doesn't know are sent too, unless they make it too big.
std::string GetQuickMatchRosterJson(const MSBRoster::Roster& roster);
}  // namespace NetPlay
