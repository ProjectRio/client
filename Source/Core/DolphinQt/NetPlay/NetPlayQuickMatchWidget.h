// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <string>
#include <vector>

#include <QWidget>

#include "Core/MSB_Roster.h"
#include "Core/NetPlayQuickMatch.h"

class LineupWidget;
class MatchSettingsWidget;
class QComboBox;
class QLabel;
class QPushButton;

// The lobby's view of a match from two saved rosters. The host picks the settings, and each player
// picks their own roster and changes its lineup. Everyone sees all of it.
class NetPlayQuickMatchWidget final : public QWidget
{
  Q_OBJECT
public:
  explicit NetPlayQuickMatchWidget(QWidget* parent = nullptr);

  // Forgets everything from the last lobby
  void Reset();
  // The server sent the match
  void SetMatch(const NetPlay::QuickMatch& match, NetPlay::PlayerId local_pid, bool is_host);
  // Reads the Rosters folder again
  void ReloadRosters();

signals:
  void SettingsChanged(const MSBNewMatch::Settings& settings);
  void RosterChanged(int side, const std::string& roster_json);
  void ReadyChanged(int side, u32 revision, bool ready);
  // A lineup was saved to its roster's file
  void RosterSaved();

private:
  struct Side
  {
    QLabel* player;
    QComboBox* roster;    // The local player's choice
    QLabel* roster_name;  // Another player's
    LineupWidget* lineup;
    QLabel* status;
    QPushButton* ready;
    bool is_local = false;
  };

  void Update();
  void UpdateRosterBox(const Side& side);
  void SendRoster(int side);

  NetPlay::QuickMatch m_match;
  std::vector<MSBRoster::Roster> m_rosters;

  MatchSettingsWidget* m_settings;
  std::array<Side, NetPlay::QuickMatch::NUM_SIDES> m_sides;
};
