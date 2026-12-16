# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import QApplication, QMessageBox

from .paths import default_workspace   # Qt-free, also used by the Pyblication plugin
from .storage import Workspace
from .ui.main_window import MainWindow


LAUNCH_DIALOG_TITLE = "Opened from Pyblication"


def run(argv: list[str] | None = None, project_id: Optional[str] = None,
        export_to: Optional[str] = None, figure_id: Optional[str] = None,
        send_error: Optional[str] = None, **live) -> int:
    """Start the app. With project_id (--project, from the Pyblication
    plugin) that project is opened instead of the most recent one; with
    export_to and figure_id (--export-to, --figure) Keep this version is
    offered; send_error says why those options were ignored. live: the
    live-link options main.check_live_options returns (preview_to, link,
    canvas, launch_error, canvas_error).

    Once the event loop runs, the opt-in update check: asked at first
    launch, then run if enabled (never for a window already closed)."""
    app = QApplication.instance() or QApplication(argv or [])
    app.setOrganizationName("IRCAN")
    app.setApplicationName("Pycrograph")
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from .selfcheck import icon_path
    if icon_path().is_file():
        app.setWindowIcon(QIcon(str(icon_path())))
    ws = Workspace(default_workspace())
    ws.ensure()
    win = MainWindow(ws, auto_open=not project_id)
    win.show()
    apply_launch_options(win, project_id, export_to, figure_id, send_error, **live)
    QTimer.singleShot(0, win, lambda: win.isVisible() and win.maybe_prompt_and_check_updates())
    return app.exec()


def apply_launch_options(win: MainWindow, project_id: Optional[str] = None,
                         export_to: Optional[str] = None, figure_id: Optional[str] = None,
                         send_error: Optional[str] = None, *,
                         preview_to: Optional[str] = None, link: Optional[str] = None,
                         canvas=None, launch_error: Optional[str] = None,
                         canvas_error: Optional[str] = None) -> None:
    """--project opens the project. Valid --export-to / --figure add Keep
    this version, enabled only while that project is open (so it stays
    disabled if it was not found). Options that were ignored are explained
    once, in one dialog. Then, in this order: the --canvas request (asked
    once if the figure is not laid out as requested; one that could not be
    applied goes to the status bar), and the live link (--preview-to and
    --link: socket server and first preview), so the first preview already
    shows an accepted canvas."""
    if project_id:
        win.open_project_by_id(project_id)
    linked = bool(project_id and export_to and figure_id)
    if linked:
        win.enable_keep(project_id, figure_id, export_to)
    errors = [e for e in ((None if linked else send_error), launch_error) if e]
    if errors:
        QMessageBox.warning(win, LAUNCH_DIALOG_TITLE, "\n\n".join(errors))
    if not linked:
        return
    if canvas_error:
        win.note_canvas_request_error(canvas_error)
    elif canvas is not None:
        win.offer_requested_canvas(canvas)
    if preview_to and link:
        win.start_live_link(preview_to, link)
