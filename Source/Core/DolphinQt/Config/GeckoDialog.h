// Copyright 2016 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <QDialog>

// Project Rio's Mods window: the Gecko codes of the games Rio supports
class GeckoDialog final : public QDialog
{
  Q_OBJECT
public:
  explicit GeckoDialog(QWidget* parent);

signals:
  void OpenGeneralSettings();
};
