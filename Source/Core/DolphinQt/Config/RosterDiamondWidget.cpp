// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinQt/Config/RosterDiamondWidget.h"

#include <algorithm>
#include <array>
#include <cmath>

#include <QFontMetricsF>
#include <QMouseEvent>
#include <QPainter>
#include <QPainterPath>
#include <QtMath>

#include "Core/MSB_Roster.h"

namespace
{
// Where each position's marker is centered, as a fraction of the field. In the order of
// MSBRoster::Player::fielding_position.
constexpr std::array<QPointF, MSBRoster::NUM_POSITIONS> POSITION_CENTERS = {{
    {0.50, 0.64},  // P
    {0.50, 0.92},  // C
    {0.84, 0.62},  // 1B
    {0.66, 0.42},  // 2B
    {0.16, 0.62},  // 3B
    {0.34, 0.42},  // SS
    {0.18, 0.22},  // LF
    {0.50, 0.12},  // CF
    {0.82, 0.22},  // RF
}};

constexpr double FIELD_ASPECT = 1.6;

const QColor GRASS(0x4B, 0x8B, 0x4F);
const QColor INFIELD_GRASS(0x5A, 0x9C, 0x5D);
const QColor DIRT(0xB9, 0x8A, 0x5E);
const QColor CHALK(0xF4, 0xF1, 0xEA);
const QColor MARKER(0x1F, 0x29, 0x33);
const QColor SELECTED(0xFF, 0xC8, 0x3D);
}  // namespace

RosterDiamondWidget::RosterDiamondWidget(QWidget* parent) : QWidget(parent)
{
  setMinimumSize(400, 250);
  setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
  SetRoster({});
}

QSize RosterDiamondWidget::sizeHint() const
{
  return {512, 320};
}

void RosterDiamondWidget::SetRoster(const MSBRoster::Roster& roster)
{
  m_markers.clear();
  for (int position = 0; position < MSBRoster::NUM_POSITIONS; position++)
  {
    int stack = 0;
    for (size_t i = 0; i < roster.players.size(); i++)
    {
      const MSBRoster::Player& player = roster.players[i];
      if (player.fielding_position != position)
        continue;

      QString name;
      if (player.char_id)
        name = QString::fromStdString(MSBRoster::GetCharacterNames().at(*player.char_id));
      m_markers.push_back({position, static_cast<int>(i), stack++, name});
    }
    if (stack == 0)
      m_markers.push_back({position, -1, 0, QString{}});
  }
  update();
}

void RosterDiamondWidget::SetSelectedPlayer(int index)
{
  m_selected_player = index;
  update();
}

QRectF RosterDiamondWidget::FieldRect() const
{
  QSizeF size(FIELD_ASPECT, 1.0);
  size.scale(this->size(), Qt::KeepAspectRatio);
  QRectF field(QPointF(0, 0), size);
  field.moveCenter(QRectF(rect()).center());
  return field;
}

QRectF RosterDiamondWidget::MarkerRect(const Marker& marker) const
{
  const QRectF field = FieldRect();
  const QPointF& center = POSITION_CENTERS[marker.position];
  QRectF rect(0, 0, field.width() * 0.25, field.height() * 0.125);
  rect.moveCenter(field.topLeft() +
                  QPointF(center.x() * field.width(), center.y() * field.height()));
  // Upward from the catcher, so the marker stays on the field.
  const double direction = center.y() > 0.8 ? -1.0 : 1.0;
  rect.translate(0, direction * marker.stack * rect.height() * 0.8);
  return rect;
}

void RosterDiamondWidget::paintEvent(QPaintEvent*)
{
  QPainter painter(this);
  painter.setRenderHint(QPainter::Antialiasing);

  const QRectF field = FieldRect();
  const double unit = field.height();
  const QPointF home(field.center().x(), field.top() + 0.90 * unit);
  const auto from_home = [&](double x, double y) { return home + QPointF(x * unit, -y * unit); };
  const auto circle = [](const QPointF& center, double radius) {
    return QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2);
  };

  painter.setClipRect(field);

  constexpr double BASE = 0.27;
  constexpr double OUTFIELD_DEPTH = 0.89;
  constexpr double DIRT_DEPTH = 0.68;

  // The outfield and the infield dirt curve around the mound rather than home, as on a real field.
  // This is how far across and up each one meets the foul lines, which are at 45 degrees.
  const auto foul_corner = [](double depth) {
    const double radius = depth - BASE;
    return (BASE + std::sqrt(2 * radius * radius - BASE * BASE)) / 2;
  };
  const auto fill_fair = [&](double depth, const QColor& color) {
    const double corner = foul_corner(depth);
    const double angle = qRadiansToDegrees(std::atan2(corner - BASE, corner));
    QPainterPath path(home);
    path.arcTo(circle(from_home(0, BASE), (depth - BASE) * unit), angle, 180 - 2 * angle);
    path.closeSubpath();
    painter.fillPath(path, color);
  };
  fill_fair(OUTFIELD_DEPTH, GRASS);
  fill_fair(DIRT_DEPTH, DIRT);

  const QPointF first = from_home(BASE, BASE);
  const QPointF second = from_home(0, BASE * 2);
  const QPointF third = from_home(-BASE, BASE);

  // The infield grass, with dirt left along the baselines
  constexpr double GRASS_SIZE = BASE - 0.05;
  painter.setPen(Qt::NoPen);
  painter.setBrush(INFIELD_GRASS);
  painter.drawPolygon(QPolygonF({from_home(0, BASE - GRASS_SIZE), from_home(GRASS_SIZE, BASE),
                                 from_home(0, BASE + GRASS_SIZE), from_home(-GRASS_SIZE, BASE)}));

  painter.setPen(QPen(CHALK, 0.006 * unit));
  const double corner = foul_corner(OUTFIELD_DEPTH);
  painter.drawLine(home, from_home(corner, corner));
  painter.drawLine(home, from_home(-corner, corner));

  painter.setPen(Qt::NoPen);
  painter.setBrush(DIRT);
  painter.drawEllipse(home, 0.07 * unit, 0.07 * unit);
  painter.drawEllipse(from_home(0, BASE), 0.05 * unit, 0.05 * unit);

  painter.setBrush(CHALK);
  for (const QPointF& base : {home, first, second, third})
  {
    const double size = 0.018 * unit;
    painter.drawPolygon(QPolygonF({base + QPointF(0, -size), base + QPointF(size, 0),
                                   base + QPointF(0, size), base + QPointF(-size, 0)}));
  }

  painter.setClipping(false);

  QFont label_font = font();
  label_font.setPixelSize(std::max(9, static_cast<int>(unit * 0.036)));
  QFont name_font = font();
  name_font.setPixelSize(std::max(10, static_cast<int>(unit * 0.045)));
  name_font.setBold(true);

  for (const Marker& marker : m_markers)
  {
    const QRectF rect = MarkerRect(marker);
    const bool empty = marker.player < 0;
    const bool selected = !empty && marker.player == m_selected_player;

    QColor background = MARKER;
    background.setAlphaF(empty ? 0.45f : 0.92f);
    painter.setBrush(background);
    if (selected)
      painter.setPen(QPen(SELECTED, 0.010 * unit));
    else
      painter.setPen(QPen(CHALK, 0.004 * unit, empty ? Qt::DashLine : Qt::SolidLine));
    painter.drawRoundedRect(rect, rect.height() * 0.2, rect.height() * 0.2);

    const QString position =
        QString::fromStdString(MSBRoster::GetPositionNames().at(marker.position));
    painter.setPen(CHALK);
    if (empty)
    {
      painter.setFont(name_font);
      painter.drawText(rect, Qt::AlignCenter, position);
      continue;
    }

    const double margin = rect.width() * 0.04;
    const QRectF text_rect = rect.adjusted(margin, 0, -margin, 0);
    const double split = rect.height() * 0.42;
    painter.setFont(label_font);
    painter.drawText(QRectF(text_rect.topLeft(), QSizeF(text_rect.width(), split)),
                     Qt::AlignHCenter | Qt::AlignBottom, position);

    const QString name = marker.name.isEmpty() ? tr("No character") : marker.name;
    const QString text = QStringLiteral("%1. %2").arg(marker.player + 1).arg(name);
    painter.setFont(name_font);
    painter.drawText(QRectF(text_rect.left(), text_rect.top() + split, text_rect.width(),
                            rect.height() - split),
                     Qt::AlignCenter,
                     QFontMetricsF(name_font).elidedText(text, Qt::ElideRight, text_rect.width()));
  }
}

void RosterDiamondWidget::mousePressEvent(QMouseEvent* event)
{
  if (event->button() != Qt::LeftButton)
    return;

  // Last drawn is on top
  const auto marker = std::find_if(m_markers.rbegin(), m_markers.rend(), [&](const Marker& m) {
    return m.player >= 0 && MarkerRect(m).contains(event->position());
  });
  if (marker != m_markers.rend())
    emit PlayerClicked(marker->player);
}
