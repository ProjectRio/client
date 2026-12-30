// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <string>

#include <QWidget>

#include "Core/MSB_Roster.h"

class QCheckBox;
class QComboBox;
class QLabel;
class QPushButton;
class QTableWidget;

// One team's lineup for a match, which can be changed without changing the saved roster: batting
// order, positions, hands and superstars.
class LineupWidget final : public QWidget
{
  Q_OBJECT
public:
  explicit LineupWidget(QWidget* parent = nullptr);

  // Starts from a roster, dropping any changes. One without characters means there's no roster.
  void SetSavedRoster(const MSBRoster::Roster& roster);
  // The same roster was read again. Keeps the changes unless its characters are different now.
  void UpdateSavedRoster(const MSBRoster::Roster& roster);
  // For the pitcher this team faces
  void SetOpponent(const MSBRoster::Roster& opponent);
  // Takes the roster and the changes to it
  void CopyFrom(const LineupWidget& other);
  // Another player's lineup can only be looked at
  void SetEditable(bool editable);

  // The roster with the changes
  const MSBRoster::Roster& GetRoster() const { return m_roster; }
  // The roster without them
  const MSBRoster::Roster& GetSavedRoster() const { return m_saved; }

signals:
  // The user changed the lineup
  void Changed();
  // The changes were saved to the roster's file
  void RosterSaved();

protected:
  bool eventFilter(QObject* object, QEvent* event) override;

private:
  struct Row
  {
    QComboBox* position;
    QPushButton* bats;
    QPushButton* throws;
    QCheckBox* superstar;
  };

  void CreateRow(int index);
  void RemoveRow(int index);
  bool HasRoster() const;
  bool HasChanges() const;
  void Update();
  void OnEdited();
  void MovePlayer(int from, int to);
  void OnSave();

  MSBRoster::Roster m_saved;
  MSBRoster::Roster m_roster;
  bool m_restoring_header = false;
  bool m_editable = true;

  QLabel* m_facing;
  QTableWidget* m_table;
  std::array<Row, MSBRoster::PLAYERS_PER_ROSTER> m_rows;
  QPushButton* m_up_button;
  QPushButton* m_down_button;
  QPushButton* m_reset_button;
  QPushButton* m_save_button;
  QLabel* m_no_captain;
};
