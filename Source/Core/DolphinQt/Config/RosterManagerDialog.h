// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <string>

#include <QDialog>

#include "Core/MSB_Roster.h"

class QCheckBox;
class QComboBox;
class QLabel;
class QLineEdit;
class QListWidget;
class QPushButton;
class QRadioButton;
class QTableWidget;
class RosterDiamondWidget;

// Creates, edits and deletes saved Mario Superstar Baseball rosters (see Core/MSB_Roster.h).
//
// The list always matches the Rosters folder: New and Duplicate save right away. m_roster is the
// one being edited, and only reaches its file through Save.
class RosterManagerDialog final : public QDialog
{
  Q_OBJECT
public:
  explicit RosterManagerDialog(QWidget* parent = nullptr);

  // Runs however the window is closed. Stays open if the user cancels.
  void reject() override;

protected:
  void showEvent(QShowEvent* event) override;
  bool eventFilter(QObject* object, QEvent* event) override;

private:
  // The controls for one place in the batting order. They stay put, and players move between them.
  struct Row
  {
    QComboBox* character;
    QComboBox* position;
    QComboBox* bats;
    QComboBox* throws;
    QCheckBox* star;
    QRadioButton* captain;
  };

  void CreateWidgets();
  QWidget* CreateListPane();
  QWidget* CreateEditorPane();
  void CreateRow(int index);
  void ConnectWidgets();

  // Reads the folder again and opens the roster saved at path, or the first one if it isn't there.
  void Reload(const std::string& path);
  void SelectInList(const std::string& path);
  void FilterList();
  void Open(const MSBRoster::Roster& roster);
  // Shows m_roster in the editor
  void UpdateEditor();
  // Updates what depends on the whole roster: the diamond, what's missing and the buttons
  void UpdateSummary();
  QString DescribeProblems() const;

  bool HasOpenRoster() const;
  bool HasUnsavedChanges() const;
  // Offers to save unsaved changes. Returns false if the user wants to stay.
  bool ConfirmLeave();
  bool IsNameTaken(const QString& name, const std::string& except_path) const;
  QString MakeUniqueName(const QString& name) const;

  void OnListSelectionChanged();
  void OnNew();
  void OnDuplicate();
  void OnDelete();
  bool OnSave();
  void OnRevert();
  void SaveNew(MSBRoster::Roster roster);

  void OnCharacterEdited(int index);
  void SetCharacter(int index, std::optional<u8> char_id);
  void SetPosition(int index, std::optional<u8> position);
  void SetCaptain(int index, bool captain);
  void MovePlayer(int from, int to);
  void SelectPlayer(int index);

  int AskUser(const QString& text, int buttons, int default_button);
  void ShowError(const QString& text);

  MSBRoster::LoadResult m_saved;
  MSBRoster::Roster m_roster;
  std::string m_saved_json;  // m_roster as it was last saved
  bool m_restoring_header = false;

  QLineEdit* m_search;
  QListWidget* m_list;
  QPushButton* m_new_button;
  QPushButton* m_duplicate_button;
  QPushButton* m_delete_button;
  QLabel* m_load_errors;

  QWidget* m_editor;
  QWidget* m_fields;
  QLineEdit* m_name;
  QComboBox* m_logo;
  QTableWidget* m_table;
  std::array<Row, MSBRoster::PLAYERS_PER_ROSTER> m_rows;
  QPushButton* m_up_button;
  QPushButton* m_down_button;
  RosterDiamondWidget* m_diamond;
  QLabel* m_status;
  QPushButton* m_revert_button;
  QPushButton* m_save_button;
};
