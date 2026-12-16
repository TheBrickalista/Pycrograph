# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

# SHARED-CORE candidate (from PysternBlot: pysternblot/ui/main_window.py,
# _show_update_banner / _show_update_failure_banner / _failure_details)

"""
The update check's banners (shown at the top of the Home tab by
HomeTab.set_banner) and its failure dialog.

Banner text is drawn in a fixed dark colour on a light background, so it
stays readable with a dark palette. Text from GitHub's reply (the version and
tag, already checked by update_check.parse_version) is shown as plain text,
never rich text. "Release notes" opens RELEASES_PAGE_URL, a constant: nothing
from the reply is ever opened.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget

from ..update_check import RELEASES_PAGE_URL, CheckResult, describe_failure

TEXT_COLOUR = "#1f2937"              # dark, whatever the palette
UPDATE_STYLE = ("QFrame#updateBanner { background: #fff8e1; border: 1px solid #f0c36d; "
                f"border-radius: 6px; }} QLabel {{ color: {TEXT_COLOUR}; border: none; }}")
FAILURE_STYLE = ("QFrame#updateBanner { background: #f3f4f6; border: 1px solid #d1d5db; "
                 f"border-radius: 6px; }} QLabel {{ color: {TEXT_COLOUR}; border: none; }}")


def open_release_notes() -> None:
    """The Releases page in the user's browser: always the constant."""
    QDesktopServices.openUrl(QUrl(RELEASES_PAGE_URL))


def update_message(result: CheckResult) -> str:
    return (f"Update available: Pycrograph {result.latest} (you have {result.current}). "
            f"{result.instruction}")


def failure_details(result: CheckResult) -> str:
    lines = [f"Category: {result.category}"]
    if result.status_code is not None:
        lines.append(f"HTTP status: {result.status_code}")
    if result.detail:
        lines.append(f"Error: {result.detail}")
    return "\n".join(lines)


def show_failure_dialog(parent: QWidget, result: CheckResult,
                        title: str = "Update check failed") -> None:
    box = QMessageBox(QMessageBox.Warning, title, describe_failure(result), QMessageBox.Ok, parent)
    box.setDetailedText(failure_details(result))
    box.exec()


def _banner(style: str, text: str) -> tuple[QFrame, QHBoxLayout]:
    banner = QFrame()
    banner.setObjectName("updateBanner")
    banner.setStyleSheet(style)
    row = QHBoxLayout(banner)
    row.setContentsMargins(12, 8, 12, 8)
    msg = QLabel(text)
    msg.setObjectName("updateMessage")
    msg.setTextFormat(Qt.PlainText)
    msg.setWordWrap(True)
    msg.setTextInteractionFlags(Qt.TextSelectableByMouse)   # copy the pip / git command
    row.addWidget(msg, 1)
    return banner, row


def _button(row: QHBoxLayout, text: str, slot: Callable[[], None]) -> QPushButton:
    btn = QPushButton(text)
    btn.clicked.connect(lambda _checked=False: slot())
    row.addWidget(btn)
    return btn


def update_banner(result: CheckResult, dismiss: Callable[[], None]) -> QFrame:
    """Update available: message and instruction, Release notes, Dismiss."""
    banner, row = _banner(UPDATE_STYLE, update_message(result))
    banner.release_notes_btn = _button(row, "Release notes", open_release_notes)
    banner.dismiss_btn = _button(row, "Dismiss", dismiss)
    return banner


def failure_banner(result: CheckResult, dismiss: Callable[[], None]) -> QFrame:
    """A startup check that failed for a reason that will not fix itself."""
    banner, row = _banner(FAILURE_STYLE, describe_failure(result))
    banner.details_btn = _button(row, "Details", lambda: show_failure_dialog(
        banner.window(), result, "Update check details"))
    banner.dismiss_btn = _button(row, "Dismiss", dismiss)
    return banner
