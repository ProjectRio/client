// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <vector>

#include <QRectF>
#include <QString>
#include <QWidget>

namespace MSBRoster
{
struct Roster;
}

// Draws a baseball field with a roster's defensive alignment on it. Everything is drawn here, so no
// images from the game are needed.
class RosterDiamondWidget final : public QWidget
{
  Q_OBJECT
public:
  explicit RosterDiamondWidget(QWidget* parent = nullptr);

  void SetRoster(const MSBRoster::Roster& roster);
  // The player's place in the batting order from 0, or -1 for none.
  void SetSelectedPlayer(int index);

  QSize sizeHint() const override;

signals:
  void PlayerClicked(int index);

protected:
  void paintEvent(QPaintEvent* event) override;
  void mousePressEvent(QMouseEvent* event) override;

private:
  struct Marker
  {
    int position;
    int player;  // -1 when nobody plays here
    int stack;   // Counts up when a file puts several players at one position
    QString name;
  };

  QRectF FieldRect() const;
  QRectF MarkerRect(const Marker& marker) const;

  std::vector<Marker> m_markers;
  int m_selected_player = -1;
};
