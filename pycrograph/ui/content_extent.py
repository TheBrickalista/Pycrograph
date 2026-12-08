# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
What a figure draws, measured with Qt (canvas.Extents).

The content is laid out by the same code as the screen and the export
(FigureScene.populate + panel_overlays.build_overlays), so a fit height,
the off-page check and "scale content to panel width" see exactly what
Qt draws: stacked labels, long vertical labels, left / right stacks taller
than their panel, a label or scale bar wider than its panel. Text items
are measured by their layout box (line height, descent included).

- `scene_extents(scene)`: from a scene already built (the canvas, an export);
- `measure(project, figure)`: builds an offscreen scene without images;
- `label_overlaps(...)`: outside labels drawn over another panel.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF

from ..canvas import Extents
from ..models import Figure, Project
from .figure_canvas import FigureScene, PanelItem, page_offset_mm
from .panel_overlays import KIND_CLIP, KIND_KEY, KIND_LABEL
from .scene_builder import ensure_qt_app, overlay_builder


def _panel_rect(item: PanelItem) -> QRectF:
    return QRectF(item.pos(), item.rect().size())


def _drawn_children(item: PanelItem):
    """Overlay items drawn unclipped (the clip container's children, shapes
    and inset rectangles, never leave the panel)."""
    for child in item.childItems():
        if child.data(KIND_KEY) not in (None, KIND_CLIP) and child.isVisible():
            yield child


def scene_extents(scene: FigureScene) -> Extents:
    out: Extents = {}
    fig = scene.figure
    if fig is None:
        return out
    for item in scene.panel_items():
        r = _panel_rect(item)
        for child in _drawn_children(item):
            r = r.united(child.sceneBoundingRect())
        off = page_offset_mm(fig, item.page)
        out[item.panel_id] = (r.left(), r.top() - off, r.right(), r.bottom() - off)
    return out


def offscreen_scene(project: Project, figure: Figure) -> FigureScene:
    """The figure's panels and overlays, without images or editor items."""
    ensure_qt_app()
    scene = FigureScene()
    scene.decorations = False
    scene.editor = False
    scene.overlay_builder = overlay_builder(project, lambda: figure)
    scene.populate(figure, None)
    return scene


def measure(project: Project, figure: Figure) -> Extents:
    if not figure.panels:
        return {}
    return scene_extents(offscreen_scene(project, figure))


def label_overlaps(project: Project, figure: Figure,
                   scene: Optional[FigureScene] = None) -> list[tuple[str, str]]:
    """(panel id, other panel id) for each label of a panel drawn over
    another panel of the same page (outside labels after a scale, say)."""
    scene = scene or offscreen_scene(project, figure)
    items = scene.panel_items()
    out: list[tuple[str, str]] = []
    for item in items:
        own = _panel_rect(item)
        for child in item.childItems():
            if child.data(KIND_KEY) != KIND_LABEL:
                continue
            lr = child.sceneBoundingRect()
            if own.contains(lr):
                continue
            for other in items:
                if other is item or other.page != item.page:
                    continue
                hit = lr.intersected(_panel_rect(other))
                if hit.width() > 1e-3 and hit.height() > 1e-3:
                    out.append((item.panel_id, other.panel_id))
    return list(dict.fromkeys(out))
