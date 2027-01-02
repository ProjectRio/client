// Copyright 2017 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/GeckoCodeWidget.h"

#include <algorithm>
#include <functional>
#include <utility>

#include <QCursor>
#include <QFontDatabase>
#include <QFormLayout>
#include <QHBoxLayout>
#ifdef USE_RETRO_ACHIEVEMENTS
#include <QIcon>
#endif  // USE_RETRO_ACHIEVEMENTS
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QMenu>
#include <QPainter>
#include <QPalette>
#include <QPushButton>
#include <QScrollBar>
#include <QStyle>
#include <QStyledItemDelegate>
#include <QTextEdit>
#include <QVBoxLayout>

#include "Common/FileUtil.h"
#include "Common/IniFile.h"

#include "Core/AchievementManager.h"
#include "Core/ConfigManager.h"
#include "Core/GeckoCode.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/RioGeckoCodes.h"

#include "DolphinQt/Config/CheatCodeEditor.h"
#include "DolphinQt/Config/CheatWarningWidget.h"
#include "DolphinQt/Config/HardcoreWarningWidget.h"
#include "DolphinQt/QtUtils/ModalMessageBox.h"
#include "DolphinQt/QtUtils/NonDefaultQPushButton.h"
#include "DolphinQt/QtUtils/QtUtils.h"
#include "DolphinQt/QtUtils/WrapInScrollArea.h"
#include "DolphinQt/Resources.h"
#ifdef USE_RETRO_ACHIEVEMENTS
#include "DolphinQt/Settings.h"
#endif  // USE_RETRO_ACHIEVEMENTS

// Project Rio
// The Rio icon is pixel art of this size, so it's only sharp at a multiple of it.
constexpr int RIO_ICON_SIZE = 16;
constexpr int RIO_ICON_GAP = 6;

constexpr int CODE_INDEX_ROLE = Qt::UserRole;
constexpr int IS_RIO_CODE_ROLE = Qt::UserRole + 1;

namespace
{
// Puts the Rio icon right after the names of Rio's codes. An item's own icon would go before it.
class CodeListDelegate final : public QStyledItemDelegate
{
public:
  using QStyledItemDelegate::QStyledItemDelegate;

  void paint(QPainter* painter, const QStyleOptionViewItem& option,
             const QModelIndex& index) const override
  {
    if (!index.data(IS_RIO_CODE_ROLE).toBool())
    {
      QStyledItemDelegate::paint(painter, option, index);
      return;
    }

    QStyleOptionViewItem item = option;
    initStyleOption(&item, index);
    const QStyle* const style = item.widget->style();
    // Styles leave this much space on both sides of the text
    const int margin = style->pixelMetric(QStyle::PM_FocusFrameHMargin, &item, item.widget) + 1;
    const QRect text_rect = style->subElementRect(QStyle::SE_ItemViewItemText, &item, item.widget)
                                .adjusted(margin, 0, -margin, 0);
    item.text = item.fontMetrics.elidedText(item.text, item.textElideMode,
                                            text_rect.width() - RIO_ICON_GAP - RIO_ICON_SIZE);
    style->drawControl(QStyle::CE_ItemViewItem, &item, painter, item.widget);

    const QRect icon_rect(
        text_rect.left() + item.fontMetrics.horizontalAdvance(item.text) + RIO_ICON_GAP,
        text_rect.top() + (text_rect.height() - RIO_ICON_SIZE) / 2, RIO_ICON_SIZE, RIO_ICON_SIZE);
    Resources::GetMisc(Resources::MiscID::RioIcon)
        .paint(painter, QStyle::visualRect(item.direction, text_rect, icon_rect));
  }

  QSize sizeHint(const QStyleOptionViewItem& option, const QModelIndex& index) const override
  {
    // Every row is tall enough for the icon, so they're all the same height
    const QSize size = QStyledItemDelegate::sizeHint(option, index);
    const bool is_rio_code = index.data(IS_RIO_CODE_ROLE).toBool();
    return QSize(size.width() + (is_rio_code ? RIO_ICON_GAP + RIO_ICON_SIZE : 0),
                 std::max(size.height(), RIO_ICON_SIZE + 2));
  }
};
}  // namespace

GeckoCodeWidget::GeckoCodeWidget(std::string game_id, std::string gametdb_id, u16 game_revision,
                                 bool restart_required)
    : m_game_id(std::move(game_id)), m_gametdb_id(std::move(gametdb_id)),
      m_game_revision(game_revision), m_restart_required(restart_required)
{
  CreateWidgets();
  ConnectWidgets();

  LoadCodes();
}

void GeckoCodeWidget::ChangeGame(std::string game_id, std::string gametdb_id,
                                 const u16 game_revision)
{
  m_game_id = std::move(game_id);
  m_gametdb_id = std::move(gametdb_id);
  m_game_revision = game_revision;
  m_restart_required = false;

  m_gecko_codes.clear();
  m_code_list->clear();
  m_name_label->clear();
  m_creator_label->clear();
  m_code_description->clear();
  m_code_view->clear();

  // If a CheatCodeEditor is open, it's now trying to add or edit a code in the previous game's code
  // list which is no longer loaded. Letting the user save the code wouldn't make sense, so close
  // the dialog instead.
  m_cheat_code_editor->reject();

  LoadCodes();
}

GeckoCodeWidget::~GeckoCodeWidget() = default;

void GeckoCodeWidget::showEvent(QShowEvent* event)
{
  // Project Rio: this widget is kept alive between openings (the Mods dialog is created once and
  // reused), so re-read the ini every time it's shown to pick up codes added since (e.g. by
  // CGecko).
  LoadCodes();
  QWidget::showEvent(event);
}

void GeckoCodeWidget::CreateWidgets()
{
  m_warning = new CheatWarningWidget(m_game_id, m_restart_required, this);
#ifdef USE_RETRO_ACHIEVEMENTS
  m_hc_warning = new HardcoreWarningWidget(this);
#endif  // USE_RETRO_ACHIEVEMENTS
  // Project Rio
  m_search_box = new QLineEdit;
  m_search_box->setPlaceholderText(tr("Search codes..."));
  m_search_box->setClearButtonEnabled(true);
  m_code_list = new QtUtils::MinimumSizeHintWidget<QListWidget>;
  m_code_list->setItemDelegate(new CodeListDelegate(m_code_list));

  m_rio_note = new QLabel(
      tr("Codes with the Rio icon come from Rio Web and get bug fixes automatically."));
  m_rio_note->setWordWrap(true);
  // It's only a note, so it stands back from the details of the selected code below it
  QFont rio_note_font = m_rio_note->font();
  rio_note_font.setItalic(true);
  rio_note_font.setPointSizeF(rio_note_font.pointSizeF() * 0.9);
  m_rio_note->setFont(rio_note_font);
  m_rio_note->setForegroundRole(QPalette::PlaceholderText);
  m_rio_note->setContentsMargins(0, 0, 0, 8);

  m_name_label = new QLabel;
  m_creator_label = new QLabel;

  m_code_list->setContextMenuPolicy(Qt::CustomContextMenu);

  QFont monospace(QFontDatabase::systemFont(QFontDatabase::FixedFont).family());

  const auto line_height = QFontMetrics(font()).lineSpacing();

  m_code_description = new QTextEdit;
  m_code_description->setFont(monospace);
  m_code_description->setReadOnly(true);
  // Project Rio: a taller description, with a permanent scroll bar to stop it auto-scrolling
  m_code_description->setFixedHeight(line_height * 10);
  m_code_description->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOn);

  m_code_view = new QTextEdit;
  m_code_view->setFont(monospace);
  m_code_view->setReadOnly(true);
  m_code_view->setFixedHeight(line_height * 10);

  m_add_code = new NonDefaultQPushButton(tr("&Add New Code..."));
  m_edit_code = new NonDefaultQPushButton(tr("&Edit Code..."));
  m_remove_code = new NonDefaultQPushButton(tr("&Remove Code"));
  m_download_codes = new NonDefaultQPushButton(tr("Download Codes"));
  m_toggle_all_codes = new NonDefaultQPushButton(tr("Disable All"));

  m_cheat_code_editor = new CheatCodeEditor(this);

  auto* const layout = new QVBoxLayout{this};

  layout->addWidget(m_warning);
#ifdef USE_RETRO_ACHIEVEMENTS
  layout->addWidget(m_hc_warning);
#endif  // USE_RETRO_ACHIEVEMENTS
  layout->addWidget(m_search_box);
  layout->addWidget(m_code_list);
  layout->addWidget(m_rio_note);

  auto* info_layout = new QFormLayout;

  info_layout->addRow(tr("Name:"), m_name_label);
  info_layout->addRow(tr("Creator:"), m_creator_label);
  info_layout->addRow(tr("Description:"), static_cast<QWidget*>(nullptr));

  info_layout->setFormAlignment(Qt::AlignLeft | Qt::AlignTop);

  for (QLabel* label : {m_name_label, m_creator_label})
  {
    label->setTextInteractionFlags(Qt::TextSelectableByMouse);
    label->setCursor(Qt::IBeamCursor);
  }

  layout->addLayout(info_layout);
  layout->addWidget(m_code_description);
  layout->addWidget(m_code_view);
  m_code_view->hide();  // Project Rio: show the longer description instead of the raw code

  QHBoxLayout* btn_layout = new QHBoxLayout;

  btn_layout->addWidget(m_add_code);
  btn_layout->addWidget(m_edit_code);
  btn_layout->addWidget(m_remove_code);
  btn_layout->addWidget(m_download_codes);
  btn_layout->addWidget(m_toggle_all_codes);

  layout->addLayout(btn_layout);
}

void GeckoCodeWidget::ConnectWidgets()
{
  connect(m_code_list, &QListWidget::itemSelectionChanged, this,
          &GeckoCodeWidget::OnSelectionChanged);
  connect(m_code_list, &QListWidget::itemChanged, this, &GeckoCodeWidget::OnItemChanged);
  connect(m_code_list->model(), &QAbstractItemModel::rowsMoved, this,
          &GeckoCodeWidget::OnListReordered);
  connect(m_code_list, &QListWidget::customContextMenuRequested, this,
          &GeckoCodeWidget::OnContextMenuRequested);

  connect(m_search_box, &QLineEdit::textChanged, this, &GeckoCodeWidget::FilterList);
  connect(m_add_code, &QPushButton::clicked, this, &GeckoCodeWidget::AddCode);
  connect(m_remove_code, &QPushButton::clicked, this, &GeckoCodeWidget::RemoveCode);
  connect(m_edit_code, &QPushButton::clicked, this, &GeckoCodeWidget::EditCode);
  connect(m_download_codes, &QPushButton::clicked, this, &GeckoCodeWidget::DownloadCodes);
  connect(m_toggle_all_codes, &QPushButton::clicked, this, &GeckoCodeWidget::ToggleAllCodes);
  connect(m_warning, &CheatWarningWidget::OpenCheatEnableSettings, this,
          &GeckoCodeWidget::OpenGeneralSettings);
#ifdef USE_RETRO_ACHIEVEMENTS
  connect(m_hc_warning, &HardcoreWarningWidget::OpenAchievementSettings, this,
          &GeckoCodeWidget::OpenAchievementSettings);
  connect(&Settings::Instance(), &Settings::EmulationStateChanged, this,
          &GeckoCodeWidget::UpdateList);
#endif  // USE_RETRO_ACHIEVEMENTS
}

void GeckoCodeWidget::OnSelectionChanged()
{
  const QList<QListWidgetItem*> items = m_code_list->selectedItems();
  const bool empty = items.empty();

  m_edit_code->setDisabled(empty);
  m_remove_code->setDisabled(empty);

  if (empty)
    return;

  const QListWidgetItem* const selected = items[0];

  const int index = selected->data(CODE_INDEX_ROLE).toInt();

  const auto& code = m_gecko_codes[index];

  m_name_label->setText(QString::fromStdString(code.name));
  m_creator_label->setText(QString::fromStdString(code.creator));

  m_code_description->clear();

  for (const auto& line : code.notes)
    m_code_description->append(QString::fromStdString(line));

  // Project Rio: start at the top of the description
  QScrollBar* scroll_bar = m_code_description->verticalScrollBar();
  scroll_bar->setValue(scroll_bar->minimum());

  m_code_view->clear();

  for (const auto& c : code.codes)
    m_code_view->append(QString::fromStdString(c.original_line));
}

void GeckoCodeWidget::OnItemChanged(QListWidgetItem* item)
{
  const int index = item->data(CODE_INDEX_ROLE).toInt();
  m_gecko_codes[index].enabled = (item->checkState() == Qt::Checked);

  if (!m_restart_required)
    Gecko::SetActiveCodes(m_gecko_codes, m_game_id, m_game_revision);

  UpdateToggleButton();
  MakeEnabledList();
  SaveCodes();
}

void GeckoCodeWidget::AddCode()
{
  Gecko::GeckoCode code;
  code.enabled = false;

  m_cheat_code_editor->SetGeckoCode(&code);
  if (m_cheat_code_editor->exec() == QDialog::Rejected)
    return;

  m_gecko_codes.push_back(std::move(code));
  SaveCodes();
  UpdateList();
}

void GeckoCodeWidget::EditCode()
{
  const auto* item = m_code_list->currentItem();
  if (item == nullptr)
    return;

  const int index = item->data(CODE_INDEX_ROLE).toInt();
  const bool enabled = item->checkState() == Qt::Checked;

  // Project Rio: changing one of Rio's codes makes it the player's own, so check that they mean to
  Gecko::GeckoCode edited = m_gecko_codes[index];
  const bool was_rio_code = Gecko::IsRioCode(edited, m_rio_records);

  m_cheat_code_editor->SetGeckoCode(&edited);
  do
  {
    // Goes back to the editor, with what they typed, if they don't want to go through with it
    if (m_cheat_code_editor->exec() == QDialog::Rejected)
      return;
  } while (was_rio_code && !Gecko::IsRioCode(edited, m_rio_records) &&
           ModalMessageBox::warning(
               this, tr("Make this your own code?"),
               tr("This code is from Project Rio. If you change its name or its code, it becomes "
                  "your own and stops getting fixes.\n\nDo you want to save it?"),
               QMessageBox::Save | QMessageBox::Cancel) != QMessageBox::Save);

  m_gecko_codes[index] = std::move(edited);
  SaveCodes();
  UpdateList();

  if (!m_restart_required && enabled)
    Gecko::SetActiveCodes(m_gecko_codes, m_game_id, m_game_revision);
}

void GeckoCodeWidget::RemoveCode()
{
  const auto* item = m_code_list->currentItem();

  if (item == nullptr)
    return;

  m_gecko_codes.erase(m_gecko_codes.begin() + item->data(CODE_INDEX_ROLE).toInt());

  UpdateList();
  SaveCodes();
}

void GeckoCodeWidget::LoadCodes()
{
  if (!m_game_id.empty())
  {
    Common::IniFile game_ini_local;

    // We don't use LoadLocalGameIni() here because user cheat codes that are installed via the UI
    // will always be stored in GS/${GAMEID}.ini
    game_ini_local.Load(File::GetUserPath(D_GAMESETTINGS_IDX) + m_game_id + ".ini");

    const Common::IniFile game_ini_default =
        SConfig::LoadDefaultGameIni(m_game_id, m_game_revision);
    m_gecko_codes = Gecko::LoadCodes(game_ini_default, game_ini_local, m_game_id, false);
    m_rio_records = Gecko::LoadRioCodeRecords(game_ini_local);
  }

  m_code_list->setEnabled(!m_game_id.empty());
  m_name_label->setEnabled(!m_game_id.empty());
  m_creator_label->setEnabled(!m_game_id.empty());
  m_code_description->setEnabled(!m_game_id.empty());
  m_code_view->setEnabled(!m_game_id.empty());

  m_add_code->setEnabled(!m_game_id.empty());
  m_edit_code->setEnabled(false);
  m_remove_code->setEnabled(false);
  m_download_codes->setEnabled(!m_game_id.empty());

  // Project Rio: say which game's codes the button downloads
  if (m_game_id == "GYQE01")
    m_download_codes->setToolTip(tr("Download Mario Superstar Baseball Codes"));
  else if (m_game_id == "GFTE01")
    m_download_codes->setToolTip(tr("Download Mario Golf Toadstool Tour Codes"));
  else
    m_download_codes->setToolTip(tr("Download Codes from WiiRD Database"));

  UpdateList();
}

void GeckoCodeWidget::SaveCodes()
{
  if (m_game_id.empty())
    return;

  const auto ini_path =
      std::string(File::GetUserPath(D_GAMESETTINGS_IDX)).append(m_game_id).append(".ini");

  Common::IniFile game_ini_local;
  game_ini_local.Load(ini_path);
  Gecko::SaveCodes(game_ini_local, m_gecko_codes);
  game_ini_local.Save(ini_path);
}

void GeckoCodeWidget::OnContextMenuRequested()
{
  QMenu menu;

  menu.addAction(tr("Sort Alphabetically"), this, &GeckoCodeWidget::SortAlphabetically);
  menu.addAction(tr("Show Enabled Codes First"), this, &GeckoCodeWidget::SortEnabledCodesFirst);
  menu.addAction(tr("Show Disabled Codes First"), this, &GeckoCodeWidget::SortDisabledCodesFirst);

  menu.exec(QCursor::pos());
}

void GeckoCodeWidget::SortAlphabetically()
{
  m_code_list->sortItems();
  OnListReordered();
}

void GeckoCodeWidget::SortEnabledCodesFirst()
{
  std::ranges::stable_partition(m_gecko_codes, std::identity{}, &Gecko::GeckoCode::enabled);
  UpdateList();
  SaveCodes();
}

void GeckoCodeWidget::SortDisabledCodesFirst()
{
  std::ranges::stable_partition(m_gecko_codes, std::logical_not{}, &Gecko::GeckoCode::enabled);
  UpdateList();
  SaveCodes();
}

bool GeckoCodeWidget::IsEveryCodeEnabled()
{
  // Project Rio: built-in codes aren't in the list, so they don't count
  return std::ranges::all_of(m_gecko_codes, [](const Gecko::GeckoCode& code) {
    return code.enabled || code.built_in_code;
  });
}

void GeckoCodeWidget::UpdateToggleButton()
{
  if (IsEveryCodeEnabled())
    m_toggle_all_codes->setText(tr("Disable All"));
  else
    m_toggle_all_codes->setText(tr("Enable All"));

  m_toggle_all_codes->setDisabled(m_code_list->count() == 0);
}

void GeckoCodeWidget::OnListReordered()
{
  // Reorder codes based on the indices of table item
  std::vector<Gecko::GeckoCode> codes;
  codes.reserve(m_gecko_codes.size());

  for (int i = 0; i < m_code_list->count(); i++)
  {
    const int index = m_code_list->item(i)->data(CODE_INDEX_ROLE).toInt();

    codes.push_back(std::move(m_gecko_codes[index]));
  }

  m_gecko_codes = std::move(codes);

  UpdateList();
  SaveCodes();
}

void GeckoCodeWidget::UpdateList()
{
  m_code_list->clear();

  m_rio_note->setHidden(m_rio_records.empty());

  for (size_t i = 0; i < m_gecko_codes.size(); i++)
  {
    const auto& code = m_gecko_codes[i];

    // Project Rio: the codes Rio turns on itself aren't the player's to change
    if (code.built_in_code)
      continue;

    auto* item = new QListWidgetItem(QString::fromStdString(code.name)
                                         .replace(QStringLiteral("&lt;"), QChar::fromLatin1('<'))
                                         .replace(QStringLiteral("&gt;"), QChar::fromLatin1('>')));

    item->setFlags(Qt::ItemIsEnabled | Qt::ItemIsSelectable | Qt::ItemIsUserCheckable |
                   Qt::ItemIsDragEnabled);
    item->setCheckState(code.enabled ? Qt::Checked : Qt::Unchecked);
    item->setData(CODE_INDEX_ROLE, static_cast<int>(i));
    item->setData(IS_RIO_CODE_ROLE, Gecko::IsRioCode(code, m_rio_records));

#ifdef USE_RETRO_ACHIEVEMENTS
    const AchievementManager& achievement_manager = AchievementManager::GetInstance();

    if (achievement_manager.IsHardcoreModeActive())
    {
      const QIcon approved_icon = style()->standardIcon(QStyle::SP_DialogYesButton);
      const QIcon warning_icon = style()->standardIcon(QStyle::SP_MessageBoxWarning);

      if (achievement_manager.IsApprovedGeckoCode(code, m_game_id, m_game_revision))
        item->setIcon(approved_icon);
      else
        item->setIcon(warning_icon);
    }
#endif  // USE_RETRO_ACHIEVEMENTS

    m_code_list->addItem(item);
  }

  m_code_list->setDragDropMode(QAbstractItemView::InternalMove);
  UpdateToggleButton();
  FilterList(m_search_box->text());
  MakeEnabledList();
}

// Project Rio
void GeckoCodeWidget::FilterList(const QString& text)
{
  for (int i = 0; i < m_code_list->count(); i++)
  {
    QListWidgetItem* item = m_code_list->item(i);
    item->setHidden(!text.isEmpty() && !item->text().contains(text, Qt::CaseInsensitive));
  }
}

// Project Rio: lists the enabled codes in the code list's tooltip
void GeckoCodeWidget::MakeEnabledList()
{
  QStringList enabled_codes;
  for (const auto& code : m_gecko_codes)
  {
    if (code.enabled && !code.built_in_code)
      enabled_codes.push_back(QString::fromStdString(code.name));
  }

  if (enabled_codes.empty())
  {
    m_code_list->setToolTip(tr("\nNo Codes Currently Enabled"));
    return;
  }

  m_code_list->setToolTip(
      tr("\nCurrently Enabled Codes: \n- %1").arg(enabled_codes.join(QStringLiteral("\n- "))));
}

// Project Rio
void GeckoCodeWidget::DownloadRioCodes()
{
  const auto rio_codes = Gecko::FetchRioCodes();
  if (!rio_codes)
  {
    ModalMessageBox::critical(this, tr("Error"), tr("Failed to download codes."));
    return;
  }

  const std::string ini_path = File::GetUserPath(D_GAMESETTINGS_IDX) + m_game_id + ".ini";
  const auto changes = Gecko::UpdateAndSaveRioCodes(*rio_codes, true, ini_path, &m_gecko_codes);
  if (!changes)
  {
    ModalMessageBox::critical(this, tr("Error"),
                              tr("The codes were downloaded, but couldn't be saved to %1.")
                                  .arg(QString::fromStdString(ini_path)));
    return;
  }
  LoadCodes();

  QString message = tr("Added %1, updated %2 and removed %3 codes.")
                        .arg(changes->added.size())
                        .arg(changes->updated.size() + changes->new_names.size())
                        .arg(changes->removed.size());
  if (!changes->renamed.empty())
  {
    message += QStringLiteral("\n\n") +
               tr("These codes of your own had the same name as one of Project Rio's, so they were "
                  "renamed:");
    for (const std::string& name : changes->renamed)
      message += QStringLiteral("\n") + QString::fromStdString(name);
  }
  ModalMessageBox::information(this, tr("Download complete"), message);
}

void GeckoCodeWidget::DownloadCodes()
{
  if (m_gametdb_id == Gecko::RIO_CODES_GAME_ID)
  {
    DownloadRioCodes();
    return;
  }

  const auto codes_result = Gecko::DownloadCodes(m_gametdb_id);

  if (!codes_result)
  {
    QString message = tr("Failed to download Gecko codes. The code server may be temporarily "
                         "unavailable. Please try again later.");

    const int http_response_code = codes_result.error();
    if (http_response_code > 0)
      message += tr("\n\nServer response: HTTP %1.").arg(http_response_code);

    ModalMessageBox::critical(this, tr("Download Failed"), message);
    return;
  }

  const std::vector<Gecko::GeckoCode>& codes = *codes_result;
  if (codes.empty())
  {
    ModalMessageBox::critical(this, tr("Error"), tr("File contained no codes."));
    return;
  }

  size_t added_count = 0;
  size_t updated_count = 0;

  for (const auto& code : codes)
  {
    // Project Rio: a changed code replaces the one with the same name. By name first, because a code
    // someone tried as a beta has the same text under another name.
    const auto same_name = std::ranges::find(m_gecko_codes, code.name, &Gecko::GeckoCode::name);
    if (same_name != m_gecko_codes.end())
    {
      if (*same_name != code)
      {
        m_gecko_codes.erase(same_name);
        m_gecko_codes.push_back(code);
        updated_count++;
      }
    }
    else if (std::ranges::find(m_gecko_codes, code) == m_gecko_codes.end())
    {
      m_gecko_codes.push_back(code);
      added_count++;
    }
  }

  UpdateList();
  SaveCodes();

  ModalMessageBox::information(
      this, tr("Download complete"),
      tr("Downloaded %1 codes. (added %2, updated %3)")
          .arg(QString::number(codes.size()), QString::number(added_count),
               QString::number(updated_count)));
}

void GeckoCodeWidget::ToggleAllCodes()
{
  const bool new_state = !IsEveryCodeEnabled();
  const Qt::CheckState new_check_state =
      new_state ? Qt::CheckState::Checked : Qt::CheckState::Unchecked;

  {
    // Without this blocker, the call to setCheckState below would end up loading and saving the ini
    // file once per code.
    QSignalBlocker blocker(m_code_list);

    // Project Rio: go by the list's items, as it leaves out the built-in codes
    for (int i = 0; i < m_code_list->count(); ++i)
    {
      QListWidgetItem* const item = m_code_list->item(i);
      m_gecko_codes[item->data(CODE_INDEX_ROLE).toInt()].enabled = new_state;
      item->setCheckState(new_check_state);
    }
  }

  if (!m_restart_required)
    Gecko::SetActiveCodes(m_gecko_codes, m_game_id, m_game_revision);

  UpdateList();
  SaveCodes();
}
