# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

# SHARED-CORE candidate (from PysternBlot: pysternblot/ui/update_worker.py)

"""
Runs update_check.check_for_update off the GUI thread. The result arrives
through ``signals.finished`` (queued to the GUI thread): a CheckResult, or
None only if the check was disabled.

The caller keeps the worker referenced until it reports, and the pool must
not delete it (setAutoDelete(False) here): otherwise Python may drop the
signals object while the thread still runs and the result never arrives.
A crash inside the check is reported as a failure (category "unexpected"),
never as "up to date".
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from ..update_check import (
    CATEGORY_UNEXPECTED, DEFAULT_TIMEOUT, OUTCOME_CHECK_FAILED, CheckResult, check_for_update,
)

_log = logging.getLogger("pycrograph.update")


class _UpdateSignals(QObject):
    finished = Signal(object)        # CheckResult | None (None only if disabled)


class UpdateCheckWorker(QRunnable):
    def __init__(self, enabled: bool, timeout: float = DEFAULT_TIMEOUT):
        super().__init__()
        self.setAutoDelete(False)
        self.enabled = enabled
        self.timeout = timeout
        self.signals = _UpdateSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = check_for_update(self.enabled, self.timeout)
        except Exception as exc:     # a bug in the check: report it, never "up to date"
            _log.exception("Update check crashed")
            result = CheckResult(outcome=OUTCOME_CHECK_FAILED, category=CATEGORY_UNEXPECTED,
                                 detail=f"{type(exc).__name__}: {exc}")
        self.signals.finished.emit(result)
