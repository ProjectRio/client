// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/NewMatchDialog.h"

#include <optional>

#include <QDialogButtonBox>
#include <QPushButton>
#include <QVBoxLayout>

#include "Common/TagSet.h"
#include "Core/RioFunctions.h"
#include "DolphinQt/Config/QuickMatchWidget.h"
#include "DolphinQt/QtUtils/ModalMessageBox.h"

NewMatchDialog::NewMatchDialog(QWidget* parent) : QDialog(parent)
{
  setWindowTitle(tr("Test Game"));
  setWindowFlags(windowFlags() & ~Qt::WindowContextHelpButtonHint);

  m_settings = new QuickMatchWidget;
  m_settings->SetNoCaptainAllowed(Tag::AllowsNoCaptain(Core::GetActiveTagSet(false)));

  auto* buttons = new QDialogButtonBox(QDialogButtonBox::Ok | QDialogButtonBox::Cancel);
  buttons->button(QDialogButtonBox::Ok)->setText(tr("Start Game"));
  connect(buttons, &QDialogButtonBox::accepted, this, &NewMatchDialog::accept);
  connect(buttons, &QDialogButtonBox::rejected, this, &NewMatchDialog::reject);

  auto* layout = new QVBoxLayout(this);
  layout->addWidget(m_settings);
  layout->addWidget(buttons);
}

void NewMatchDialog::accept()
{
  const std::optional<MSBQuickMatchGameState> match = m_settings->CreateMatch();
  if (!match)
  {
    if (m_settings->NeedsCaptain())
    {
      ModalMessageBox::warning(this, tr("Test Game"),
                               tr("The Game Mode in Rio Config needs a captain on both teams."));
    }
    return;
  }
  m_match = *match;
  QDialog::accept();
}
