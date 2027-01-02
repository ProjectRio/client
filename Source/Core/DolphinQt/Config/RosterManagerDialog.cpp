// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/RosterManagerDialog.h"

#include <algorithm>
#include <utility>
#include <vector>

#include <QAbstractItemView>
#include <QCheckBox>
#include <QComboBox>
#include <QCompleter>
#include <QDesktopServices>
#include <QEvent>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QMenu>
#include <QPushButton>
#include <QRadioButton>
#include <QShowEvent>
#include <QSignalBlocker>
#include <QSplitter>
#include <QTableWidget>
#include <QTimer>
#include <QUrl>
#include <QVBoxLayout>

#include "Common/FileUtil.h"

#include "Core/Config/MainSettings.h"

#include "DolphinQt/Config/NewMatchDialog.h"
#include "DolphinQt/Config/RosterDiamondWidget.h"
#include "DolphinQt/QtUtils/ModalMessageBox.h"
#include "DolphinQt/Settings.h"

namespace
{
enum Column
{
  COLUMN_CHARACTER,
  COLUMN_POSITION,
  COLUMN_BATS,
  COLUMN_THROWS,
  COLUMN_STAR,
  COLUMN_CAPTAIN,
  NUM_COLUMNS
};

constexpr int PATH_ROLE = Qt::UserRole;
constexpr int NAME_ROLE = Qt::UserRole + 1;
constexpr int MAX_NAME_LENGTH = 64;

// Which row of the lineup a control is in
constexpr char ROW_PROPERTY[] = "roster_row";

std::optional<u8> CurrentValue(const QComboBox* combo)
{
  const QVariant value = combo->currentData();
  return value.isValid() ? std::optional<u8>(static_cast<u8>(value.toUInt())) : std::nullopt;
}

void ShowValue(QComboBox* combo, std::optional<u8> value)
{
  combo->setCurrentIndex(value ? combo->findData(static_cast<uint>(*value)) : -1);
}

QWidget* Centered(QWidget* widget)
{
  auto* container = new QWidget;
  auto* layout = new QHBoxLayout(container);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(widget, 0, Qt::AlignCenter);
  return container;
}

QString PositionName(int position)
{
  switch (position)
  {
  case 0:
    return RosterManagerDialog::tr("pitcher");
  case 1:
    return RosterManagerDialog::tr("catcher");
  case 2:
    return RosterManagerDialog::tr("first base");
  case 3:
    return RosterManagerDialog::tr("second base");
  case 4:
    return RosterManagerDialog::tr("third base");
  case 5:
    return RosterManagerDialog::tr("shortstop");
  case 6:
    return RosterManagerDialog::tr("left field");
  case 7:
    return RosterManagerDialog::tr("center field");
  default:
    return RosterManagerDialog::tr("right field");
  }
}
}  // namespace

RosterManagerDialog::RosterManagerDialog(QWidget* parent) : QDialog(parent)
{
  setWindowTitle(tr("Rosters"));
  setWindowFlags(windowFlags() & ~Qt::WindowContextHelpButtonHint);

  CreateWidgets();
  ConnectWidgets();
}

void RosterManagerDialog::CreateWidgets()
{
  auto* splitter = new QSplitter;
  splitter->addWidget(CreateListPane());
  splitter->addWidget(CreateEditorPane());
  splitter->setStretchFactor(1, 1);
  splitter->setChildrenCollapsible(false);

  auto* layout = new QVBoxLayout(this);
  layout->addWidget(splitter);
}

QWidget* RosterManagerDialog::CreateListPane()
{
  m_search = new QLineEdit;
  m_search->setPlaceholderText(tr("Search rosters..."));
  m_search->setClearButtonEnabled(true);
  m_list = new QListWidget;
  m_list->setMinimumWidth(200);
  m_new_button = new QPushButton(tr("New"));
  m_duplicate_button = new QPushButton(tr("Duplicate"));
  m_delete_button = new QPushButton(tr("Delete"));
  m_last_game_button = new QPushButton(tr("New From Last Game"));
  m_last_game_button->setToolTip(
      tr("Make a roster from either team in the last game played on this computer."));
  m_last_game_menu = new QMenu(this);
  m_last_game_button->setMenu(m_last_game_menu);
  m_open_folder_button = new QPushButton(tr("Open Rosters Folder"));
  m_refresh_button = new QPushButton(tr("Refresh"));
  m_test_game_button = new QPushButton(tr("Test Game..."));
  m_load_errors = new QLabel;
  m_load_errors->setTextFormat(Qt::PlainText);
  m_load_errors->setWordWrap(true);

  auto* buttons = new QHBoxLayout;
  buttons->addWidget(m_new_button);
  buttons->addWidget(m_duplicate_button);
  buttons->addWidget(m_delete_button);

  auto* folder_buttons = new QHBoxLayout;
  folder_buttons->addWidget(m_open_folder_button, 1);
  folder_buttons->addWidget(m_refresh_button);

  auto* pane = new QWidget;
  auto* layout = new QVBoxLayout(pane);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(m_search);
  layout->addWidget(m_list, 1);
  layout->addWidget(m_load_errors);
  layout->addLayout(buttons);
  layout->addWidget(m_last_game_button);
  layout->addLayout(folder_buttons);
  layout->addWidget(m_test_game_button);
  // For developers. Players start matches from Rio Config or a netplay lobby.
  m_test_game_button->setVisible(Config::IsDebuggingEnabled());
  return pane;
}

QWidget* RosterManagerDialog::CreateEditorPane()
{
  m_name = new QLineEdit;
  m_name->setMaxLength(MAX_NAME_LENGTH);
  m_logo = new QComboBox;
  m_logo->setToolTip(tr("The team logo. Auto leaves the choice to the game."));
  m_logo->addItem(tr("Auto"));
  for (const auto& [id, name] : MSBRoster::GetLogoNames())
    m_logo->addItem(QString::fromStdString(name), static_cast<uint>(id));

  auto* top = new QHBoxLayout;
  top->addWidget(new QLabel(tr("Name")));
  top->addWidget(m_name, 1);
  top->addWidget(new QLabel(tr("Logo")));
  top->addWidget(m_logo);

  m_table = new QTableWidget(static_cast<int>(MSBRoster::PLAYERS_PER_ROSTER), NUM_COLUMNS);
  m_table->setHorizontalHeaderLabels(
      {tr("Character"), tr("Position"), tr("Bats"), tr("Throws"), tr("Star"), tr("Captain")});
  m_table->setSelectionBehavior(QAbstractItemView::SelectRows);
  m_table->setSelectionMode(QAbstractItemView::SingleSelection);
  m_table->setEditTriggers(QAbstractItemView::NoEditTriggers);
  m_table->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
  m_table->horizontalHeader()->setSectionsClickable(false);
  m_table->verticalHeader()->setSectionResizeMode(QHeaderView::ResizeToContents);
  m_table->verticalHeader()->setSectionsMovable(true);
  m_table->verticalHeader()->setDefaultAlignment(Qt::AlignCenter);
  m_table->verticalHeader()->setToolTip(tr("Drag a number to change the batting order."));
  for (int i = 0; i < m_table->rowCount(); i++)
    CreateRow(i);
  m_table->resizeRowsToContents();
  m_table->resizeColumnsToContents();
  constexpr int COLUMN_PADDING = 12;
  for (int i = 0; i < NUM_COLUMNS; i++)
    m_table->setColumnWidth(i, m_table->columnWidth(i) + COLUMN_PADDING);
  m_table->horizontalHeader()->setSectionResizeMode(QHeaderView::Fixed);
  m_table->horizontalHeader()->setSectionResizeMode(COLUMN_CHARACTER, QHeaderView::Stretch);
  // Wide enough for the longest character name
  m_table->setMinimumWidth(m_table->horizontalHeader()->length() +
                           m_table->verticalHeader()->sizeHint().width() +
                           2 * m_table->frameWidth());
  m_table->setFixedHeight(m_table->verticalHeader()->length() +
                          m_table->horizontalHeader()->sizeHint().height() +
                          2 * m_table->frameWidth());

  m_up_button = new QPushButton(tr("Move Up"));
  m_down_button = new QPushButton(tr("Move Down"));
  auto* order = new QHBoxLayout;
  order->addWidget(new QLabel(tr("Players are in batting order.")));
  order->addStretch();
  order->addWidget(m_up_button);
  order->addWidget(m_down_button);

  m_no_captain = new QCheckBox(tr("No captain"));
  m_no_captain->setToolTip(tr("For Game Modes that let you draft a team without a captain."));
  m_logo_and_chemistry_label = new QLabel(tr("Use logo and chemistry of:"));
  m_logo_and_chemistry = new QComboBox;
  m_logo_and_chemistry->setPlaceholderText(tr("Choose a character"));
  for (const auto& [id, name] : MSBRoster::GetCharacterNames())
  {
    if (MSBRoster::CanBeCaptain(id))
      m_logo_and_chemistry->addItem(QString::fromStdString(name), static_cast<uint>(id));
  }
  m_logo_and_chemistry->model()->sort(0);
  m_logo_and_chemistry_label->setBuddy(m_logo_and_chemistry);
  for (QWidget* widget : std::initializer_list<QWidget*>{m_logo_and_chemistry_label,
                                                         m_logo_and_chemistry})
  {
    widget->setToolTip(tr("Only sets the team's logo and starting stars, like the character picked "
                          "on the captain screen. They aren't on the team or its captain."));
  }
  auto* no_captain = new QHBoxLayout;
  no_captain->addWidget(m_no_captain);
  no_captain->addStretch();
  no_captain->addWidget(m_logo_and_chemistry_label);
  no_captain->addWidget(m_logo_and_chemistry);

  m_diamond = new RosterDiamondWidget;

  m_fields = new QWidget;
  auto* fields_layout = new QVBoxLayout(m_fields);
  fields_layout->setContentsMargins(0, 0, 0, 0);
  fields_layout->addLayout(top);
  fields_layout->addWidget(m_table);
  fields_layout->addLayout(order);
  fields_layout->addLayout(no_captain);
  fields_layout->addWidget(m_diamond, 1);

  m_status = new QLabel;
  m_status->setTextFormat(Qt::PlainText);
  m_status->setWordWrap(true);
  // Room for two lines, so the window doesn't shift as the text changes
  m_status->setMinimumHeight(m_status->fontMetrics().lineSpacing() * 2);
  m_revert_button = new QPushButton(tr("Revert"));
  m_save_button = new QPushButton(tr("Save"));
  // Enter is for picking a character, so it shouldn't press a button too
  for (QPushButton* button :
       {m_new_button, m_duplicate_button, m_delete_button, m_last_game_button, m_open_folder_button,
        m_refresh_button, m_test_game_button, m_up_button, m_down_button, m_revert_button,
        m_save_button})
  {
    button->setAutoDefault(false);
  }

  auto* bottom = new QHBoxLayout;
  bottom->addWidget(m_status, 1);
  bottom->addWidget(m_revert_button);
  bottom->addWidget(m_save_button);

  m_editor = new QWidget;
  auto* layout = new QVBoxLayout(m_editor);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(m_fields, 1);
  layout->addLayout(bottom);
  return m_editor;
}

void RosterManagerDialog::CreateRow(int index)
{
  Row& row = m_rows[index];

  row.character = new QComboBox;
  row.character->setEditable(true);
  row.character->setInsertPolicy(QComboBox::NoInsert);
  row.character->lineEdit()->setPlaceholderText(tr("Choose a character"));
  for (const auto& [id, name] : MSBRoster::GetCharacterNames())
    row.character->addItem(QString::fromStdString(name), static_cast<uint>(id));
  row.character->model()->sort(0);
  row.character->completer()->setCompletionMode(QCompleter::PopupCompletion);
  row.character->completer()->setFilterMode(Qt::MatchContains);
  row.character->completer()->setCaseSensitivity(Qt::CaseInsensitive);

  row.position = new QComboBox;
  row.position->addItem(QStringLiteral("-"));
  for (const auto& [id, name] : MSBRoster::GetPositionNames())
    row.position->addItem(QString::fromStdString(name), static_cast<uint>(id));

  for (QComboBox** hand : {&row.bats, &row.throws})
  {
    *hand = new QComboBox;
    (*hand)->addItem(tr("Right"), 0u);
    (*hand)->addItem(tr("Left"), 1u);
  }

  row.star = new QCheckBox;
  row.star->setToolTip(tr("Start this player as a superstar"));
  row.captain = new QRadioButton;
  // Each button is alone in its cell, so SetCaptain keeps it to one captain
  row.captain->setAutoExclusive(false);

  m_table->setCellWidget(index, COLUMN_CHARACTER, row.character);
  m_table->setCellWidget(index, COLUMN_POSITION, row.position);
  m_table->setCellWidget(index, COLUMN_BATS, row.bats);
  m_table->setCellWidget(index, COLUMN_THROWS, row.throws);
  m_table->setCellWidget(index, COLUMN_STAR, Centered(row.star));
  m_table->setCellWidget(index, COLUMN_CAPTAIN, Centered(row.captain));

  for (QWidget* widget : std::initializer_list<QWidget*>{
           row.character, row.character->lineEdit(), row.position, row.bats, row.throws, row.star,
           row.captain})
  {
    widget->setProperty(ROW_PROPERTY, index);
    widget->installEventFilter(this);
  }
}

void RosterManagerDialog::ConnectWidgets()
{
  connect(m_search, &QLineEdit::textChanged, this, &RosterManagerDialog::FilterList);
  // Queued, because this can ask a question and the list is still handling the click
  connect(m_list, &QListWidget::currentItemChanged, this,
          &RosterManagerDialog::OnListSelectionChanged, Qt::QueuedConnection);
  connect(m_new_button, &QPushButton::clicked, this, &RosterManagerDialog::OnNew);
  connect(m_duplicate_button, &QPushButton::clicked, this, &RosterManagerDialog::OnDuplicate);
  connect(m_delete_button, &QPushButton::clicked, this, &RosterManagerDialog::OnDelete);
  connect(m_last_game_menu, &QMenu::aboutToShow, this, &RosterManagerDialog::UpdateLastGameMenu);
  connect(m_open_folder_button, &QPushButton::clicked, this, &RosterManagerDialog::OnOpenFolder);
  connect(m_refresh_button, &QPushButton::clicked, this, &RosterManagerDialog::OnRefresh);
  connect(m_test_game_button, &QPushButton::clicked, this, &RosterManagerDialog::OnTestGame);
  connect(&Settings::Instance(), &Settings::DebugModeToggled, m_test_game_button,
          &QPushButton::setVisible);
  connect(m_save_button, &QPushButton::clicked, this, &RosterManagerDialog::OnSave);
  connect(m_revert_button, &QPushButton::clicked, this, &RosterManagerDialog::OnRevert);

  connect(m_name, &QLineEdit::textEdited, this, [this](const QString& text) {
    m_roster.name = text.trimmed().toStdString();
    UpdateSummary();
  });
  connect(m_logo, &QComboBox::activated, this, [this] {
    m_roster.logo = CurrentValue(m_logo);
    UpdateSummary();
  });

  connect(m_no_captain, &QCheckBox::clicked, this, &RosterManagerDialog::SetNoCaptain);
  connect(m_logo_and_chemistry, &QComboBox::activated, this, [this] {
    m_roster.logo_and_chemistry_char_id = CurrentValue(m_logo_and_chemistry);
    UpdateSummary();
  });

  for (int i = 0; i < static_cast<int>(m_rows.size()); i++)
  {
    const Row& row = m_rows[i];
    connect(row.character, &QComboBox::activated, this,
            [this, i] { SetCharacter(i, CurrentValue(m_rows[i].character)); });
    connect(row.character->lineEdit(), &QLineEdit::editingFinished, this,
            [this, i] { OnCharacterEdited(i); });
    connect(row.position, &QComboBox::activated, this,
            [this, i] { SetPosition(i, CurrentValue(m_rows[i].position)); });
    connect(row.bats, &QComboBox::activated, this, [this, i] {
      m_roster.players[i].batting_hand = CurrentValue(m_rows[i].bats);
      UpdateSummary();
    });
    connect(row.throws, &QComboBox::activated, this, [this, i] {
      m_roster.players[i].fielding_hand = CurrentValue(m_rows[i].throws);
      UpdateSummary();
    });
    connect(row.star, &QCheckBox::clicked, this, [this, i](bool checked) {
      m_roster.players[i].superstar = checked;
      UpdateSummary();
    });
    connect(row.captain, &QRadioButton::clicked, this,
            [this, i](bool checked) { SetCaptain(i, checked); });
  }

  // The header moves its own row. Put that back and move the player instead, once the header has
  // finished with the mouse. The table has to hear about both moves to keep its rows in place.
  connect(m_table->verticalHeader(), &QHeaderView::sectionMoved, this,
          [this](int, int from, int to) {
            if (m_restoring_header)
              return;
            QTimer::singleShot(0, this, [this, from, to] {
              m_restoring_header = true;
              m_table->verticalHeader()->moveSection(to, from);
              m_restoring_header = false;
              MovePlayer(from, to);
            });
          });
  connect(m_up_button, &QPushButton::clicked, this,
          [this] { MovePlayer(m_table->currentRow(), m_table->currentRow() - 1); });
  connect(m_down_button, &QPushButton::clicked, this,
          [this] { MovePlayer(m_table->currentRow(), m_table->currentRow() + 1); });
  connect(m_table, &QTableWidget::currentCellChanged, this, [this](int row) {
    m_diamond->SetSelectedPlayer(row);
    m_up_button->setEnabled(row > 0);
    m_down_button->setEnabled(row >= 0 && row < m_table->rowCount() - 1);
  });
  connect(m_diamond, &RosterDiamondWidget::PlayerClicked, this, &RosterManagerDialog::SelectPlayer);
}

bool RosterManagerDialog::eventFilter(QObject* object, QEvent* event)
{
  const QVariant row = object->property(ROW_PROPERTY);
  if (row.isValid())
  {
    // Scrolling over the lineup shouldn't change it
    if (event->type() == QEvent::Wheel)
      return true;

    if (event->type() == QEvent::FocusIn)
    {
      SelectPlayer(row.toInt());
      // So that typing replaces the name that's there
      if (auto* line_edit = qobject_cast<QLineEdit*>(object))
        QTimer::singleShot(0, line_edit, &QLineEdit::selectAll);
    }
  }
  return QDialog::eventFilter(object, event);
}

void RosterManagerDialog::showEvent(QShowEvent* event)
{
  QDialog::showEvent(event);
  // Picks up files that were added or removed while the window was closed
  if (!event->spontaneous() && !HasUnsavedChanges())
    Reload(m_roster.path);
}

void RosterManagerDialog::reject()
{
  if (ConfirmLeave())
    QDialog::reject();
}

void RosterManagerDialog::Reload(const std::string& path)
{
  m_saved = MSBRoster::LoadAll();

  {
    const QSignalBlocker blocker(m_list);
    m_list->clear();
    for (const MSBRoster::Roster& roster : m_saved.rosters)
    {
      const QString name =
          roster.name.empty() ? tr("(No name)") : QString::fromStdString(roster.name);
      const bool incomplete = !roster.IsReadOnly() && !MSBRoster::GetProblems(roster).empty();
      auto* item = new QListWidgetItem(incomplete ? tr("%1 (incomplete)").arg(name) : name, m_list);
      item->setData(PATH_ROLE, QString::fromStdString(roster.path));
      item->setData(NAME_ROLE, name);
      if (incomplete)
      {
        QFont font = item->font();
        font.setItalic(true);
        item->setFont(font);
      }
    }
  }
  FilterList();

  QStringList errors;
  for (const MSBRoster::LoadError& error : m_saved.errors)
  {
    const QString file = QString::fromStdString(error.path).section(QLatin1Char('/'), -1);
    errors << QStringLiteral("%1: %2").arg(file, QString::fromStdString(error.reason));
  }
  m_load_errors->setVisible(!errors.empty());
  m_load_errors->setText(errors.size() == 1 ?
                             tr("Skipped a file that can't be read.") :
                             tr("Skipped %1 files that can't be read.").arg(errors.size()));
  m_load_errors->setToolTip(errors.join(QLatin1Char('\n')).toHtmlEscaped().replace(
      QLatin1Char('\n'), QStringLiteral("<br>")));

  const auto it = std::ranges::find(m_saved.rosters, path, &MSBRoster::Roster::path);
  if (it != m_saved.rosters.end())
    Open(*it);
  else if (!m_saved.rosters.empty())
    Open(m_saved.rosters.front());
  else
    Open({});

  emit RostersChanged();
}

void RosterManagerDialog::UpdateSavedRosters()
{
  if (HasUnsavedChanges())
    m_saved = MSBRoster::LoadAll();
  else
    Reload(m_roster.path);
}

void RosterManagerDialog::SelectInList(const std::string& path)
{
  const QSignalBlocker blocker(m_list);
  for (int i = 0; i < m_list->count(); i++)
  {
    if (m_list->item(i)->data(PATH_ROLE).toString().toStdString() == path)
    {
      m_list->setCurrentRow(i);
      return;
    }
  }
  m_list->setCurrentRow(-1);
}

void RosterManagerDialog::FilterList()
{
  const QString text = m_search->text().trimmed();
  for (int i = 0; i < m_list->count(); i++)
  {
    QListWidgetItem* item = m_list->item(i);
    item->setHidden(!item->data(NAME_ROLE).toString().contains(text, Qt::CaseInsensitive));
  }
}

void RosterManagerDialog::Open(const MSBRoster::Roster& roster)
{
  m_roster = roster;
  m_saved_json = MSBRoster::ToJson(m_roster);
  SelectInList(m_roster.path);
  m_table->setCurrentCell(-1, -1);
  m_diamond->SetSelectedPlayer(-1);
  m_up_button->setEnabled(false);
  m_down_button->setEnabled(false);
  m_name->setText(QString::fromStdString(m_roster.name));
  UpdateEditor();
}

void RosterManagerDialog::UpdateEditor()
{
  m_logo->setCurrentIndex(m_roster.logo ? m_logo->findData(static_cast<uint>(*m_roster.logo)) : 0);

  m_no_captain->setChecked(m_roster.no_captain);
  ShowValue(m_logo_and_chemistry, m_roster.logo_and_chemistry_char_id);
  m_logo_and_chemistry_label->setEnabled(m_roster.no_captain);
  m_logo_and_chemistry->setEnabled(m_roster.no_captain);

  for (size_t i = 0; i < m_rows.size(); i++)
  {
    const Row& row = m_rows[i];
    const MSBRoster::Player& player = m_roster.players[i];
    const bool has_character = player.char_id.has_value();

    ShowValue(row.character, player.char_id);
    row.character->lineEdit()->setCursorPosition(0);
    if (!has_character)
      row.character->clearEditText();
    row.position->setCurrentIndex(player.fielding_position ? *player.fielding_position + 1 : 0);
    ShowValue(row.bats, player.batting_hand);
    ShowValue(row.throws, player.fielding_hand);
    row.star->setChecked(player.superstar);
    row.captain->setChecked(player.captain);

    row.bats->setEnabled(has_character);
    row.throws->setEnabled(has_character);
    row.star->setEnabled(has_character);
    const bool can_captain = has_character && MSBRoster::CanBeCaptain(*player.char_id);
    row.captain->setEnabled(can_captain || player.captain);
    row.captain->setToolTip(!has_character || can_captain ?
                                QString{} :
                                tr("This character can't be a captain"));
  }

  UpdateSummary();
}

void RosterManagerDialog::UpdateSummary()
{
  const bool open = HasOpenRoster();
  const bool can_edit = open && !m_roster.IsReadOnly();
  const bool unsaved = HasUnsavedChanges();

  m_fields->setEnabled(can_edit);
  m_duplicate_button->setEnabled(can_edit);
  m_delete_button->setEnabled(open);
  m_save_button->setEnabled(can_edit && unsaved);
  m_revert_button->setEnabled(can_edit && unsaved);

  m_diamond->SetRoster(m_roster);

  if (!open)
    m_status->setText(tr("Press New to make your first roster."));
  else if (m_roster.IsReadOnly())
    m_status->setText(tr("This roster was made with a newer version of Project Rio. Update to edit it."));
  else
    m_status->setText(DescribeProblems());

  setWindowTitle(unsaved ? tr("Rosters (unsaved changes)") : tr("Rosters"));
}

QString RosterManagerDialog::DescribeProblems() const
{
  using MSBRoster::ProblemType;

  const std::vector<MSBRoster::Problem> problems = MSBRoster::GetProblems(m_roster);
  const auto empty_positions = std::ranges::count(problems, ProblemType::EmptyPosition,
                                                  &MSBRoster::Problem::type);
  // Naming each one stops being useful when most are empty
  constexpr int MAX_NAMED_POSITIONS = 4;

  bool counted_positions = false;
  QStringList missing;
  QStringList other;
  for (const MSBRoster::Problem& problem : problems)
  {
    switch (problem.type)
    {
    case ProblemType::NoName:
      missing << tr("a name");
      break;
    case ProblemType::MissingCharacters:
      missing << (problem.value == 1 ? tr("1 character") : tr("%1 characters").arg(problem.value));
      break;
    case ProblemType::EmptyPosition:
      if (empty_positions <= MAX_NAMED_POSITIONS)
        missing << PositionName(problem.value);
      else if (!counted_positions)
        missing << tr("%1 positions").arg(empty_positions);
      counted_positions = true;
      break;
    case ProblemType::MissingHands:
      missing << tr("a batting or throwing hand");
      break;
    case ProblemType::NoCaptain:
      missing << tr("a captain (or check No captain)");
      break;
    case ProblemType::NoLogoAndChemistryCharacter:
      missing << tr("a character for the logo and chemistry");
      break;
    case ProblemType::LogoAndChemistryCharacterOnTeam:
      other << tr("%1 is on the team, so choose someone else for the logo and chemistry, or make "
                  "them captain.")
                   .arg(QString::fromStdString(
                       MSBRoster::GetCharacterNames().at(static_cast<u8>(problem.value))));
      break;
    case ProblemType::DuplicatePosition:
      other << tr("More than one player is at %1.").arg(PositionName(problem.value));
      break;
    case ProblemType::CharacterCantCaptain:
      other << tr("%1 can't be a captain.")
                   .arg(QString::fromStdString(
                       MSBRoster::GetCharacterNames().at(static_cast<u8>(problem.value))));
      break;
    }
  }

  QStringList lines;
  if (!missing.empty())
    lines << tr("Missing: %1.").arg(missing.join(QStringLiteral(", ")));
  lines << other;
  if (problems.empty())
    lines << tr("This roster is complete.");
  if (MSBRoster::HasDuplicateCharacters(m_roster))
    lines << tr("Some game modes don't allow duplicate characters.");
  return lines.join(QLatin1Char(' '));
}

bool RosterManagerDialog::HasOpenRoster() const
{
  return !m_roster.path.empty();
}

bool RosterManagerDialog::HasUnsavedChanges() const
{
  return HasOpenRoster() && MSBRoster::ToJson(m_roster) != m_saved_json;
}

bool RosterManagerDialog::ConfirmLeave()
{
  if (!HasUnsavedChanges())
    return true;

  switch (AskUser(tr("Save your changes to this roster?"),
                  QMessageBox::Save | QMessageBox::Discard | QMessageBox::Cancel,
                  QMessageBox::Save))
  {
  case QMessageBox::Save:
    return OnSave();
  case QMessageBox::Discard:
    OnRevert();
    return true;
  default:
    return false;
  }
}

bool RosterManagerDialog::IsNameTaken(const QString& name, const std::string& except_path) const
{
  return std::ranges::any_of(m_saved.rosters, [&](const MSBRoster::Roster& roster) {
    return roster.path != except_path &&
           QString::fromStdString(roster.name).compare(name, Qt::CaseInsensitive) == 0;
  });
}

QString RosterManagerDialog::MakeUniqueName(const QString& name) const
{
  QString unique = name;
  for (int i = 2; IsNameTaken(unique, {}); i++)
  {
    const QString suffix = QStringLiteral(" (%1)").arg(i);
    unique = name.left(MAX_NAME_LENGTH - suffix.size()) + suffix;
  }
  return unique;
}

void RosterManagerDialog::OnListSelectionChanged()
{
  const QListWidgetItem* item = m_list->currentItem();
  if (!item)
    return;
  const std::string path = item->data(PATH_ROLE).toString().toStdString();
  if (path == m_roster.path)
    return;

  if (ConfirmLeave())
    Reload(path);
  else
    SelectInList(m_roster.path);
}

void RosterManagerDialog::SaveNew(MSBRoster::Roster roster)
{
  roster.id.clear();
  roster.path.clear();
  if (!MSBRoster::Save(&roster))
  {
    ShowError(tr("The roster couldn't be saved. Check that Project Rio can write to its user "
                 "folder and that the disk isn't full."));
    return;
  }

  // Otherwise the new roster could be hidden
  m_search->clear();
  Reload(roster.path);
  m_name->setFocus();
  m_name->selectAll();
}

void RosterManagerDialog::OnOpenFolder()
{
  const std::string path = File::GetUserPath(D_ROSTERS_IDX);
  File::CreateFullPath(path);
  QDesktopServices::openUrl(QUrl::fromLocalFile(QString::fromStdString(path)));
}

void RosterManagerDialog::OnRefresh()
{
  if (ConfirmLeave())
    Reload(m_roster.path);
}

void RosterManagerDialog::OnTestGame()
{
  if (!ConfirmLeave())
    return;

  if (std::ranges::none_of(m_saved.rosters, [](const MSBRoster::Roster& roster) {
        return !roster.IsReadOnly() && MSBRoster::GetProblems(roster).empty();
      }))
  {
    ShowError(tr("A test game needs a complete roster."));
    return;
  }

  NewMatchDialog dialog(this);
  const bool start = dialog.exec() == QDialog::Accepted;
  // A lineup can be saved to its roster there
  UpdateSavedRosters();
  if (start)
    emit StartMatch(dialog.GetMatch());
}

void RosterManagerDialog::OnNew()
{
  if (!ConfirmLeave())
    return;
  MSBRoster::Roster roster;
  roster.name = MakeUniqueName(tr("New roster")).toStdString();
  SaveNew(std::move(roster));
}

void RosterManagerDialog::UpdateLastGameMenu()
{
  m_last_game_menu->clear();

  std::string json;
  std::optional<std::array<MSBRoster::GameTeam, 2>> teams;
  if (File::ReadFileToString(File::GetUserPath(D_HUDFILES_IDX) + "hud.json", json))
    teams = MSBRoster::TeamsFromHud(json);
  if (!teams)
  {
    m_last_game_menu->addAction(tr("No game found"))->setEnabled(false);
    return;
  }

  for (size_t i = 0; i < teams->size(); i++)
  {
    const MSBRoster::GameTeam& team = (*teams)[i];
    const QString side = i == 0 ? tr("Away") : tr("Home");
    const QString player = QString::fromStdString(team.player).trimmed();
    const QString name = player.isEmpty() ? tr("%1 team").arg(side) : tr("%1's team").arg(player);

    QString label = QStringLiteral("%1: %2").arg(side, player.isEmpty() ? tr("(No name)") : player);
    const auto captain = std::ranges::find(team.roster.players, true, &MSBRoster::Player::captain);
    if (captain != team.roster.players.end())
    {
      label += QStringLiteral(" (%1)").arg(
          QString::fromStdString(MSBRoster::GetCharacterNames().at(*captain->char_id)));
    }
    else if (team.roster.no_captain)
    {
      label += QStringLiteral(" (%1)").arg(tr("No captain"));
    }
    // A single & would mark a shortcut key
    label.replace(QLatin1Char('&'), QStringLiteral("&&"));
    connect(m_last_game_menu->addAction(label), &QAction::triggered, this,
            [this, team, name] { OnNewFromLastGame(team, name); });
  }
}

void RosterManagerDialog::OnNewFromLastGame(const MSBRoster::GameTeam& team, const QString& name)
{
  if (!ConfirmLeave())
    return;
  MSBRoster::Roster roster = team.roster;
  roster.name = MakeUniqueName(name.left(MAX_NAME_LENGTH)).toStdString();
  SaveNew(std::move(roster));
}

void RosterManagerDialog::OnDuplicate()
{
  if (!ConfirmLeave())
    return;
  MSBRoster::Roster roster = m_roster;
  roster.name = MakeUniqueName(QString::fromStdString(roster.name)).toStdString();
  SaveNew(std::move(roster));
}

void RosterManagerDialog::OnDelete()
{
  const QString name =
      m_roster.name.empty() ? tr("this roster") : QString::fromStdString(m_roster.name);
  if (AskUser(tr("Delete %1? This can't be undone.").arg(name),
              QMessageBox::Yes | QMessageBox::No, QMessageBox::No) != QMessageBox::Yes)
  {
    return;
  }

  if (!MSBRoster::Delete(m_roster))
  {
    ShowError(tr("The roster couldn't be deleted."));
    return;
  }
  Reload({});
}

bool RosterManagerDialog::OnSave()
{
  const QString name = QString::fromStdString(m_roster.name);
  if (!name.isEmpty() && IsNameTaken(name, m_roster.path))
  {
    ShowError(tr("Another roster is already called %1. Choose a different name.").arg(name));
    m_name->setFocus();
    m_name->selectAll();
    return false;
  }

  if (!MSBRoster::Save(&m_roster))
  {
    ShowError(tr("The roster couldn't be saved. Check that Project Rio can write to its user "
                 "folder and that the disk isn't full."));
    return false;
  }

  const int row = m_table->currentRow();
  Reload(m_roster.path);
  SelectPlayer(row);
  return true;
}

void RosterManagerDialog::OnRevert()
{
  const auto it = std::ranges::find(m_saved.rosters, m_roster.path, &MSBRoster::Roster::path);
  if (it != m_saved.rosters.end())
    Open(*it);
}

void RosterManagerDialog::OnCharacterEdited(int index)
{
  QComboBox* combo = m_rows[index].character;
  const QString text = combo->currentText().trimmed();
  if (text.isEmpty())
  {
    SetCharacter(index, std::nullopt);
    return;
  }

  // Anything that isn't a character's name goes back to what was there
  const int item = combo->findText(text, Qt::MatchFixedString);
  if (item >= 0)
    SetCharacter(index, static_cast<u8>(combo->itemData(item).toUInt()));
  else
    UpdateEditor();
}

void RosterManagerDialog::SetCharacter(int index, std::optional<u8> char_id)
{
  MSBRoster::Player& player = m_roster.players[index];
  if (player.char_id != char_id)
  {
    player.char_id = char_id;
    if (char_id)
    {
      player.batting_hand = MSBRoster::GetDefaultBattingHand(*char_id);
      player.fielding_hand = MSBRoster::GetDefaultFieldingHand(*char_id);
    }
    else
    {
      player.batting_hand.reset();
      player.fielding_hand.reset();
      player.superstar = false;
    }
    if (!char_id || !MSBRoster::CanBeCaptain(*char_id))
      player.captain = false;
  }
  UpdateEditor();
}

void RosterManagerDialog::SetPosition(int index, std::optional<u8> position)
{
  MSBRoster::SetPosition(&m_roster, index, position);
  UpdateEditor();
}

void RosterManagerDialog::SetCaptain(int index, bool captain)
{
  for (MSBRoster::Player& player : m_roster.players)
    player.captain = false;
  m_roster.players[index].captain = captain;
  if (captain)
  {
    m_roster.no_captain = false;
    m_roster.logo_and_chemistry_char_id.reset();
  }
  UpdateEditor();
}

void RosterManagerDialog::SetNoCaptain(bool no_captain)
{
  m_roster.no_captain = no_captain;
  m_roster.logo_and_chemistry_char_id.reset();
  if (no_captain)
  {
    for (MSBRoster::Player& player : m_roster.players)
      player.captain = false;
  }
  UpdateEditor();
}

void RosterManagerDialog::MovePlayer(int from, int to)
{
  if (!MSBRoster::MovePlayer(&m_roster, from, to))
    return;
  UpdateEditor();
  SelectPlayer(to);
}

void RosterManagerDialog::SelectPlayer(int index)
{
  if (index >= 0 && index != m_table->currentRow())
    m_table->setCurrentCell(index, COLUMN_CHARACTER, QItemSelectionModel::ClearAndSelect |
                                                         QItemSelectionModel::Rows);
}

int RosterManagerDialog::AskUser(const QString& text, int buttons, int default_button)
{
  // Roster names can come from other people, so they're never read as HTML
  ModalMessageBox box(this);
  box.setTextFormat(Qt::PlainText);
  box.setIcon(QMessageBox::Question);
  box.setWindowTitle(tr("Rosters"));
  box.setText(text);
  box.setStandardButtons(QMessageBox::StandardButtons(buttons));
  box.setDefaultButton(static_cast<QMessageBox::StandardButton>(default_button));
  return box.exec();
}

void RosterManagerDialog::ShowError(const QString& text)
{
  ModalMessageBox box(this);
  box.setTextFormat(Qt::PlainText);
  box.setIcon(QMessageBox::Warning);
  box.setWindowTitle(tr("Rosters"));
  box.setText(text);
  box.exec();
}
