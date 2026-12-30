// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/QuickMatchWidget.h"

#include <algorithm>
#include <string>

#include <QComboBox>
#include <QHBoxLayout>
#include <QLabel>
#include <QVBoxLayout>

#include "Core/MSB_NewMatch.h"
#include "DolphinQt/Config/LineupWidget.h"
#include "DolphinQt/Config/MatchSettingsWidget.h"

QuickMatchWidget::QuickMatchWidget(QWidget* parent) : QWidget(parent)
{
  m_settings = new MatchSettingsWidget(true);
  connect(m_settings, &MatchSettingsWidget::Changed, this, &QuickMatchWidget::Changed);

  auto* layout = new QHBoxLayout(this);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(m_settings);

  for (size_t i = 0; i < m_teams.size(); i++)
  {
    Team& team = m_teams[i];
    team.roster = new QComboBox;
    // A long team name shouldn't stretch the window
    team.roster->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    team.roster->setMinimumContentsLength(16);
    team.lineup = new LineupWidget;

    auto* label = new QLabel(i == 0 ? tr("Player 1:") : tr("Player 2:"));
    label->setBuddy(team.roster);
    auto* top = new QHBoxLayout;
    top->addWidget(label);
    top->addWidget(team.roster, 1);

    auto* column = new QVBoxLayout;
    column->addLayout(top);
    column->addWidget(team.lineup);
    column->addStretch();
    layout->addSpacing(12);
    layout->addLayout(column, 1);

    connect(team.roster, &QComboBox::activated, this, [this, &team](int index) {
      // Choosing the same roster again shouldn't lose the changes to it
      if (m_rosters[index].path == team.lineup->GetSavedRoster().path)
        return;
      team.lineup->SetSavedRoster(m_rosters[index]);
      UpdateOpponents();
      emit Changed();
    });
    connect(team.lineup, &LineupWidget::Changed, this, [this] {
      UpdateOpponents();
      emit Changed();
    });
    connect(team.lineup, &LineupWidget::RosterSaved, this, [this] {
      ReloadRosters();
      emit Changed();
      emit RosterSaved();
    });
  }

  ReloadRosters();
}

void QuickMatchWidget::ReloadRosters()
{
  m_rosters = MSBRoster::LoadAll().rosters;
  std::erase_if(m_rosters, [](const MSBRoster::Roster& roster) {
    return roster.IsReadOnly() || !MSBRoster::GetProblems(roster).empty();
  });

  for (size_t i = 0; i < m_teams.size(); i++)
  {
    const auto [box, lineup] = m_teams[i];
    box->clear();
    for (const MSBRoster::Roster& roster : m_rosters)
      box->addItem(QString::fromStdString(roster.name));
    box->setEnabled(!m_rosters.empty());
    if (m_rosters.empty())
    {
      lineup->SetSavedRoster({});
      continue;
    }

    // A copied file has the same ID, and a renamed roster has a new path
    const MSBRoster::Roster& old = lineup->GetSavedRoster();
    auto it = std::ranges::find(m_rosters, old.path, &MSBRoster::Roster::path);
    if (it == m_rosters.end())
      it = std::ranges::find(m_rosters, old.id, &MSBRoster::Roster::id);
    if (it != m_rosters.end())
    {
      lineup->UpdateSavedRoster(*it);
    }
    else
    {
      it = m_rosters.begin() + std::min(i, m_rosters.size() - 1);
      lineup->SetSavedRoster(*it);
    }
    box->setCurrentIndex(static_cast<int>(it - m_rosters.begin()));
  }
  UpdateOpponents();
}

void QuickMatchWidget::UpdateOpponents()
{
  m_teams[0].lineup->SetOpponent(m_teams[1].lineup->GetRoster());
  m_teams[1].lineup->SetOpponent(m_teams[0].lineup->GetRoster());
}

bool QuickMatchWidget::NeedsCaptain() const
{
  return !m_no_captain_allowed && std::ranges::any_of(m_teams, [](const Team& team) {
    return team.lineup->GetRoster().no_captain;
  });
}

std::optional<MSBQuickMatchGameState> QuickMatchWidget::CreateMatch() const
{
  if (m_rosters.empty() || NeedsCaptain())
    return std::nullopt;

  return MSBNewMatch::Create(m_teams[0].lineup->GetRoster(), m_teams[1].lineup->GetRoster(),
                             m_settings->GetSettings());
}
