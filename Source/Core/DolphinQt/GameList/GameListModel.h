// Copyright 2015 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <memory>
#include <optional>
#include <string>

#include <QAbstractTableModel>
#include <QMap>
#include <QString>
#include <QStringList>
#include <QVariant>

#include "Core/Core.h"
#include "Core/TimePlayed.h"
#include "Core/TitleDatabase.h"

#include "DolphinQt/GameList/GameTracker.h"

#include "UICommon/RioGameHashCache.h"

namespace UICommon
{
class GameFile;
}

class GameListModel final : public QAbstractTableModel
{
  Q_OBJECT

public:
  explicit GameListModel(QObject* parent = nullptr);

  // Qt's Model/View stuff uses these overrides.
  QVariant data(const QModelIndex& index, int role = Qt::DisplayRole) const override;
  QVariant headerData(int section, Qt::Orientation orientation,
                      int role = Qt::DisplayRole) const override;
  int rowCount(const QModelIndex& parent) const override;
  int columnCount(const QModelIndex& parent) const override;

  std::shared_ptr<const UICommon::GameFile> GetGameFile(int index) const;
  std::string GetNetPlayName(const UICommon::GameFile& game) const;
  bool ShouldDisplayGameListItem(int index) const;
  void SetSearchTerm(const QString& term);

  // Using a custom sort role as it sometimes differs slightly from the default Qt::DisplayRole.
  static constexpr int SORT_ROLE = Qt::UserRole;

  enum class Column
  {
    Platform = 0,
    Banner,
    Title,
    Description,
    Maker,
    ID,
    Country,
    Size,
    FileName,
    FilePath,
    FileFormat,
    BlockSize,
    Compression,
    TimePlayed,
    Tags,
    Count,
  };

  void AddGame(const std::shared_ptr<const UICommon::GameFile>& game);
  void UpdateGame(const std::shared_ptr<const UICommon::GameFile>& game);
  void RemoveGame(const std::string& path);

  std::shared_ptr<const UICommon::GameFile> FindGame(const std::string& path) const;
  std::shared_ptr<const UICommon::GameFile> FindSecondDisc(const UICommon::GameFile& game) const;

  void SetScale(float scale);
  float GetScale() const;

  const QStringList& GetAllTags() const;
  const QStringList GetGameTags(const std::string& path) const;

  void AddGameTag(const std::string& path, const QString& name);
  void RemoveGameTag(const std::string& path, const QString& name);

  void NewTag(const QString& name);
  void DeleteTag(const QString& name);

  void PurgeCache();

  // Whether a copy of Mario Superstar Baseball is modified. Unknown for other games, and until the
  // copy has been checked.
  UICommon::RioGameHashCache::State GetRioGameState(const UICommon::GameFile& game) const;
  // Original if any copy in the games list is, including ones that are filtered out. Otherwise
  // Unknown if that could still change, Unreadable if there's a copy that can't be read, and
  // Modified if there's no original copy.
  UICommon::RioGameHashCache::State GetBestRioGameState() const;
  // The games list doesn't notice when a file inside of an extracted folder changes
  void RecheckRioGameIfChanged(const UICommon::GameFile& game);
  // Like the GameFile functions, but these also cover the contents of Mario Superstar Baseball's
  // files. The comparison is Unknown if that still has to be checked.
  NetPlay::SyncIdentifier GetSyncIdentifier(const UICommon::GameFile& game) const;
  NetPlay::SyncIdentifierComparison
  CompareSyncIdentifier(const UICommon::GameFile& game,
                        const NetPlay::SyncIdentifier& sync_identifier) const;
  // Keeps the background checks from slowing down the check when booting
  void SetRioBootCheckRunning(bool running);
  std::optional<DiscIO::RioGameHash> GetSavedRioGameHash(const std::string& path) const;
  void StoreRioGameHash(const std::string& path,
                        const std::optional<UICommon::RioGameHashCache::FileStamp>& stamp,
                        const DiscIO::RioGameHash& hash);

signals:
  // A copy of Mario Superstar Baseball was added, removed or checked. A file that changes is
  // removed and added again, so wait a moment before acting on a copy that's gone.
  void RioGamesChanged();

private:
  void RequestRioGameCheck(const UICommon::GameFile& game);
  void UpdateRioGameChecksPaused();
  void OnRioGameChecked(const std::string& path);

  // Index in m_games, or -1 if it isn't found
  int FindGameIndex(const std::string& path) const;

  void OnEmulationStateChanged(Core::State state);

  QStringList m_tag_list;
  QMap<QString, QVariant> m_game_tags;

  GameTracker m_tracker;
  QList<std::shared_ptr<const UICommon::GameFile>> m_games;
  Core::TitleDatabase m_title_database;
  TimePlayed m_timer;
  QString m_term;
  float m_scale = 1.0;

  bool m_rio_boot_check_running = false;
  bool m_refreshing = false;
  // Last, so that its thread stops before anything else is destroyed
  UICommon::RioGameHashCache m_rio_game_hashes;
};
