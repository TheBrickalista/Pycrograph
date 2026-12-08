# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
Drag handles on the panel's edges (Figures tab, on screen only).

# SHARED-CORE candidate (from PysternBlot: pysternblot/ui/panel_handle.py)

A handle sits at the middle of the panel's right edge (width) or bottom
edge (height, only when the height is fixed). It is a grip of constant
screen size, whatever the zoom. While it is dragged only the panel outline
and a size tag follow the mouse, in SNAP_MM steps (nothing is laid out
again on every move); on release on_commit(axis, mm) is called once, and
only if the size changed. The Figures tab applies it as one logged gesture
(FigureEditor.set_page). Scene unit = 1 mm, the panel's top-left at (0, 0).
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsRectItem, QGraphicsSimpleTextItem

SNAP_MM = 0.5
MIN_MM, MAX_MM = 10.0, 2000.0              # as the Page setup dialog
WIDTH = "width"
HEIGHT = "height"
_GRIP_LONG, _GRIP_SHORT = 28.0, 8.0          # device pixels
ACCENT = QColor("#2563eb")


def snap_mm(value_mm: float) -> float:
    """value_mm to the nearest SNAP_MM step, within the size limits."""
    snapped = round(float(value_mm) / SNAP_MM) * SNAP_MM
    return min(max(snapped, MIN_MM), MAX_MM)


class PanelEdgeHandle(QGraphicsRectItem):
    def __init__(self, axis: str, outline: QGraphicsRectItem, *, size_mm: float,
                 fit_height: bool, on_commit: Callable[[str, float], None]):
        """axis: WIDTH (right edge) or HEIGHT (bottom edge). outline: the
        panel outline item, resized while dragging. size_mm: the current
        width / height. fit_height: the height follows the content (the size
        tag then says it updates on release)."""
        if axis == WIDTH:
            grip = QRectF(-_GRIP_SHORT / 2, -_GRIP_LONG / 2, _GRIP_SHORT, _GRIP_LONG)
        else:
            grip = QRectF(-_GRIP_LONG / 2, -_GRIP_SHORT / 2, _GRIP_LONG, _GRIP_SHORT)
        super().__init__(grip)
        self.axis = axis
        self._outline = outline
        self._start_mm = float(size_mm)
        self._value_mm = float(size_mm)
        self._fit_height = fit_height
        self._on_commit = on_commit
        self._dragging = False
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        self.setBrush(QBrush(ACCENT))
        self.setPen(QPen(Qt.white, 1))
        self.setCursor(Qt.SizeHorCursor if axis == WIDTH else Qt.SizeVerCursor)
        self.setToolTip("Drag to resize the panel (0.5 mm steps)")
        self._tag: Optional[QGraphicsSimpleTextItem] = None
        self._place()

    @property
    def value_mm(self) -> float:
        return self._value_mm

    def _place(self) -> None:
        r = self._outline.rect()
        if self.axis == WIDTH:
            self.setPos(r.right(), r.center().y())
        else:
            self.setPos(r.center().x(), r.bottom())

    def tag_text(self) -> str:
        text = f"{self._value_mm:g} mm"
        if self.axis == WIDTH and self._fit_height:
            text += " · height on release"
        return text

    # ------------------------------------------------------------ dragging
    def begin_drag(self) -> None:
        self._dragging = True
        if self._tag is None and self.scene() is not None:
            self._tag = QGraphicsSimpleTextItem()
            self._tag.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
            self._tag.setBrush(QBrush(ACCENT))
            self._tag.setZValue(self.zValue() + 1)
            self._tag.setAcceptedMouseButtons(Qt.NoButton)
            self.scene().addItem(self._tag)
        self._update_tag()

    def drag_to(self, scene_pos: QPointF) -> None:
        """Follow the mouse: the edge at scene_pos (the panel's top-left is
        the scene origin), snapped; outline and tag only."""
        coord = scene_pos.x() if self.axis == WIDTH else scene_pos.y()
        self._value_mm = snap_mm(coord)
        r = QRectF(self._outline.rect())
        if self.axis == WIDTH:
            r.setWidth(self._value_mm)
        else:
            r.setHeight(self._value_mm)
        self._outline.setRect(r)
        self._place()
        self._update_tag()

    def finish_drag(self) -> None:
        """End the drag: on_commit once, if the size changed."""
        self._dragging = False
        if self._tag is not None and self._tag.scene() is not None:
            self._tag.scene().removeItem(self._tag)
        self._tag = None
        if abs(self._value_mm - self._start_mm) > 1e-9:
            self._on_commit(self.axis, self._value_mm)

    def _update_tag(self) -> None:
        if self._tag is None:
            return
        self._tag.setText(self.tag_text())
        offset = QPointF(10, -6) if self.axis == WIDTH else QPointF(18, -6)
        self._tag.setPos(self.pos())
        self._tag.setTransform(self._tag.transform().fromTranslate(offset.x(), offset.y()))

    # ------------------------------------------------------------- events
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.begin_drag()
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if self._dragging:
            self.drag_to(event.scenePos())
            event.accept()

    def mouseReleaseEvent(self, event):
        if self._dragging and event.button() == Qt.LeftButton:
            self.finish_drag()
            event.accept()
