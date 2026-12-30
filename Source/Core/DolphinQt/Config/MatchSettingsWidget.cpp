// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/MatchSettingsWidget.h"

#include <QCheckBox>
#include <QComboBox>
#include <QFormLayout>
#include <QSignalBlocker>

namespace
{
// The players box's data: 2-4 is player 2's controller
constexpr int AGAINST_CPU = 0;
constexpr int CPU_VS_CPU = 1;
}  // namespace

MatchSettingsWidget::MatchSettingsWidget(bool choose_players, QWidget* parent) : QWidget(parent)
{
  auto* layout = new QFormLayout(this);
  layout->setContentsMargins(0, 0, 0, 0);

  if (choose_players)
  {
    m_players = new QComboBox;
    m_players->addItem(tr("Player 1 vs. CPU"), AGAINST_CPU);
    m_players->addItem(tr("CPU vs. CPU"), CPU_VS_CPU);
    for (int port = 2; port <= 4; port++)
      m_players->addItem(tr("Player 1 vs. Controller %1").arg(port), port);
    layout->addRow(tr("Players:"), m_players);
    connect(m_players, &QComboBox::activated, this, [this] {
      UpdateCPULevels();
      emit Changed();
    });

    for (size_t i = 0; i < m_cpu_levels.size(); i++)
    {
      auto* level = new QComboBox;
      // The game's values, from its easiest level to its hardest
      level->addItem(tr("Weak"), 3);
      level->addItem(tr("Normal"), 2);
      level->addItem(tr("Strong"), 1);
      level->addItem(tr("Special"), 0);
      level->setCurrentIndex(1);
      layout->addRow(i == 0 ? tr("Player 1 CPU level:") : tr("Player 2 CPU level:"), level);
      connect(level, &QComboBox::activated, this, &MatchSettingsWidget::Changed);
      m_cpu_levels[i] = level;
    }
    UpdateCPULevels();
  }

  m_home = new QComboBox;
  m_home->addItems({tr("Player 2"), tr("Player 1")});
  // A long player name shouldn't stretch the window
  m_home->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
  m_home->setMinimumContentsLength(12);

  // The order of MSBNewMatch::Settings::stadium
  m_stadium = new QComboBox;
  m_stadium->addItems({tr("Mario Stadium"), tr("Peach's Garden"), tr("Wario's Palace"),
                       tr("Yoshi's Park"), tr("DK's Jungle"), tr("Bowser's Castle")});

  m_innings = new QComboBox;
  for (const int innings : {1, 3, 5, 7, 9})
    m_innings->addItem(QString::number(innings), innings);

  m_star_skills = new QCheckBox(tr("Star skills"));
  m_mercy = new QCheckBox(tr("Mercy"));

  layout->addRow(tr("Home team:"), m_home);
  layout->addRow(tr("Stadium:"), m_stadium);
  layout->addRow(tr("Innings:"), m_innings);
  layout->addRow(m_star_skills);
  layout->addRow(m_mercy);

  SetSettings({});

  for (QComboBox* box : {m_home, m_stadium, m_innings})
    connect(box, &QComboBox::activated, this, &MatchSettingsWidget::Changed);
  for (QCheckBox* box : {m_star_skills, m_mercy})
    connect(box, &QCheckBox::toggled, this, &MatchSettingsWidget::Changed);
}

MSBNewMatch::Settings MatchSettingsWidget::GetSettings() const
{
  MSBNewMatch::Settings settings;
  settings.stadium = static_cast<u8>(m_stadium->currentIndex());
  settings.innings = static_cast<u8>(m_innings->currentData().toUInt());
  settings.star_skills = m_star_skills->isChecked();
  settings.mercy = m_mercy->isChecked();
  settings.player1_is_home = m_home->currentIndex() == 1;
  if (m_players)
  {
    const int players = m_players->currentData().toInt();
    if (players == CPU_VS_CPU)
      settings.player1_cpu_level = static_cast<u8>(m_cpu_levels[0]->currentData().toUInt());
    if (players == CPU_VS_CPU || players == AGAINST_CPU)
      settings.player2_cpu_level = static_cast<u8>(m_cpu_levels[1]->currentData().toUInt());
    else
      settings.player2_port = static_cast<u8>(players);
  }
  return settings;
}

void MatchSettingsWidget::UpdateCPULevels()
{
  const int players = m_players->currentData().toInt();
  m_cpu_levels[0]->setEnabled(players == CPU_VS_CPU);
  m_cpu_levels[1]->setEnabled(players == CPU_VS_CPU || players == AGAINST_CPU);
}

void MatchSettingsWidget::SetSettings(const MSBNewMatch::Settings& settings)
{
  const QSignalBlocker blocker(this);
  m_stadium->setCurrentIndex(settings.stadium);
  m_innings->setCurrentIndex(m_innings->findData(static_cast<int>(settings.innings)));
  m_star_skills->setChecked(settings.star_skills);
  m_mercy->setChecked(settings.mercy);
  m_home->setCurrentIndex(settings.player1_is_home ? 1 : 0);
}

void MatchSettingsWidget::SetPlayerNames(const QString& player1, const QString& player2)
{
  m_home->setItemText(0, player2);
  m_home->setItemText(1, player1);
}
