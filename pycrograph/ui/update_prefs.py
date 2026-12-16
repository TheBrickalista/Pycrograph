# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

# SHARED-CORE candidate (from PysternBlot: pysternblot/ui/update_prefs.py)

"""
The update-check choice, in QSettings (per user and machine, organisation and
application set in app.py), not in the workspace's preferences.json: it is
about this installation, not about a workspace that may be shared or moved.

``updates/prompted``: the first-launch question was answered (any answer,
closing the box included). ``updates/check_enabled``: check GitHub at
startup. Both default to False, so nothing is checked until the user says yes.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings

KEY_PROMPTED = "updates/prompted"
KEY_ENABLED = "updates/check_enabled"


def _settings() -> QSettings:
    return QSettings()


def has_been_prompted() -> bool:
    return bool(_settings().value(KEY_PROMPTED, False, type=bool))


def set_prompted(value: bool = True) -> None:
    _settings().setValue(KEY_PROMPTED, bool(value))


def update_check_enabled() -> bool:
    return bool(_settings().value(KEY_ENABLED, False, type=bool))


def set_update_check_enabled(value: bool) -> None:
    _settings().setValue(KEY_ENABLED, bool(value))
