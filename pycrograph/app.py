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


def run(argv: list[str] | None = None, project_id: Optional[str] = None,
        export_to: Optional[str] = None, figure_id: Optional[str] = None,
        send_error: Optional[str] = None) -> int:
    """Start the app. With project_id (--project, from the Pyblication
    plugin) that project is opened instead of the most recent one; with
    export_to and figure_id (--export-to, --figure) Send to Pyblication is
    offered; send_error says why those options were ignored."""
    app = QApplication.instance() or QApplication(argv or [])
    app.setOrganizationName("IRCAN")
    app.setApplicationName("Pycrograph")
    from PySide6.QtGui import QIcon
    from .selfcheck import icon_path
    if icon_path().is_file():
        app.setWindowIcon(QIcon(str(icon_path())))
    ws = Workspace(default_workspace())
    ws.ensure()
    win = MainWindow(ws, auto_open=not project_id)
    win.show()
    apply_launch_options(win, project_id, export_to, figure_id, send_error)
    return app.exec()


def apply_launch_options(win: MainWindow, project_id: Optional[str] = None,
                         export_to: Optional[str] = None, figure_id: Optional[str] = None,
                         send_error: Optional[str] = None) -> None:
    """--project opens the project. Valid --export-to / --figure add Send to
    Pyblication, enabled only while that project and figure are open (so it
    stays disabled if either was not found); invalid ones are explained once."""
    if project_id:
        win.open_project_by_id(project_id)
    if project_id and export_to and figure_id:
        win.enable_send_to_pyblication(project_id, figure_id, export_to)
    elif send_error:
        QMessageBox.warning(win, "Send to Pyblication", send_error)
