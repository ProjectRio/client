// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <QDialog>

#include "Core/MSB_GenerateQuickMatchSetupGeckoCode.h"

class QuickMatchWidget;

// Starts a local match between two saved rosters, to try them out from the Rosters window.
class NewMatchDialog final : public QDialog
{
  Q_OBJECT
public:
  explicit NewMatchDialog(QWidget* parent = nullptr);

  // Only once the dialog was accepted
  const MSBQuickMatchGameState& GetMatch() const { return m_match; }

  void accept() override;

private:
  MSBQuickMatchGameState m_match;
  QuickMatchWidget* m_settings;
};
