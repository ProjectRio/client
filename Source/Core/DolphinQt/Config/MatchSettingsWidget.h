// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>

#include <QWidget>

#include "Core/MSB_NewMatch.h"

class QCheckBox;
class QComboBox;

// The settings of a match from two saved rosters
class MatchSettingsWidget final : public QWidget
{
  Q_OBJECT
public:
  // In netplay, the ports in the lobby decide who plays.
  explicit MatchSettingsWidget(bool choose_players, QWidget* parent = nullptr);

  MSBNewMatch::Settings GetSettings() const;
  // Doesn't change who plays
  void SetSettings(const MSBNewMatch::Settings& settings);
  void SetPlayerNames(const QString& player1, const QString& player2);

signals:
  // The user changed a setting
  void Changed();

private:
  void UpdateCPULevels();

  QComboBox* m_players = nullptr;
  std::array<QComboBox*, 2> m_cpu_levels{};
  QComboBox* m_home;
  QComboBox* m_stadium;
  QComboBox* m_innings;
  QCheckBox* m_star_skills;
  QCheckBox* m_mercy;
};
