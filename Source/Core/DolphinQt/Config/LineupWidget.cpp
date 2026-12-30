// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/LineupWidget.h"

#include <algorithm>
#include <optional>
#include <vector>

#include <QCheckBox>
#include <QComboBox>
#include <QEvent>
#include <QFont>
#include <QFontMetrics>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QLabel>
#include <QPushButton>
#include <QTableWidget>
#include <QTimer>
#include <QVBoxLayout>

#include "DolphinQt/QtUtils/ModalMessageBox.h"

namespace
{
enum Column
{
  COLUMN_CHARACTER,
  COLUMN_POSITION,
  COLUMN_BATS,
  COLUMN_THROWS,
  COLUMN_SUPERSTAR,
  NUM_COLUMNS
};

QString CharacterName(const MSBRoster::Player& player)
{
  return player.char_id ?
             QString::fromStdString(MSBRoster::GetCharacterNames().at(*player.char_id)) :
             QString{};
}

// Bold, so that the captain stands out from names that end in a color, like Dry Bones(G)
QString CaptainText(const QString& name)
{
  return LineupWidget::tr("%1 (Captain)").arg(name);
}

QFont CaptainFont(QFont font)
{
  font.setBold(true);
  return font;
}

void Flip(std::optional<u8>& hand)
{
  hand = hand == 1 ? 0 : 1;
}

std::vector<std::optional<u8>> SortedCharacters(const MSBRoster::Roster& roster)
{
  std::vector<std::optional<u8>> characters;
  for (const MSBRoster::Player& player : roster.players)
    characters.push_back(player.char_id);
  std::ranges::sort(characters);
  return characters;
}
}  // namespace

LineupWidget::LineupWidget(QWidget* parent) : QWidget(parent)
{
  m_facing = new QLabel;
  m_facing->setTextFormat(Qt::PlainText);

  m_table = new QTableWidget(static_cast<int>(MSBRoster::PLAYERS_PER_ROSTER), NUM_COLUMNS, this);
  m_table->setHorizontalHeaderLabels(
      {tr("Character"), tr("Pos"), tr("B"), tr("T"), QStringLiteral("\u2605")});
  m_table->horizontalHeaderItem(COLUMN_POSITION)->setToolTip(tr("Position"));
  m_table->horizontalHeaderItem(COLUMN_BATS)->setToolTip(tr("Bats"));
  m_table->horizontalHeaderItem(COLUMN_THROWS)->setToolTip(tr("Throws"));
  m_table->horizontalHeaderItem(COLUMN_SUPERSTAR)->setToolTip(tr("Superstar"));
  m_table->setSelectionBehavior(QAbstractItemView::SelectRows);
  m_table->setSelectionMode(QAbstractItemView::SingleSelection);
  m_table->setEditTriggers(QAbstractItemView::NoEditTriggers);
  m_table->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
  m_table->horizontalHeader()->setSectionsClickable(false);
  m_table->verticalHeader()->setSectionsMovable(true);
  m_table->verticalHeader()->setDefaultAlignment(Qt::AlignCenter);
  m_table->verticalHeader()->setToolTip(tr("Drag a number to change the batting order."));
  for (int i = 0; i < m_table->rowCount(); i++)
  {
    for (int column = 0; column < NUM_COLUMNS; column++)
    {
      auto* item = new QTableWidgetItem;
      if (column >= COLUMN_BATS)
        item->setTextAlignment(Qt::AlignCenter);
      m_table->setItem(i, column, item);
    }
    CreateRow(i);
  }
  m_table->resizeRowsToContents();
  // Rows stay as tall when they aren't editable
  m_table->verticalHeader()->setDefaultSectionSize(m_table->rowHeight(0));
  m_table->verticalHeader()->setSectionResizeMode(QHeaderView::Fixed);
  m_table->resizeColumnsToContents();
  // Room for one letter. A button asks for more than it needs.
  for (const int column : {COLUMN_BATS, COLUMN_THROWS, COLUMN_SUPERSTAR})
    m_table->setColumnWidth(column, m_table->fontMetrics().horizontalAdvance(QLatin1Char('W')) + 24);
  m_table->horizontalHeader()->setSectionResizeMode(QHeaderView::Fixed);
  m_table->horizontalHeader()->setSectionResizeMode(COLUMN_CHARACTER, QHeaderView::Stretch);

  // Wide enough for the longest character name, and for any captain
  const QFontMetrics captain_metrics(CaptainFont(m_table->font()));
  int name_width = 0;
  for (const auto& [id, name] : MSBRoster::GetCharacterNames())
  {
    const QString text = QString::fromStdString(name);
    name_width = std::max(name_width, m_table->fontMetrics().horizontalAdvance(text));
    if (MSBRoster::CanBeCaptain(id))
      name_width = std::max(name_width, captain_metrics.horizontalAdvance(CaptainText(text)));
  }
  constexpr int CELL_PADDING = 12;
  m_table->setMinimumWidth(name_width + CELL_PADDING + m_table->columnWidth(COLUMN_POSITION) +
                           m_table->columnWidth(COLUMN_BATS) +
                           m_table->columnWidth(COLUMN_THROWS) +
                           m_table->columnWidth(COLUMN_SUPERSTAR) +
                           m_table->verticalHeader()->sizeHint().width() +
                           2 * m_table->frameWidth());
  m_table->setFixedHeight(m_table->verticalHeader()->length() +
                          m_table->horizontalHeader()->sizeHint().height() +
                          2 * m_table->frameWidth());

  m_up_button = new QPushButton(tr("Move Up"));
  m_down_button = new QPushButton(tr("Move Down"));
  m_reset_button = new QPushButton(tr("Reset"));
  m_reset_button->setToolTip(tr("Go back to the saved roster"));
  m_save_button = new QPushButton(tr("Save Roster"));
  m_save_button->setToolTip(
      tr("Your changes only affect matches started from here, unless you save them."));

  auto* buttons = new QHBoxLayout;
  for (QPushButton* button : {m_up_button, m_down_button, m_reset_button, m_save_button})
  {
    button->setAutoDefault(false);
    buttons->addWidget(button);
  }
  // The longest text
  buttons->setStretchFactor(m_save_button, 1);

  m_no_captain = new QLabel;
  m_no_captain->setTextFormat(Qt::PlainText);

  auto* layout = new QVBoxLayout(this);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(m_facing);
  layout->addWidget(m_table);
  layout->addLayout(buttons);
  layout->addWidget(m_no_captain);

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
  connect(m_reset_button, &QPushButton::clicked, this, [this] {
    m_roster = m_saved;
    OnEdited();
  });
  connect(m_save_button, &QPushButton::clicked, this, &LineupWidget::OnSave);
  connect(m_table, &QTableWidget::currentCellChanged, this, &LineupWidget::Update);

  Update();
}

void LineupWidget::CreateRow(int index)
{
  Row& row = m_rows[index];

  row.position = new QComboBox;
  for (const auto& [id, name] : MSBRoster::GetPositionNames())
    row.position->addItem(QString::fromStdString(name), static_cast<uint>(id));
  // Scrolling over the lineup shouldn't change it
  row.position->installEventFilter(this);

  row.bats = new QPushButton;
  row.throws = new QPushButton;
  for (QPushButton* hand : {row.bats, row.throws})
  {
    hand->setAutoDefault(false);
    hand->setToolTip(tr("Click to switch hands"));
    // The dark style makes buttons wider than these columns, which pushes the letter off center
    hand->setStyleSheet(QStringLiteral("min-width: 0px;"));
  }

  row.superstar = new QCheckBox;
  row.superstar->setToolTip(tr("Start this player as a superstar"));
  auto* superstar_cell = new QWidget;
  auto* superstar_layout = new QHBoxLayout(superstar_cell);
  superstar_layout->setContentsMargins(0, 0, 0, 0);
  superstar_layout->addWidget(row.superstar, 0, Qt::AlignCenter);

  m_table->setCellWidget(index, COLUMN_POSITION, row.position);
  m_table->setCellWidget(index, COLUMN_BATS, row.bats);
  m_table->setCellWidget(index, COLUMN_THROWS, row.throws);
  m_table->setCellWidget(index, COLUMN_SUPERSTAR, superstar_cell);

  connect(row.position, &QComboBox::activated, this, [this, index](int position) {
    MSBRoster::SetPosition(&m_roster, index, static_cast<u8>(position));
    OnEdited();
  });
  connect(row.bats, &QPushButton::clicked, this, [this, index] {
    Flip(m_roster.players[index].batting_hand);
    OnEdited();
  });
  connect(row.throws, &QPushButton::clicked, this, [this, index] {
    Flip(m_roster.players[index].fielding_hand);
    OnEdited();
  });
  connect(row.superstar, &QCheckBox::toggled, this, [this, index](bool superstar) {
    // Update() sets this too
    if (m_roster.players[index].superstar == superstar)
      return;
    m_roster.players[index].superstar = superstar;
    OnEdited();
  });
}

void LineupWidget::RemoveRow(int index)
{
  for (const int column : {COLUMN_POSITION, COLUMN_BATS, COLUMN_THROWS, COLUMN_SUPERSTAR})
    m_table->removeCellWidget(index, column);
  m_rows[index] = {};
}

void LineupWidget::SetEditable(bool editable)
{
  if (m_editable == editable)
    return;
  m_editable = editable;

  for (int i = 0; i < m_table->rowCount(); i++)
  {
    if (editable)
      CreateRow(i);
    else
      RemoveRow(i);
  }
  m_table->verticalHeader()->setSectionsMovable(editable);
  m_table->verticalHeader()->setToolTip(
      editable ? tr("Drag a number to change the batting order.") : QString{});
  for (QPushButton* button : {m_up_button, m_down_button, m_reset_button, m_save_button})
    button->setVisible(editable);
  Update();
}

bool LineupWidget::eventFilter(QObject* object, QEvent* event)
{
  if (event->type() == QEvent::Wheel)
  {
    // Ignored so that the window around it scrolls instead
    event->ignore();
    return true;
  }
  return QWidget::eventFilter(object, event);
}

void LineupWidget::SetSavedRoster(const MSBRoster::Roster& roster)
{
  m_saved = roster;
  m_roster = roster;
  m_table->setCurrentCell(-1, -1);
  Update();
}

void LineupWidget::CopyFrom(const LineupWidget& other)
{
  m_saved = other.m_saved;
  m_roster = other.m_roster;
  m_table->setCurrentCell(-1, -1);
  Update();
}

void LineupWidget::UpdateSavedRoster(const MSBRoster::Roster& roster)
{
  if (!HasChanges() || SortedCharacters(roster) != SortedCharacters(m_saved))
  {
    SetSavedRoster(roster);
    return;
  }

  // Only the lineup can be changed here, so everything else comes from the file
  MSBRoster::Roster changed = roster;
  changed.players = m_roster.players;
  m_saved = roster;
  m_roster = std::move(changed);
  Update();
}

void LineupWidget::SetOpponent(const MSBRoster::Roster& opponent)
{
  const auto pitcher =
      std::ranges::find(opponent.players, std::optional<u8>{0}, &MSBRoster::Player::fielding_position);
  if (pitcher == opponent.players.end())
  {
    m_facing->clear();
    return;
  }
  m_facing->setText((pitcher->fielding_hand == 1 ? tr("Facing %1, who throws left") :
                                                   tr("Facing %1, who throws right"))
                        .arg(CharacterName(*pitcher)));
}

bool LineupWidget::HasRoster() const
{
  return m_roster.players[0].char_id.has_value();
}

bool LineupWidget::HasChanges() const
{
  return MSBRoster::ToJson(m_roster) != MSBRoster::ToJson(m_saved);
}

void LineupWidget::Update()
{
  const bool has_roster = HasRoster();
  const bool has_changes = has_roster && HasChanges();

  for (size_t i = 0; i < m_rows.size(); i++)
  {
    const Row& row = m_rows[i];
    const MSBRoster::Player& player = m_roster.players[i];

    QTableWidgetItem* name = m_table->item(static_cast<int>(i), COLUMN_CHARACTER);
    name->setText(player.captain ? CaptainText(CharacterName(player)) : CharacterName(player));
    name->setFont(player.captain ? CaptainFont(m_table->font()) : m_table->font());

    // Text for a lineup that can only be looked at. The controls cover these cells otherwise.
    const auto set_text = [&](Column column, const QString& text) {
      m_table->item(static_cast<int>(i), column)->setText(m_editable ? QString{} : text);
    };
    const auto hand_name = [&](std::optional<u8> hand) {
      return !hand ? QString{} : *hand == 1 ? tr("L") : tr("R");
    };
    set_text(COLUMN_POSITION, player.fielding_position ?
                                  QString::fromStdString(MSBRoster::GetPositionNames().at(
                                      *player.fielding_position)) :
                                  QString{});
    set_text(COLUMN_BATS, hand_name(player.batting_hand));
    set_text(COLUMN_THROWS, hand_name(player.fielding_hand));
    set_text(COLUMN_SUPERSTAR, player.superstar ? QStringLiteral("\u2605") : QString{});
    if (!m_editable)
      continue;

    row.position->setCurrentIndex(player.fielding_position ? *player.fielding_position : -1);
    row.bats->setText(hand_name(player.batting_hand));
    row.throws->setText(hand_name(player.fielding_hand));
    row.superstar->setChecked(player.superstar);
    row.superstar->setAccessibleName(tr("%1 is a superstar").arg(CharacterName(player)));
    row.bats->setAccessibleName(tr("%1 bats").arg(CharacterName(player)));
    row.throws->setAccessibleName(tr("%1 throws").arg(CharacterName(player)));
    row.bats->setAccessibleDescription(player.batting_hand == 1 ? tr("Left") : tr("Right"));
    row.throws->setAccessibleDescription(player.fielding_hand == 1 ? tr("Left") : tr("Right"));
  }

  m_no_captain->setVisible(m_roster.no_captain);
  if (m_roster.no_captain && m_roster.logo_and_chemistry_char_id)
  {
    m_no_captain->setText(tr("No captain. Logo and chemistry: %1")
                              .arg(QString::fromStdString(MSBRoster::GetCharacterNames().at(
                                  *m_roster.logo_and_chemistry_char_id))));
  }

  const int current = m_table->currentRow();
  m_table->setEnabled(has_roster);
  m_up_button->setEnabled(has_roster && current > 0);
  m_down_button->setEnabled(has_roster && current >= 0 && current < m_table->rowCount() - 1);
  m_reset_button->setEnabled(has_changes);
  m_save_button->setEnabled(has_changes);
}

void LineupWidget::OnEdited()
{
  Update();
  emit Changed();
}

void LineupWidget::MovePlayer(int from, int to)
{
  // The header reports a drag late, when this may have changed
  if (!m_editable || !MSBRoster::MovePlayer(&m_roster, from, to))
    return;
  m_table->selectRow(to);
  OnEdited();
}

void LineupWidget::OnSave()
{
  MSBRoster::Roster roster = m_roster;
  if (!MSBRoster::Save(&roster))
  {
    ModalMessageBox::warning(this, tr("Rosters"),
                             tr("The roster couldn't be saved. Check that Project Rio can write to "
                                "its user folder and that the disk isn't full."));
    return;
  }
  m_saved = roster;
  m_roster = roster;
  Update();
  emit RosterSaved();
}
