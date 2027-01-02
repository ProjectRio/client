// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/RioCodeUpdater.h"

#include <algorithm>
#include <optional>
#include <string>
#include <vector>

#include <QApplication>
#include <QObject>
#include <QTimer>

#include "Common/FileUtil.h"
#include "Common/IniFile.h"
#include "Core/ConfigManager.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/System.h"

#include "DolphinQt/Announcements.h"
#include "DolphinQt/Config/GeckoCodeWidget.h"
#include "DolphinQt/Settings.h"

namespace
{
// How often to look again while the codes can't be changed.
constexpr int RETRY_MS = 3000;

void UpdateWhenIdle(Announcements* announcements);

std::string GetIniPath()
{
  return File::GetUserPath(D_GAMESETTINGS_IDX) + Gecko::RIO_CODES_GAME_ID + ".ini";
}

// An open code list would save its own copy over an update, and a game or a lobby may be using the
// codes.
bool IsIdle()
{
  const QWidgetList widgets = QApplication::allWidgets();
  return Core::GetState(Core::System::GetInstance()) == Core::State::Uninitialized &&
         !Settings::Instance().GetNetPlayClient() && !Settings::Instance().GetNetPlayServer() &&
         std::none_of(widgets.begin(), widgets.end(), [](const QWidget* widget) {
           return widget->isVisible() && qobject_cast<const GeckoCodeWidget*>(widget);
         });
}

void OnFetched(Announcements* announcements, const std::vector<Gecko::RioCode>& rio_codes)
{
  if (!IsIdle())
  {
    // Fetch them again afterwards. The player could download newer ones before then, and these
    // would undo that.
    UpdateWhenIdle(announcements);
    return;
  }

  Common::IniFile local_ini;
  if (!local_ini.Load(GetIniPath()))
    return;
  std::vector<Gecko::GeckoCode> codes =
      Gecko::LoadCodes(SConfig::LoadDefaultGameIni(Gecko::RIO_CODES_GAME_ID, 0), local_ini,
                       Gecko::RIO_CODES_GAME_ID, false);
  // Until now, the player's codes came from the pastebin
  const bool is_first_update = Gecko::LoadRioCodeRecords(local_ini).empty();
  const auto changes = Gecko::UpdateAndSaveRioCodes(rio_codes, false, GetIniPath(), &codes);
  // Only the move from the pastebin gets a message. Later updates are silent.
  if (!changes || !is_first_update)
    return;

  std::string body;
  for (const std::string& name : changes->updated)
    body += "- Updated: " + name + '\n';
  for (const auto& [old_name, new_name] : changes->new_names)
    body += "- \"" + old_name + "\" is now \"" + new_name + "\"\n";
  for (const std::string& name : changes->removed)
    body += "- Removed: " + name + '\n';
  for (const std::string& name : changes->renamed)
    body += "- Your own code, renamed because Project Rio's has the same name: " + name + '\n';
  if (body.empty())
    return;

  const QString intro =
      QObject::tr("Project Rio's codes used to come from Pastebin. They've moved to Rio Web, which "
                  "makes them easier for the Project Rio team to maintain, and your copies now get "
                  "fixes automatically.") +
      QStringLiteral("\n\n") +
      (changes->renamed.empty() ?
           QObject::tr("Codes you add or edit yourself are left alone.") :
           QObject::tr("Codes you added or edited yourself still do the same thing, but some were "
                       "renamed.")) +
      QStringLiteral("\n\n") + QObject::tr("Here are the codes that changed:");
  announcements->ShowNotice(QObject::tr("Your Gecko codes were updated"),
                            intro + QStringLiteral("\n\n") + QString::fromStdString(body));
}

void UpdateWhenIdle(Announcements* announcements)
{
  // Everything here stops if the main window is gone, and the announcements with it
  if (!IsIdle())
  {
    QTimer::singleShot(RETRY_MS, announcements,
                       [announcements] { UpdateWhenIdle(announcements); });
    return;
  }

  auto* fetcher = new RioCodeFetcher;
  // Runs on the UI thread
  QObject::connect(fetcher, &RioCodeFetcher::Fetched, announcements,
                   [announcements](const std::vector<Gecko::RioCode>& rio_codes) {
                     OnFetched(announcements, rio_codes);
                   });
  fetcher->start();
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

  UpdateWhenIdle(announcements);
}
