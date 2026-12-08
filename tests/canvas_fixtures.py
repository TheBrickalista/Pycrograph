# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""A real window (offscreen) on a temporary workspace with synthetic images
and a fit figure: the canvas, fit, scale, exact-size and records tests."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from pycrograph.storage import create_dataset


def app_instance():
    return QApplication.instance() or QApplication([])


def window_with_figure(workspace, image_paths):
    """(window, image ids, panels): one project, one dataset, the images
    added to a new figure (fit, Nature double column)."""
    from pycrograph.ui.main_window import MainWindow
    w = MainWindow(workspace, auto_open=False)
    w.show()
    p = workspace.create_project("Canvas")
    w.open_project_by_id(p.project.id)
    ds = create_dataset(w.project, "Cells")
    ids = w.import_images(ds.id, [str(x) for x in image_paths])
    assert w.hashq.wait(30000)
    app_instance().processEvents()
    panels = w.add_to_figure(ids)
    return w, ids, panels


# ------------------------------------------------------------------ mouse
def mouse(view, kind, pos, button=None, buttons=None, modifiers=None):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    vp = view.viewport()
    ev = QMouseEvent(kind, QPointF(pos), QPointF(vp.mapToGlobal(pos)),
                     Qt.LeftButton if button is None else button,
                     Qt.LeftButton if buttons is None else buttons,
                     Qt.NoModifier if modifiers is None else modifiers)
    QApplication.sendEvent(vp, ev)


def drag(view, start_scene, end_scene, button=None):
    from PySide6.QtCore import QEvent, Qt
    button = Qt.LeftButton if button is None else button
    a, b = view.mapFromScene(start_scene), view.mapFromScene(end_scene)
    mouse(view, QEvent.MouseButtonPress, a, button, button)
    for i in range(1, 6):
        mouse(view, QEvent.MouseMove, a + (b - a) * (i / 5), Qt.NoButton, button)
    mouse(view, QEvent.MouseButtonRelease, b, button, Qt.NoButton)
    QApplication.processEvents()
