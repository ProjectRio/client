// Copyright 2017 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/LocalPlayersWindow.h"

#include <algorithm>

#include <QDialogButtonBox>
#include <QLayout>
#include <QScreen>
#include <QVBoxLayout>

#include "DolphinQt/QtUtils/WrapInScrollArea.h"
#include "DolphinQt/Config/LocalPlayersWidget.h"

LocalPlayersWindow::LocalPlayersWindow(const GameListModel& game_list_model, QWidget* parent)
    : QDialog(parent)
{
  setWindowTitle(tr("Rio Config"));
  setWindowFlags(windowFlags() & ~Qt::WindowContextHelpButtonHint);

  m_player_list = new LocalPlayersWidget(game_list_model, this);

  CreateMainLayout();
  ConnectWidgets();
}

void LocalPlayersWindow::UpdateQuickMatch()
{
  m_player_list->UpdateQuickMatch();
}

void LocalPlayersWindow::GrowToFit()
{
  if (isMaximized())
    return;

  // The contents are in a scroll area, which doesn't ask for more room itself
  QWidget* contents = m_player_list->parentWidget();
  const QSize frame = frameGeometry().size() - size();
  const QSize screen_size = screen()->availableSize() - frame;
  QLayout* layout = contents->layout();
  layout->activate();
  QSize needed = layout->totalMinimumSize().expandedTo(size());
  // Wrapped text can need more height than the minimum
  if (layout->hasHeightForWidth())
    needed.setHeight(std::max(needed.height(), layout->totalHeightForWidth(needed.width())));
  // The scroll area's frame
  needed += QSize(4, 4);
  resize(needed.boundedTo(screen_size));

  // Growing down and to the right can push it off the screen
  const QRect available = screen()->availableGeometry();
  QRect window = frameGeometry();
  window.moveRight(std::min(window.right(), available.right()));
  window.moveBottom(std::min(window.bottom(), available.bottom()));
  move(window.topLeft());
}

void LocalPlayersWindow::showEvent(QShowEvent* event)
{
  // Roster files can be added by hand
  UpdateQuickMatch();
  QDialog::showEvent(event);
}

void LocalPlayersWindow::CreateMainLayout()
{
  auto* layout = new QVBoxLayout();
  m_button_box = new QDialogButtonBox(QDialogButtonBox::Close);

  layout->addWidget(m_player_list);
  layout->addStretch();
  layout->addWidget(m_button_box);

  WrapInScrollArea(this, layout);
  setMinimumSize(900, 450);
}

void LocalPlayersWindow::ConnectWidgets()
{
  connect(m_button_box, &QDialogButtonBox::rejected, this, &QDialog::reject);
  connect(m_player_list, &LocalPlayersWidget::RosterSaved, this, &LocalPlayersWindow::RosterSaved);
  // Queued, so the layout knows about the new widgets by then
  connect(m_player_list, &LocalPlayersWidget::QuickMatchShown, this,
          &LocalPlayersWindow::GrowToFit, Qt::QueuedConnection);
}
