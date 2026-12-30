// Copyright 2017 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <QDialog>

class QDialogButtonBox;
class GameListModel;
class LocalPlayersWidget;

class LocalPlayersWindow final : public QDialog
{
  Q_OBJECT
public:
  explicit LocalPlayersWindow(const GameListModel& game_list_model, QWidget* parent);

  // Call when the saved rosters changed, or when a netplay lobby closed
  void UpdateQuickMatch();

signals:
  // A Quick Match lineup was saved to its roster's file
  void RosterSaved();

protected:
  void showEvent(QShowEvent* event) override;

private:
  void CreateMainLayout();
  void ConnectWidgets();
  // Makes room for the whole window's contents, as far as the screen allows
  void GrowToFit();

  QDialogButtonBox* m_button_box;
  LocalPlayersWidget* m_player_list;
};
