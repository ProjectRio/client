// Copyright 2021 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <iosfwd>
#include "DolphinQt/Config/LocalPlayersWidget.h"

#include <QCheckBox>
#include <QComboBox>
#include <QGridLayout>
#include <QGroupBox>
#include <QLabel>
#include <QPushButton>
#include <QVBoxLayout>
#include <QListWidget>
#include <QTextEdit>
#include <QScrollBar>
#include <QTimer>

#include <utility>
#include <vector>

#include "Common/CommonPaths.h"

#include "Common/FileSearch.h"
#include "Common/FileUtil.h"
#include "Common/IniFile.h"

#include "Core/LocalPlayersConfig.h"
#include "DiscIO/RioGameHash.h"

#include "DolphinQt/Config/AddLocalPlayers.h"
#include "DolphinQt/Config/QuickMatchWidget.h"

#include "Core/ConfigManager.h"
#include "Core/Core.h"
#include "Core/HW/SI/SI.h"
#include "Core/HW/SI/SI_Device.h"

#include "Common/TagSet.h"

#include "Core/GeckoCodeConfig.h"
#include "Core/MSB_HUDStateLoader.h"
#include "Core/NetPlayProto.h"
#include "Core/RioFunctions.h"
#include "Core/System.h"

#include "DolphinQt/GameList/GameListModel.h"
#include "DolphinQt/Settings.h"
#include "DolphinQt/QtUtils/ModalMessageBox.h"

std::map<int, std::optional<Tag::TagSet>> m_tagset_combobox_map;  // maps combobox index to tagset

LocalPlayersWidget::LocalPlayersWidget(const GameListModel& game_list_model, QWidget* parent)
    : QWidget(parent), m_game_list_model(game_list_model)
{
  LocalPlayers::LoadLocalPorts();
  CreateLayout();
  UpdatePlayers();
  PopulateTagsetCombobox();
  ConnectWidgets();
  SetTagSet();
  CheckGameModesAreAllowed();
  LoadLocalGameOptions();
}

// create the basic UI elements for the local players widget
void LocalPlayersWidget::CreateLayout()
{
  m_player_box = new QGroupBox(tr("Rio Accounts"));
  m_game_mode_box = new QGroupBox(tr("Game Mode"));
  m_options_box = new QGroupBox(tr("Options"));
  m_player_layout = new QGridLayout();
  m_player_list = new QListWidget;
  // Scrolls past this many accounts
  constexpr int VISIBLE_ACCOUNTS = 4;
  constexpr int ROW_PADDING = 4;
  m_player_list->setFixedHeight(VISIBLE_ACCOUNTS * (m_player_list->fontMetrics().lineSpacing() +
                                                    ROW_PADDING) +
                                2 * m_player_list->frameWidth());
  m_local_tagset = new QComboBox();
  m_game_mode_warning = new QLabel;
  m_game_mode_warning->setWordWrap(true);
  m_game_mode_warning->hide();

  const auto line_height = QFontMetrics(font()).lineSpacing();
  m_game_mode_description = new QTextEdit;
  m_game_mode_description->setReadOnly(true);
  m_game_mode_description->setFixedHeight(line_height * 10);
  m_game_mode_description->setVerticalScrollBarPolicy(
      Qt::ScrollBarAlwaysOn);

  auto* tagset_description = new QLabel;
  tagset_description->setText(
      tr("Game Modes are pre-made ways to play the game. Any necessary mods and/or game changes "
         "are automatically applied when selecting a Game Mode."));
  tagset_description->setWordWrap(true);

  auto* gc_label0 = new QLabel(tr("Online Account:"));
  auto* gc_box0 = m_player_list_0 = new QComboBox();

  auto* gc_label1 = new QLabel(tr("Player 1:"));
  auto* gc_box1 = m_player_list_1 = new QComboBox();

  auto* gc_label2 = new QLabel(tr("Player 2:"));
  auto gc_box2 = m_player_list_2 = new QComboBox();

  auto* gc_label3 = new QLabel(tr("Player 3:"));
  auto gc_box3 = m_player_list_3 = new QComboBox();
  
  auto* gc_label4 = new QLabel(tr("Player 4:"));
  auto gc_box4 = m_player_list_4 = new QComboBox();

  m_port_array = {m_player_list_0, m_player_list_1, m_player_list_2, m_player_list_3,
                  m_player_list_4};

  m_add_button = new QPushButton(tr("Add Player"));
  m_add_button->setToolTip(
      (tr("Local Players System:\n\nAdd players using the \"Add Player\" button.\n"
          "The Local Players are used for recording stats locally.\nThese players are not used "
          "for online games.\n"
          "It is only used for keeping track of stats for offline games.\n\n"
          "Make sure to obtain the EXACT Username and Key of the player you wish to add.\n"
          "The Local Players can be changed while a game session is running.")));

  m_remove_button = new QPushButton(tr("Remove Player"));

  m_player_layout->addWidget(gc_label0, 0, 0);
  m_player_layout->addWidget(gc_box0, 0, 1, Qt::AlignLeft);
  m_player_layout->addWidget(new QLabel(tr(" ")), 1, 0);
  m_player_layout->addWidget(gc_label1, 2, 0);
  m_player_layout->addWidget(gc_box1, 2, 1, Qt::AlignLeft);
  m_player_layout->addWidget(gc_label2, 3, 0);
  m_player_layout->addWidget(gc_box2, 3, 1, Qt::AlignLeft);
  m_player_layout->addWidget(gc_label3, 4, 0);
  m_player_layout->addWidget(gc_box3, 4, 1, Qt::AlignLeft);
  m_player_layout->addWidget(gc_label4, 5, 0);
  m_player_layout->addWidget(gc_box4, 5, 1, Qt::AlignLeft);

  auto* player_layout = new QVBoxLayout;
  player_layout->addLayout(m_player_layout);
  player_layout->addWidget(m_add_button);
  player_layout->addWidget(m_player_list);
  player_layout->addWidget(m_remove_button);
  player_layout->addStretch();
  m_player_box->setLayout(player_layout);

  m_night_stadium = new QCheckBox(tr("Night Mario Stadium"));
  m_disable_replays = new QCheckBox(tr("Disable Replays"));

  auto* game_mode_layout = new QVBoxLayout;
  game_mode_layout->addWidget(m_local_tagset);
  game_mode_layout->addWidget(m_game_mode_warning);
  game_mode_layout->addWidget(tagset_description);
  game_mode_layout->addWidget(m_game_mode_description);
  game_mode_layout->addStretch();
  m_game_mode_box->setLayout(game_mode_layout);

  auto* options_layout = new QVBoxLayout;
  options_layout->addWidget(m_night_stadium);
  options_layout->addWidget(m_disable_replays);
  m_options_box->setLayout(options_layout);

  m_fast_reset_box = new QGroupBox(tr("Local Fast Reset"));
  m_fast_reset_checkbox = new QCheckBox(tr("Enable Fast Reset from HUD"));
  m_fast_reset_status = new QLabel(tr("Fast Reset is disabled."));
  m_fast_reset_status->setWordWrap(true);
  m_fast_reset_status->setAlignment(Qt::AlignTop | Qt::AlignLeft);

  auto* fast_reset_layout = new QVBoxLayout;
  fast_reset_layout->setAlignment(Qt::AlignTop);
  fast_reset_layout->addWidget(m_fast_reset_checkbox);
  fast_reset_layout->addWidget(m_fast_reset_status);
  m_fast_reset_box->setLayout(fast_reset_layout);

  m_quick_match_box = new QGroupBox(tr("Local Quick Match"));
  m_quick_match_checkbox = new QCheckBox(tr("Quick Match Set-up"));
  m_quick_match = new QuickMatchWidget;
  m_quick_match->hide();
  m_quick_match_status = new QLabel;
  m_quick_match_status->setWordWrap(true);
  m_quick_match_status->hide();

  auto* quick_match_layout = new QVBoxLayout;
  quick_match_layout->setAlignment(Qt::AlignTop);
  quick_match_layout->addWidget(m_quick_match_checkbox);
  quick_match_layout->addWidget(m_quick_match);
  quick_match_layout->addWidget(m_quick_match_status);
  m_quick_match_box->setLayout(quick_match_layout);

  auto* top_layout = new QHBoxLayout;
  top_layout->addWidget(m_player_box, 1);
  top_layout->addWidget(m_game_mode_box, 1);

  auto* side_layout = new QVBoxLayout;
  side_layout->addWidget(m_options_box);
  side_layout->addWidget(m_fast_reset_box);
  side_layout->addStretch();
  top_layout->addLayout(side_layout);

  auto* layout = new QVBoxLayout;
  layout->addLayout(top_layout);
  layout->addWidget(m_quick_match_box);

  setLayout(layout);
}

// add each player avaliable in the ini file into the list widget and port combo boxes
void LocalPlayersWidget::UpdatePlayers()
{
  m_player_list->clear();
  for (auto& port : m_port_array)
  {
    port->clear();
  }

  LocalPlayers::LocalPlayers localplayers;
  m_local_players = localplayers.GetPlayers();
  m_player_map = localplayers.GetPlayerMap();
  m_player_index_map = localplayers.GetPlayerIndexMap();

  // List avalable players in LocalPlayers.ini
  for (size_t i = 0; i < m_local_players.size(); i++)
  {
    const auto& player = m_local_players[i];

    auto username = QString::fromStdString(player.username);

    // In the future, i should add in a feature that if a player is selected on another port, they
    // won't appear on the dropdown some conditional that checks the other ports before adding the
    // item
    for (auto& port : m_port_array)
    {
      port->addItem(username);
    }
    if (i > 0)
      m_player_list->addItem(username);
  }

  SetPlayers();
}

// take the player that is set to the player vars and save it to the ini file
// then make sure the combo box is set to the correct position
void LocalPlayersWidget::SetPlayers()
{
  LocalPlayers::SaveLocalPorts();

  m_player_list_0->setCurrentIndex(m_player_index_map[LocalPlayers::m_online_player.userid]);
  m_player_list_1->setCurrentIndex(m_player_index_map[LocalPlayers::m_local_player_1.userid]);
  m_player_list_2->setCurrentIndex(m_player_index_map[LocalPlayers::m_local_player_2.userid]); 
  m_player_list_3->setCurrentIndex(m_player_index_map[LocalPlayers::m_local_player_3.userid]);
  m_player_list_4->setCurrentIndex(m_player_index_map[LocalPlayers::m_local_player_4.userid]);
}

void LocalPlayersWidget::OnRemovePlayers()
{
  if (m_player_list->currentItem() == nullptr)
    return;

  const int index = m_player_list->currentRow() + 1;

  m_local_players.erase(m_local_players.begin() + index);

  for (auto& port : m_port_array)
  {
    if (port->currentIndex() == index)
    {
      port->setCurrentIndex(0);
    }
  }

  SetPortInfo();
  UpdatePlayers();
}

void LocalPlayersWidget::OnAddPlayers()
{
  LocalPlayers::LocalPlayers::Player name;

  AddLocalPlayersEditor ed(this);
  ed.SetPlayer(&name);
  if (ed.exec() == QDialog::Rejected)
    return;

  m_local_players.push_back(std::move(name));
  SavePlayers();
  UpdatePlayers();
}

// take player vector and save it to the ini file
void LocalPlayersWidget::SavePlayers()
{
  const auto ini_path = std::string(File::GetUserPath(F_LOCALPLAYERSCONFIG_IDX));

  Common::IniFile local_players_path;
  local_players_path.Load(ini_path);
  LocalPlayers::SavePlayers(local_players_path, m_local_players);
  local_players_path.Save(ini_path);
}

void LocalPlayersWidget::SetPortInfo()
{
  LocalPlayers::m_online_player.SetUserInfo(m_local_players[m_player_list_0->currentIndex()]);
  LocalPlayers::m_local_player_1.SetUserInfo(m_local_players[m_player_list_1->currentIndex()]);
  LocalPlayers::m_local_player_2.SetUserInfo(m_local_players[m_player_list_2->currentIndex()]);
  LocalPlayers::m_local_player_3.SetUserInfo(m_local_players[m_player_list_3->currentIndex()]);
  LocalPlayers::m_local_player_4.SetUserInfo(m_local_players[m_player_list_4->currentIndex()]);

  LocalPlayers::SaveLocalPorts();
  SavePlayers();
  PopulateTagsetCombobox();
  SetTagSet();  // syncs Core tagset to current combobox state before validation
}

void LocalPlayersWidget::PopulateTagsetCombobox()
{
  m_local_tagset->clear();
  m_tagset_combobox_map.clear();

  int combobox_index = 0;
  m_local_tagset->addItem(QString::fromStdString("No Game Mode Selected"));
  m_tagset_combobox_map.insert(std::pair<int, std::optional<Tag::TagSet>>(combobox_index++, std::nullopt));

  std::vector<std::map<int, Tag::TagSet>> valid_tagsets;

  std::string player1 = LocalPlayers::m_local_player_1.username;
  std::string player2 = LocalPlayers::m_local_player_2.username;
  std::string player3 = LocalPlayers::m_local_player_3.username;
  std::string player4 = LocalPlayers::m_local_player_4.username;

  std::string player1key = LocalPlayers::m_local_player_1.userid;
  std::string player2key = LocalPlayers::m_local_player_2.userid;
  std::string player3key = LocalPlayers::m_local_player_3.userid;
  std::string player4key = LocalPlayers::m_local_player_4.userid;

  // Validate each player
  // Player 1
  if ((player1 != "No Player Selected" || player1key != "0") && (player1 != "" || player1key != ""))
  {
    if (!IsValidUser(LocalPlayers::m_local_player_1))
    {
      return;
    }
    valid_tagsets.push_back(Tag::getAvailableTagSets(m_http, player1key));
  }

  // Player 2
  if ((player2 != "No Player Selected" || player2key != "0") && (player2 != "" || player2key != ""))
  {
    if (!IsValidUser(LocalPlayers::m_local_player_2))
    {
      return;
    }
    valid_tagsets.push_back(Tag::getAvailableTagSets(m_http, player2key));
  }

  // Player 3
  if ((player3 != "No Player Selected" || player3key != "0") && (player3 != "" || player3key != ""))
  {
    if (!IsValidUser(LocalPlayers::m_local_player_3))
    {
      return;
    }
    valid_tagsets.push_back(Tag::getAvailableTagSets(m_http, player3key));
  }

  // Player 4
  if ((player4 != "No Player Selected" || player4key != "0") && (player4 != "" || player4key != ""))
  {
    if (!IsValidUser(LocalPlayers::m_local_player_4))
    {
      return;
    }
    valid_tagsets.push_back(Tag::getAvailableTagSets(m_http, player4key));
  }

  if (valid_tagsets.size() == 0)
    return;

  // find common tagsets between all the players
  for (auto& tagset : valid_tagsets[0])
  {
    bool add_tagset = true;
    for (auto &player_tagsets : valid_tagsets)
    {
      if (player_tagsets.find(tagset.first) == player_tagsets.end())
      {
        add_tagset = false;
      }
    }
    if (add_tagset)
    {
      m_local_tagset->addItem(QString::fromStdString(tagset.second.name));
      m_tagset_combobox_map.insert(std::pair<int, Tag::TagSet>(combobox_index++, tagset.second));
    }
  }

  m_local_tagset->setCurrentIndex(0);  // set it to nothing selected
}

void LocalPlayersWidget::SetTagSet()
{
  std::optional<Tag::TagSet> selected_tagset = m_tagset_combobox_map[m_local_tagset->currentIndex()];
  Core::SetTagSet(selected_tagset, false);

  const bool allows_quick_match = Tag::AllowsQuickMatch(selected_tagset);
  if (!allows_quick_match)
    m_quick_match_checkbox->setChecked(false);
  m_quick_match_checkbox->setEnabled(allows_quick_match);
  m_quick_match->SetNoCaptainAllowed(Tag::AllowsNoCaptain(selected_tagset));
  m_quick_match_checkbox->setToolTip(
      allows_quick_match ?
          tr("Starts the game in a new match between two saved rosters, skipping the menus.") :
          tr("This Game Mode doesn't allow Quick Match"));

  m_game_mode_description->clear();
  if (!selected_tagset.has_value())
  {
    m_game_mode_description->append(tr("No Game Mode Selected."));
    ValidateAndApplyFastReset();
    return;
  }

  std::vector<std::string> tags = selected_tagset.value().rule_names_vector();
  std::string tags_string = "\nRules:\n";
  for (auto& tag : tags)
  {
    if (tag != selected_tagset.value().name)
      tags_string.append("- " + tag + "\n");
  }
  tags_string.pop_back();  // remove final delimiter

  m_game_mode_description->append(QString::fromStdString(selected_tagset.value().description()));
  m_game_mode_description->append(QString::fromStdString(tags_string));

  QScrollBar* scrollBar = m_game_mode_description->verticalScrollBar();
  scrollBar->setValue(scrollBar->minimum());  // set scroll bar to the top

  ValidateAndApplyFastReset();
}

void LocalPlayersWidget::OnRioGamesChanged()
{
  // A file that changes is removed from the games list and added again. Wait for that to settle, so
  // that it doesn't clear the game mode.
  if (m_game_list_model.GetBestRioGameState() == UICommon::RioGameHashCache::State::Original)
    CheckGameModesAreAllowed();
  else
    m_rio_games_timer->start();
}

void LocalPlayersWidget::CheckGameModesAreAllowed()
{
  using State = UICommon::RioGameHashCache::State;

  m_rio_games_timer->stop();

  // Never change the game mode of a game that's running. This is called again when it stops.
  if (Core::GetState(Core::System::GetInstance()) != Core::State::Uninitialized)
  {
    const bool not_uploaded =
        !Settings::Instance().GetNetPlayClient() && m_local_tagset->currentIndex() > 0 &&
        DiscIO::IsMarioSuperstarBaseball(SConfig::GetInstance().GetGameID()) &&
        !Core::IsRunningOriginalGame();
    if (not_uploaded)
    {
      const auto hash = Core::GetRunningGameHash();
      if (!hash)
      {
        m_game_mode_warning->setText(tr("This game wasn't fully checked, so it won't be uploaded. "
                                        "Start an original copy to use this game mode."));
      }
      else if (hash->IsVanilla())
      {
        m_game_mode_warning->setText(tr("This game was started without a game mode, so it won't be "
                                        "uploaded. Start it again to use this game mode."));
      }
      else
      {
        m_game_mode_warning->setText(tr("This copy of the game is modified, so it won't be "
                                        "uploaded. Start an original copy to use this game mode."));
      }
    }
    // Otherwise, keep saying why the menu is off
    m_game_mode_warning->setVisible(not_uploaded || !m_local_tagset->isEnabled());
    return;
  }

  const State state = m_game_list_model.GetBestRioGameState();
  // The check when booting still protects a game mode, so it can stay on while a copy can't be
  // read, and has to be possible to turn off
  m_local_tagset->setEnabled(state == State::Original || state == State::Unreadable);
  m_game_mode_warning->setVisible(state != State::Original);

  if (state == State::Unknown)
  {
    // This keeps the game mode, which the check when booting still protects
    m_game_mode_warning->setText(tr("Checking your copies of Mario Superstar Baseball..."));
  }
  else if (state == State::Unreadable)
  {
    m_game_mode_warning->setText(
        tr("Game modes need an original copy of Mario Superstar Baseball, "
           "but a copy in your games list can't be read. Make sure that no "
           "other program is using it."));
  }
  else if (state == State::Modified)
  {
    m_game_mode_warning->setText(tr("Game modes need an original copy of Mario Superstar Baseball, "
                                    "and none was found in your games list."));
    if (m_local_tagset->currentIndex() != 0)
    {
      m_local_tagset->setCurrentIndex(0);
      SetTagSet();
    }
  }
}

void LocalPlayersWidget::ValidateAndApplyFastReset()
{
  // Netplay sets the flag from the lobby's HUD. Check for a lobby, not a running game:
  // IsNetPlayRunning() is only true between StartGame and StopGame.
  if (Settings::Instance().GetNetPlayClient())
    return;

  if (!m_fast_reset_checkbox->isChecked())
  {
    m_fast_reset_status->setText(tr("Fast Reset is disabled."));
    if (m_quick_match_checkbox->isChecked())
      ApplyQuickMatch();
    else
      Gecko::setFastResetFromHUD(false);
    return;
  }

  Core::SetTagSet(m_tagset_combobox_map[m_local_tagset->currentIndex()], false);

  const std::string hudPath = File::GetUserPath(D_HUDFILES_IDX) + "hud.json";

  // The opponent can be on any of ports 2-4, so take the local player and boot port from the
  // HUD's recorded port. Fall back to Player 2 when the HUD has no human opponent port.
  std::optional<uint8_t> opponentPort;
  std::string hudJson;
  if (ReadHUDFile(hudPath, hudJson))
    opponentPort = GetHUDLocalOpponentPort(hudJson);
  const uint8_t opponentPlayerNum = opponentPort ? static_cast<uint8_t>(*opponentPort + 1) : 2;
  const std::optional<uint8_t> p2Port =
      opponentPort ? std::optional<uint8_t>(opponentPlayerNum) : std::nullopt;

  std::string p1Username = LocalPlayers::m_local_player_1.GetUsername();
  std::string p2Username = opponentPlayerNum == 4 ? LocalPlayers::m_local_player_4.GetUsername() :
                           opponentPlayerNum == 3 ? LocalPlayers::m_local_player_3.GetUsername() :
                                                    LocalPlayers::m_local_player_2.GetUsername();

  if (p1Username == "No Player Selected") p1Username = "";
  if (p2Username == "No Player Selected") p2Username = "";

  HUDValidationDetails details;
  int resultCode = allowLoadFromHUD(hudPath, p1Username, p2Username, false, &details);

  if (resultCode != 0)
  {
    Gecko::setFastResetFromHUD(false);
    switch (resultCode)
    {
    case 2:
      m_fast_reset_status->setText(tr("Error: HUD file not found or could not be parsed."));
      break;
    case 3:
    {
      QString hudTagSetLabel = QString::number(details.hudTagSetId);
      if (details.hudTagSetId >= 0)
      {
        for (const auto& [idx, tagset] : m_tagset_combobox_map)
        {
          if (tagset.has_value() && tagset.value().id == details.hudTagSetId)
          {
            hudTagSetLabel = QString::fromStdString(tagset.value().name);
            break;
          }
        }
      }
      if (details.hudTagSetId == -1)
        m_fast_reset_status->setText(
            tr("Error: Game Mode mismatch. HUD has no Game Mode, but '%1' is active. "
               "Deselect the Game Mode or use a HUD from a '%1' match.")
                .arg(QString::fromStdString(details.activeTagSetName)));
      else if (details.activeTagSetName.empty())
        m_fast_reset_status->setText(
            tr("Error: Game Mode mismatch. HUD expects '%1', but no Game Mode is selected.")
                .arg(hudTagSetLabel));
      else
        m_fast_reset_status->setText(
            tr("Error: Game Mode mismatch. HUD expects '%1', but '%2' is active.")
                .arg(hudTagSetLabel)
                .arg(QString::fromStdString(details.activeTagSetName)));
      break;
    }
    case 4:
      m_fast_reset_status->setText(
          tr("Error: Player mismatch. HUD expects Away='%1', Home='%2'. "
             "Player 1 is '%3', Player %4 is '%5'.")
              .arg(QString::fromStdString(details.hudAwayPlayer))
              .arg(QString::fromStdString(details.hudHomePlayer))
              .arg(QString::fromStdString(p1Username.empty() ? "None" : p1Username))
              .arg(opponentPlayerNum)
              .arg(QString::fromStdString(p2Username.empty() ? "None" : p2Username)));
      break;
    default:
      m_fast_reset_status->setText(tr("Error: Unknown validation failure."));
      break;
    }
    return;
  }

  if (!LoadStateFromHud(hudPath, Gecko::HUDState, p1Username, p2Username, p2Port))
  {
    Gecko::setFastResetFromHUD(false);
    m_fast_reset_status->setText(tr("Error: Failed to parse game state from HUD file."));
    return;
  }

  Gecko::setFastResetFromHUD(true);
  m_fast_reset_status->setText(tr("Fast Reset is enabled. Game state loaded successfully.\n"
                                  "Start the game to apply."));
}

// Sets up the next game to start in the match. It boots the same way as a Fast Reset.
void LocalPlayersWidget::ApplyQuickMatch()
{
  if (!m_quick_match_checkbox->isChecked())
    return;

  if (Settings::Instance().GetNetPlayClient())
  {
    m_quick_match_status->setText(tr("Quick Match is only for local games. Leave the netplay lobby "
                                     "to use it."));
    return;
  }

  // The running game may still be using the match it started with
  if (Core::GetState(Core::System::GetInstance()) != Core::State::Uninitialized)
  {
    m_quick_match_status->setText(tr("These settings apply the next time the game is started."));
    return;
  }

  const std::optional<MSBQuickMatchGameState> match = m_quick_match->CreateMatch();
  Gecko::setFastResetFromHUD(match.has_value());
  if (!match)
  {
    m_quick_match_status->setText(
        m_quick_match->NeedsCaptain() ?
            tr("This Game Mode needs a captain on both teams. Choose rosters that have one.") :
            tr("Quick Match needs a complete roster. Make one in the Rosters window."));
    return;
  }

  Gecko::HUDState = *match;
  m_quick_match_status->setText(tr("The match is ready. Start the game to play it."));
}

void LocalPlayersWidget::UpdateQuickMatch()
{
  m_quick_match->ReloadRosters();
  ApplyQuickMatch();
}

void LocalPlayersWidget::OnQuickMatchToggled(bool enabled)
{
  m_quick_match->setVisible(enabled);
  m_quick_match_status->setVisible(enabled);

  if (enabled)
  {
    emit QuickMatchShown();

    // The game can only start one way
    m_fast_reset_checkbox->setChecked(false);
    UpdateQuickMatch();
  }
  else if (!m_fast_reset_checkbox->isChecked() && !Settings::Instance().GetNetPlayClient() &&
           Core::GetState(Core::System::GetInstance()) == Core::State::Uninitialized)
  {
    Gecko::setFastResetFromHUD(false);
  }
}

void LocalPlayersWidget::OnEmulationStateChanged(Core::State state)
{
  if (state == Core::State::Uninitialized)
  {
    CheckGameModesAreAllowed();

    m_fast_reset_checkbox->setChecked(false);
    // If this game was stopped to start another, the next one may already be booting into its Quick
    // Match by now
    if (!m_quick_match_checkbox->isChecked() || Settings::Instance().GetNetPlayClient())
      Gecko::setFastResetFromHUD(false);
    m_fast_reset_status->setText(tr("Fast Reset was cleared after emulation stopped."));

    // Re-apply local game options only after the netplay session ends, not between games.
    if (!NetPlay::IsNetPlayRunning())
    {
      Gecko::setNightStadiumLocal(m_night_stadium->isChecked());
      Gecko::setDisableReplaysLocal(m_disable_replays->isChecked());
    }
  }

  ApplyQuickMatch();
}

void LocalPlayersWidget::LoadLocalGameOptions()
{
  Common::IniFile ini;
  ini.Load(File::GetUserPath(F_LOCALPLAYERSCONFIG_IDX));

  bool nightStadium = false;
  bool disableReplays = false;
  ini.GetOrCreateSection("Local Game Options")->Get("NightStadium", &nightStadium, false);
  ini.GetOrCreateSection("Local Game Options")->Get("DisableReplays", &disableReplays, false);

  // Block signals so the stateChanged handlers don't fire redundant saves during load.
  m_night_stadium->blockSignals(true);
  m_disable_replays->blockSignals(true);

  m_night_stadium->setChecked(nightStadium);
  m_disable_replays->setChecked(disableReplays);

  m_night_stadium->blockSignals(false);
  m_disable_replays->blockSignals(false);

  Gecko::setNightStadiumLocal(nightStadium);
  Gecko::setDisableReplaysLocal(disableReplays);
}

void LocalPlayersWidget::SaveLocalGameOptions()
{
  const auto ini_path = std::string(File::GetUserPath(F_LOCALPLAYERSCONFIG_IDX));
  Common::IniFile ini;
  ini.Load(ini_path);

  ini.GetOrCreateSection("Local Game Options")->Set("NightStadium", m_night_stadium->isChecked());
  ini.GetOrCreateSection("Local Game Options")->Set("DisableReplays", m_disable_replays->isChecked());

  ini.Save(ini_path);
}

bool LocalPlayersWidget::IsValidUser(LocalPlayers::LocalPlayers::Player player)
{
  LocalPlayers::LocalPlayers::AccountValidationType type = player.ValidateAccount(m_http);

  if (type == LocalPlayers::LocalPlayers::Invalid)
  {
    std::string errormsg = "Invalid Rio Account: " + player.username + "\n\nMake sure to use a valid Rio account, or check your intenet connection.";
    ModalMessageBox::critical(this, tr("Error"), QString::fromStdString(errormsg));
    return false;
  }
  else
  {
    return true;
  }
}

void LocalPlayersWidget::ConnectWidgets()
{
  connect(m_player_list_0, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetPortInfo);
  connect(m_player_list_1, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetPortInfo);
  connect(m_player_list_2, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetPortInfo);
  connect(m_player_list_3, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetPortInfo);
  connect(m_player_list_4, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetPortInfo);

  connect(m_local_tagset, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::SetTagSet);
  connect(m_local_tagset, qOverload<int>(&QComboBox::activated), this,
          &LocalPlayersWidget::CheckGameModesAreAllowed);

  connect(m_add_button, &QPushButton::clicked, this, &LocalPlayersWidget::OnAddPlayers);
  connect(m_remove_button, &QPushButton::clicked, this, &LocalPlayersWidget::OnRemovePlayers);

  connect(m_fast_reset_checkbox, &QCheckBox::toggled, this, [this](bool enabled) {
    if (enabled)
      m_quick_match_checkbox->setChecked(false);
    ValidateAndApplyFastReset();
  });

  connect(m_quick_match_checkbox, &QCheckBox::toggled, this,
          &LocalPlayersWidget::OnQuickMatchToggled);
  connect(m_quick_match, &QuickMatchWidget::Changed, this, &LocalPlayersWidget::ApplyQuickMatch);
  connect(m_quick_match, &QuickMatchWidget::RosterSaved, this, &LocalPlayersWidget::RosterSaved);

  connect(m_night_stadium, &QCheckBox::stateChanged, this, [this]() {
    Gecko::setNightStadiumLocal(m_night_stadium->isChecked());
    SaveLocalGameOptions();
  });

  connect(m_disable_replays, &QCheckBox::stateChanged, this, [this]() {
    Gecko::setDisableReplaysLocal(m_disable_replays->isChecked());
    SaveLocalGameOptions();
  });

  connect(&Settings::Instance(), &Settings::EmulationStateChanged, this,
          &LocalPlayersWidget::OnEmulationStateChanged);

  m_rio_games_timer = new QTimer(this);
  m_rio_games_timer->setSingleShot(true);
  m_rio_games_timer->setInterval(1000);
  connect(m_rio_games_timer, &QTimer::timeout, this, &LocalPlayersWidget::CheckGameModesAreAllowed);
  connect(&m_game_list_model, &GameListModel::RioGamesChanged, this,
          &LocalPlayersWidget::OnRioGamesChanged);
}
