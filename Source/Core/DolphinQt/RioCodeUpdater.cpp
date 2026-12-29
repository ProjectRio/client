// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/RioCodeUpdater.h"

#include <algorithm>
#include <string>
#include <vector>

#include <QApplication>
#include <QObject>

#include "Common/FileUtil.h"
#include "Common/IniFile.h"
#include "Core/ConfigManager.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"

#include "DolphinQt/Announcements.h"
#include "DolphinQt/Config/GeckoCodeWidget.h"

namespace
{
std::string GetIniPath()
{
  return File::GetUserPath(D_GAMESETTINGS_IDX) + Gecko::RIO_CODES_GAME_ID + ".ini";
}

void OnFetched(Announcements* announcements, const std::vector<Gecko::RioCode>& rio_codes)
{
  // An open code list would save its own copy over this one, and a game may be reading the file.
  // The next launch will do it instead.
  const QWidgetList widgets = QApplication::allWidgets();
  if (Core::GetState() != Core::State::Uninitialized ||
      std::any_of(widgets.begin(), widgets.end(), [](const QWidget* widget) {
        return widget->isVisible() && qobject_cast<const GeckoCodeWidget*>(widget);
      }))
  {
    return;
  }

  Common::IniFile local_ini;
  if (!local_ini.Load(GetIniPath()))
    return;
  std::vector<Gecko::GeckoCode> codes =
      Gecko::LoadCodes(SConfig::LoadDefaultGameIni(Gecko::RIO_CODES_GAME_ID, 0), local_ini,
                       Gecko::RIO_CODES_GAME_ID, false);
  std::vector<Gecko::RioCodeRecord> records = Gecko::LoadRioCodeRecords(local_ini);
  const Gecko::RioCodeChanges changes = Gecko::UpdateRioCodes(rio_codes, false, &codes, &records);
  Gecko::SaveCodes(local_ini, codes);
  Gecko::SaveRioCodeRecords(local_ini, records);
  local_ini.Save(GetIniPath());

  std::string body;
  for (const std::string& name : changes.updated)
    body += "- Updated: " + name + '\n';
  for (const std::string& name : changes.removed)
    body += "- Removed: " + name + '\n';
  if (!body.empty())
  {
    announcements->ShowNotice(
        QObject::tr("Your Gecko codes were updated"),
        QObject::tr("These codes from Project Rio have changed. Codes you added or edited yourself "
                    "were left alone.") +
            QStringLiteral("\n\n") + QString::fromStdString(body));
  }
}
}  // namespace

RioCodeFetcher::RioCodeFetcher()
{
  connect(this, &QThread::finished, this, &QObject::deleteLater);
}

void RioCodeFetcher::run()
{
  if (const auto rio_codes = Gecko::FetchRioCodes())
    emit Fetched(*rio_codes);
}

void UpdateRioCodesAtLaunch(Announcements* announcements)
{
  Common::IniFile local_ini;
  std::vector<std::string> lines;
  if (!local_ini.Load(GetIniPath()) || !local_ini.GetLines("Gecko", &lines) || lines.empty())
    return;

  auto* fetcher = new RioCodeFetcher;
  // Runs on the UI thread, and not at all if the main window is gone by then
  QObject::connect(fetcher, &RioCodeFetcher::Fetched, announcements,
                   [announcements](const std::vector<Gecko::RioCode>& rio_codes) {
                     OnFetched(announcements, rio_codes);
                   });
  fetcher->start();
}
