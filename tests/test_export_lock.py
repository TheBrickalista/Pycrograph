# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""The edit lock around exports: checked before an export starts and again
right before its files are replaced (nothing written that the log could not
record), the "written but not recorded" notice when the save fails, and the
same check before an archive is written."""

from __future__ import annotations

import json
import os
import socket

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from pycrograph import export as X  # noqa: E402
from pycrograph import paths, project_lock  # noqa: E402
from pycrograph.models import PanelLabel  # noqa: E402
from pycrograph.storage import create_dataset  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialogs(monkeypatch):
    shown: list[tuple[str, str, str]] = []

    def recorder(kind):
        def _show(_parent, title, text, *a, **k):
            shown.append((kind, title, text))
            return QMessageBox.Ok
        return _show
    for kind in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, kind, staticmethod(recorder(kind)))
    return shown


@pytest.fixture
def setup(app, workspace, mm_tiff, stk_tc, tmp_path, monkeypatch):
    from pycrograph.ui.main_window import MainWindow
    monkeypatch.setenv(paths.WORKSPACE_ENV, str(workspace.root))
    w = MainWindow(workspace, auto_open=False)
    w.show()
    p = workspace.create_project("Locked")
    w.open_project_by_id(p.project.id)
    ds = create_dataset(w.project, "A")
    ids = w.import_images(ds.id, [str(mm_tiff), str(stk_tc)])
    assert w.hashq.wait(30000)
    app.processEvents()
    w.add_to_figure(ids)
    out = tmp_path / "out"
    out.mkdir()
    yield w, out
    w.close()


def take_lock_elsewhere(w) -> None:
    """Another window chose "Open anyway": the lock file is no longer ours."""
    d = w.ws.project_dir(w.project.project.id)
    info = project_lock.LockInfo(host=socket.gethostname(), pid=os.getppid(), app="Pycrograph",
                                 app_version="9.9.9", created_utc="2026-01-01T00:00:00+00:00",
                                 executable="/other/python", token="other-token")
    project_lock.lock_path(d).write_text(json.dumps(project_lock.asdict(info)), encoding="utf-8")


def state(w):
    return (len(w.project.operation_log),
            w.ws.project_json(w.project.project.id).read_bytes())


def test_lock_lost_before_the_export_writes_nothing(setup, dialogs):
    w, out = setup
    take_lock_elsewhere(w)
    before = state(w)
    assert w.figures_tab.export_figure(out / "f.pdf", X.ExportSettings("pdf"),
                                       confirm=lambda i: True) is None
    assert list(out.iterdir()) == []
    assert state(w) == before and w._is_read_only()
    assert [d[:2] for d in dialogs] == [("warning", "Project opened elsewhere")]
    assert "nothing was exported" in dialogs[0][2]


def test_lock_lost_during_the_export_installs_nothing(setup, dialogs, monkeypatch):
    """Taken over while the files were being written: the check right before
    the replace refuses; no file in place, no log entry, no leftovers."""
    w, out = setup
    real = X._install

    def install(pairs, before_replace=None):
        take_lock_elsewhere(w)
        return real(pairs, before_replace)

    monkeypatch.setattr(X, "_install", install)
    n = len(w.project.operation_log)
    assert w.figures_tab.export_figure(out / "f.pdf", X.ExportSettings("pdf"),
                                       confirm=lambda i: True) is None
    assert list(out.iterdir()) == []
    assert all(e.operation != "export.figure" for e in w.project.operation_log[n:])
    assert w._is_read_only()
    assert [d[:2] for d in dialogs] == [("warning", "Export refused")]
    assert "took over" in dialogs[0][2]


def test_a_failed_save_says_written_but_not_recorded(setup, dialogs, monkeypatch):
    w, out = setup
    statuses = []
    w.figures_tab.status_message.connect(statuses.append)
    calls = []
    monkeypatch.setattr(w.figures_tab, "_save_project", lambda: calls.append(1) or False)
    result = w.figures_tab.export_figure(out / "f.pdf", X.ExportSettings("pdf"),
                                         confirm=lambda i: True)
    assert result is not None and (out / "f.pdf").exists()
    assert calls
    assert [d[:2] for d in dialogs] == [("warning", "Export not recorded")]
    assert "was written, but the project could not be saved" in dialogs[0][2]
    assert statuses[-1] == "f.pdf written but not recorded (project not saved)"


def test_save_returns_whether_it_saved(setup, dialogs):
    w, _out = setup
    assert w.save() is True
    take_lock_elsewhere(w)
    assert w.save() is False


def test_archive_checks_the_lock_first(setup, dialogs, tmp_path):
    w, _out = setup
    take_lock_elsewhere(w)
    before = state(w)
    target = tmp_path / "a.pcarchive"
    assert w.export_archive(target) is None
    assert not target.exists() and state(w) == before
    assert [d[:2] for d in dialogs] == [("warning", "Project opened elsewhere")]


def test_refits_are_skipped_read_only(setup, dialogs):
    w, _out = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    fig.panels[0].labels.append(PanelLabel(text="below", position="bottom"))
    tab.is_read_only = lambda: True
    n = len(w.project.operation_log)
    assert tab.refit_figures(None, "re-fitted: test") == 0
    assert len(w.project.operation_log) == n
