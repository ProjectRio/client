// Copyright 2021 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <QWidget>

#include <array>

#include "Common/HttpRequest.h"
#include "Core/Core.h"
#include "Core/LocalPlayers.h"

class GameListModel;
class QCheckBox;
class QComboBox;
class QHBoxLayout;
class QGridLayout;
class QGroupBox;
class QLabel;
class QPushButton;
class QListWidget;
class QTextEdit;
class QuickMatchWidget;
class QTimer;

class LocalPlayersWidget final : public QWidget
{
  Q_OBJECT
public:
  explicit LocalPlayersWidget(const GameListModel& game_list_model, QWidget* parent);

  // Reads the saved rosters again and sets up the next game with them if Quick Match is on
  void UpdateQuickMatch();

signals:
  // A Quick Match lineup was saved to its roster's file
  void RosterSaved();
  void QuickMatchShown();

private:
  void SetPlayers();
  void CreateLayout();
  void OnAddPlayers();
  void OnRemovePlayers();
  void SavePlayers();
  void UpdatePlayers();

  void SetPortInfo();
  void PopulateTagsetCombobox();
  void SetTagSet();
  void OnRioGamesChanged();
  // Game modes need an original copy of the game
  void CheckGameModesAreAllowed();

  bool IsValidUser(LocalPlayers::LocalPlayers::Player player);

  void ConnectWidgets();
  void ValidateAndApplyFastReset();
  void ApplyQuickMatch();
  void OnQuickMatchToggled(bool enabled);
  void OnEmulationStateChanged(Core::State state);
  void LoadLocalGameOptions();
  void SaveLocalGameOptions();

  QGroupBox* m_player_box;
  QGroupBox* m_game_mode_box;
  QGroupBox* m_options_box;
  QGroupBox* m_fast_reset_box;
  QGridLayout* m_player_layout;
  QListWidget* m_player_list;

  QComboBox* m_player_list_0;
  QComboBox* m_player_list_1;
  QComboBox* m_player_list_2;
  QComboBox* m_player_list_3;
  QComboBox* m_player_list_4;
  std::array<QComboBox*, 5> m_port_array;

  const GameListModel& m_game_list_model;
  QTimer* m_rio_games_timer;

  QComboBox* m_local_tagset;
  QLabel* m_game_mode_warning;
  QTextEdit* m_game_mode_description;
  Common::HttpRequest m_http{std::chrono::minutes{3}};

  QPushButton* m_add_button;
  QPushButton* m_remove_button;
  std::array<QHBoxLayout*, 4> m_player_groups;

  QCheckBox* m_fast_reset_checkbox;
  QLabel* m_fast_reset_status;

  QGroupBox* m_quick_match_box;
  QCheckBox* m_quick_match_checkbox;
  QuickMatchWidget* m_quick_match;
  QLabel* m_quick_match_status;

  QCheckBox* m_night_stadium;
  QCheckBox* m_disable_replays;

  std::vector<LocalPlayers::LocalPlayers::Player> m_local_players; // vector of player objects
  std::map<std::string, std::string> m_player_map; // maps player key to username
  std::map<std::string, int> m_player_index_map; // maps player key to vector index
};
