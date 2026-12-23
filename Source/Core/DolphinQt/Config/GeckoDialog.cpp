// Copyright 2016 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/GeckoDialog.h"

#include <algorithm>

#include <QDialogButtonBox>
#include <QTabWidget>
#include <QVBoxLayout>

#include "DolphinQt/Config/GeckoCodeWidget.h"
#include "DolphinQt/QtUtils/WrapInScrollArea.h"

GeckoDialog::GeckoDialog(QWidget* parent) : QDialog(parent)
{
  setWindowTitle(QStringLiteral("Gecko Codes"));

  QVBoxLayout* layout = new QVBoxLayout();
  QTabWidget* tab_widget = new QTabWidget(this);
  GeckoCodeWidget* mssb_gecko = new GeckoCodeWidget("GYQE01", "GYQE01", 0);
  GeckoCodeWidget* mgtt_gecko = new GeckoCodeWidget("GFTE01", "GFTE01", 0);

  connect(mssb_gecko, &GeckoCodeWidget::OpenGeneralSettings, this,
          &GeckoDialog::OpenGeneralSettings);
  connect(mgtt_gecko, &GeckoCodeWidget::OpenGeneralSettings, this,
          &GeckoDialog::OpenGeneralSettings);

  // Leave room for a long list of codes. GetWrappedWidget used to do this with these paddings.
  for (const GeckoCodeWidget* widget : {mssb_gecko, mgtt_gecko})
  {
    const QSize min_size = widget->minimumSizeHint();
    resize(std::max(min_size.width() + 120, width()), std::max(min_size.height() + 200, height()));
  }

  tab_widget->addTab(GetWrappedWidget(mssb_gecko), tr("Mario Superstar Baseball"));
  tab_widget->addTab(GetWrappedWidget(mgtt_gecko), tr("Mario Golf Toadstool Tour"));

  layout->addWidget(tab_widget);

  QDialogButtonBox* close_box = new QDialogButtonBox(QDialogButtonBox::Close);
  connect(close_box, &QDialogButtonBox::rejected, this, &QDialog::reject);

  layout->addWidget(close_box);
  setLayout(layout);
}
