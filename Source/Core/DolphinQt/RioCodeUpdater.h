// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <vector>

#include <QThread>

#include "Core/RioGeckoCodes.h"

class Announcements;

// Fetches Rio's Gecko codes on its own thread and hands them over with Fetched. Like
// AnnouncementFetcher, it deletes itself when done and nothing waits on it.
class RioCodeFetcher : public QThread
{
  Q_OBJECT
public:
  RioCodeFetcher();
  void run() override;

signals:
  void Fetched(const std::vector<Gecko::RioCode>& rio_codes);
};

// Updates the player's copies of Rio's codes in the background at launch. The first time, it tells
// them what changed. If a game, a lobby or a code list is open, it waits until that's closed. Does
// nothing for players with no codes.
void UpdateRioCodesAtLaunch(Announcements* announcements);
