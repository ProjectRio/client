// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/NetPlay/NetPlayQuickMatchWidget.h"

#include <algorithm>

#include <QComboBox>
#include <QHBoxLayout>
#include <QLabel>
#include <QPushButton>
#include <QVBoxLayout>

#include "DolphinQt/Config/LineupWidget.h"
#include "DolphinQt/Config/MatchSettingsWidget.h"

NetPlayQuickMatchWidget::NetPlayQuickMatchWidget(QWidget* parent) : QWidget(parent)
{
  m_settings = new MatchSettingsWidget(false);
  connect(m_settings, &MatchSettingsWidget::Changed, this,
          [this] { emit SettingsChanged(m_settings->GetSettings()); });

  auto* rules = new QLabel(tr("Game Mode rules for rosters and settings aren't checked here."));
  rules->setWordWrap(true);

  auto* settings = new QVBoxLayout;
  settings->addWidget(m_settings);
  settings->addWidget(rules);
  settings->addStretch();

  auto* layout = new QHBoxLayout(this);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addLayout(settings);

  for (int i = 0; i < static_cast<int>(m_sides.size()); i++)
  {
    Side& side = m_sides[i];
    side.player = new QLabel;
    side.player->setTextFormat(Qt::PlainText);
    side.roster = new QComboBox;
    side.roster->setAccessibleName(tr("Your roster"));
    // A long team name shouldn't stretch the window
    side.roster->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    side.roster->setMinimumContentsLength(16);
    side.roster_name = new QLabel;
    side.roster_name->setTextFormat(Qt::PlainText);
    side.roster_name->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
    side.lineup = new LineupWidget;
    side.status = new QLabel;
    side.ready = new QPushButton;
    side.ready->setAutoDefault(false);

    auto* top = new QHBoxLayout;
    top->addWidget(side.player);
    top->addWidget(side.roster, 1);
    top->addWidget(side.roster_name, 1);
    auto* bottom = new QHBoxLayout;
    bottom->addWidget(side.status, 1);
    bottom->addWidget(side.ready);

    auto* column = new QVBoxLayout;
    column->addLayout(top);
    column->addWidget(side.lineup);
    column->addLayout(bottom);
    column->addStretch();
    layout->addSpacing(12);
    layout->addLayout(column, 1);

    connect(side.roster, &QComboBox::activated, this, [this, i, &side](int index) {
      // Choosing the same roster again shouldn't lose the changes to it
      if (m_rosters[index].path == side.lineup->GetSavedRoster().path)
        return;
      side.lineup->SetSavedRoster(m_rosters[index]);
      SendRoster(i);
    });
    connect(side.lineup, &LineupWidget::Changed, this, [this, i] { SendRoster(i); });
    connect(side.lineup, &LineupWidget::RosterSaved, this, [this] {
      ReloadRosters();
      emit RosterSaved();
    });
    connect(side.ready, &QPushButton::clicked, this, [this, i] {
      emit ReadyChanged(i, m_match.GetRevision(), !m_match.GetSide(i).ready);
    });
  }

  Reset();
}

void NetPlayQuickMatchWidget::Reset()
{
  m_match = {};
  for (Side& side : m_sides)
  {
    side.is_local = false;
    side.lineup->SetSavedRoster({});
  }
  m_settings->SetSettings({});
  ReloadRosters();
}

void NetPlayQuickMatchWidget::SetMatch(const NetPlay::QuickMatch& match,
                                       NetPlay::PlayerId local_pid, bool is_host)
{
  const bool can_change = match.IsEnabled() && !match.IsLocked();
  const bool could_change = m_match.IsEnabled() && !m_match.IsLocked();
  m_match = match;

  m_settings->setEnabled(is_host && !match.IsLocked());
  // The host's own choices are newer than what the server sends back
  if (!is_host)
    m_settings->SetSettings(match.GetSettings());

  std::array<bool, 2> was_local;
  for (size_t i = 0; i < m_sides.size(); i++)
  {
    was_local[i] = m_sides[i].is_local;
    m_sides[i].is_local = local_pid != 0 && match.GetSide(i).pid == local_pid;
  }

  // Someone whose port changed keeps their lineup. This has to happen before the other side's
  // roster replaces it.
  for (size_t i = 0; i < m_sides.size(); i++)
  {
    const size_t other = 1 - i;
    if (!m_sides[i].is_local || was_local[i])
      continue;
    if (was_local[other] && !m_sides[other].is_local)
      m_sides[i].lineup->CopyFrom(*m_sides[other].lineup);
    else
      m_sides[i].lineup->SetSavedRoster({});
  }

  for (size_t i = 0; i < m_sides.size(); i++)
  {
    if (!m_sides[i].is_local)
      m_sides[i].lineup->SetSavedRoster(match.GetSide(i).roster.value_or(MSBRoster::Roster{}));
  }

  Update();

  // Anything changed while the server wasn't accepting changes hasn't reached it
  for (size_t i = 0; i < m_sides.size(); i++)
  {
    if (can_change && m_sides[i].is_local && (!could_change || !was_local[i]))
      SendRoster(static_cast<int>(i));
  }
}

void NetPlayQuickMatchWidget::ReloadRosters()
{
  m_rosters = MSBRoster::LoadAll().rosters;
  std::erase_if(m_rosters, [](const MSBRoster::Roster& roster) {
    return roster.IsReadOnly() || !MSBRoster::GetProblems(roster).empty();
  });

  for (size_t i = 0; i < m_sides.size(); i++)
  {
    const Side& side = m_sides[i];
    const MSBRoster::Roster& old = side.lineup->GetSavedRoster();
    if (!side.is_local || old.path.empty())
      continue;

    // A copied file has the same ID, and a renamed roster has a new path
    auto it = std::ranges::find(m_rosters, old.path, &MSBRoster::Roster::path);
    if (it == m_rosters.end())
      it = std::ranges::find(m_rosters, old.id, &MSBRoster::Roster::id);
    // The match that's starting or running keeps its lineup, even if the file is gone
    if (it != m_rosters.end())
      side.lineup->UpdateSavedRoster(*it);
    else if (!m_match.IsLocked())
      side.lineup->SetSavedRoster({});
    SendRoster(static_cast<int>(i));
  }
  Update();
}

void NetPlayQuickMatchWidget::UpdateRosterBox(const Side& side)
{
  side.roster->clear();
  for (const MSBRoster::Roster& roster : m_rosters)
    side.roster->addItem(QString::fromStdString(roster.name));
  side.roster->setPlaceholderText(m_rosters.empty() ? tr("No complete rosters") :
                                                      tr("Choose a roster"));

  const auto it = std::ranges::find(m_rosters, side.lineup->GetSavedRoster().path,
                                    &MSBRoster::Roster::path);
  side.roster->setCurrentIndex(it == m_rosters.end() ? -1 :
                                                       static_cast<int>(it - m_rosters.begin()));
  side.roster->setEnabled(!m_rosters.empty() && !m_match.IsLocked());
}

void NetPlayQuickMatchWidget::Update()
{
  std::array<QString, 2> names;
  for (size_t i = 0; i < m_sides.size(); i++)
  {
    const Side& side = m_sides[i];
    const NetPlay::QuickMatch::Side& state = m_match.GetSide(i);

    names[i] = state.pid != 0 ? QString::fromStdString(state.player_name) :
                                tr("Player %1").arg(static_cast<int>(i) + 1);
    side.player->setText(tr("%1:").arg(names[i]));

    side.roster->setVisible(side.is_local);
    side.roster_name->setVisible(!side.is_local);
    if (side.is_local)
      UpdateRosterBox(side);
    side.roster_name->setText(state.roster ? QString::fromStdString(state.roster->name) :
                              state.pid != 0 ? tr("No roster chosen yet") :
                                               tr("Nobody has this port"));
    // Tooltips have no plain text setting, and this name can come from another player
    side.roster_name->setToolTip(
        QStringLiteral("<span>%1</span>").arg(side.roster_name->text().toHtmlEscaped()));

    side.lineup->SetEditable(side.is_local && !m_match.IsLocked());

    const bool needs_captain = m_match.NeedsCaptain(i);
    side.status->setText(needs_captain ? tr("This Game Mode needs a captain") :
                         state.ready   ? tr("Ready") :
                                         tr("Not ready"));
    side.ready->setVisible(side.is_local);
    side.ready->setText(state.ready ? tr("Cancel Ready") : tr("Ready"));
    // Not until the server has the lineup that's on screen
    side.ready->setEnabled(!m_match.IsLocked() && state.roster && !needs_captain &&
                           NetPlay::GetQuickMatchRosterJson(side.lineup->GetRoster()) ==
                               NetPlay::GetQuickMatchRosterJson(*state.roster));
  }
  m_settings->SetPlayerNames(names[0], names[1]);

  m_sides[0].lineup->SetOpponent(m_sides[1].lineup->GetRoster());
  m_sides[1].lineup->SetOpponent(m_sides[0].lineup->GetRoster());
}

void NetPlayQuickMatchWidget::SendRoster(int side)
{
  Update();
  emit RosterChanged(side,
                     NetPlay::GetQuickMatchRosterJson(m_sides[side].lineup->GetRoster()));
}
