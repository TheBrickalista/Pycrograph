# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""The live link's socket (--link NAME): ping, status, keep and their
replies, events (closing, read_only), one client at a time, reconnect, the
name in use, a stale socket, and Keep this version on the link (only the
consistency dialog, never blocking; a lost lock replies read_only). The
contract: PysternBlot's docs/live-link-protocol.md."""

from __future__ import annotations

import json
import sys

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtNetwork import QLocalServer  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from live_helpers import (  # noqa: E402
    Client, answer_consistency, build_window, go_live, link_name, pump, settle,
)
from pycrograph import __version__, plugin  # noqa: E402
from pycrograph import export as X  # noqa: E402
from pycrograph import canvas as CV  # noqa: E402
from pycrograph.storage import ProjectFormatError, sha256_file  # noqa: E402
from test_export_lock import take_lock_elsewhere  # noqa: E402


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
def live(app, workspace, mm_tiff, stk_tc, tmp_path, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff, stk_tc], monkeypatch)
    link, export_to, preview_to = go_live(w, fig, tmp_path)
    clients: list[Client] = []

    def connect() -> Client:
        c = Client(link.name, wait_attached=lambda: link.client is not None)
        link.timer.stop()
        clients.append(c)
        return c
    yield w, fig, link, export_to, connect
    for c in clients:
        c.close()
    if w.live_link is not None:
        w.close()


def keep(w, client: Client, accept: bool = True) -> dict:
    """Send keep; answer the consistency dialog if one opens; the reply."""
    rid = client.send("keep")
    tab = w.figures_tab
    pump(lambda: tab.keep_question is not None
         or any(m.get("id") == rid for m in client.messages), 30, "keep")
    if tab.keep_question is not None:
        answer_consistency(w, accept)
    return client.reply(rid, 30)


# ================================================================= basics
def test_ping_and_status(live, dialogs):
    w, fig, link, export_to, connect = live
    c = connect()
    assert c.request("ping") == {"v": 1, "id": 1, "ok": True}
    s = c.request("status")
    assert s["ok"] is True and s["id"] == 2
    assert {k: s[k] for k in ("app", "version", "protocol", "project_id", "project_open",
                              "project_name", "read_only", "export_to", "preview_to",
                              "keeping", "figure_id", "figure_name", "last_kept")} == {
        "app": "Pycrograph", "version": __version__, "protocol": 1,
        "project_id": w.project.project.id, "project_open": True, "project_name": "Exp",
        "read_only": False, "export_to": str(export_to), "preview_to": str(link.preview_to),
        "keeping": False, "figure_id": fig.id, "figure_name": fig.name, "last_kept": None}
    assert s["canvas"] == CV.page_record(fig) and s["panel"] == CV.panel_record(fig)
    assert "canvas_request" not in s and dialogs == []


def test_status_reports_the_figure_even_when_another_is_displayed(live):
    w, fig, _link, _export_to, connect = live
    other = w.figures_tab.new_figure("Other")
    w.figures_tab.select_figure(other.id)
    s = connect().request("status")
    assert s["figure_id"] == fig.id and s["panel"] == CV.panel_record(fig)


def test_status_measures_the_fit_height_without_storing_it(live):
    w, fig, _link, _export_to, connect = live
    assert fig.page.fits
    measured = fig.page.height_mm
    fig.page.height_mm = measured + 40                 # stale stored height
    log = len(w.project.operation_log)
    s = connect().request("status")
    assert s["panel"]["height_mode"] == "fit" and s["panel"]["height_mm"] is None
    assert s["panel"]["computed_height_mm"] == pytest.approx(measured, abs=0.01)
    assert fig.page.height_mm == measured + 40 and len(w.project.operation_log) == log


@pytest.mark.parametrize(("line", "detail"), [
    (b"hello\n", "not a JSON object in UTF-8"),
    (b'{"v":1,"cmd":"ping"}\n', "id must be an integer"),
    (b'{"v":2,"id":7,"cmd":"ping"}\n', "unsupported protocol version 2 (supported: 1)"),
    (b'{"v":1,"id":8,"cmd":"open"}\n', "unknown command 'open'"),
])
def test_invalid_requests_get_an_error_and_the_link_stays(live, line, detail):
    *_, connect = live
    c = connect()
    c.write(line)
    m = c.wait_for(lambda m: m.get("ok") is False)
    assert m["reason"] == "error" and m["detail"] == detail
    assert c.request("ping")["ok"] is True


def test_a_line_too_long_is_refused_and_disconnected(live):
    _w, _fig, link, _e, connect = live
    c = connect()
    c.write(b"x" * (64 * 1024 + 10))
    m = c.wait_for(lambda m: m.get("ok") is False)
    assert m["id"] is None and "longer than 65536 bytes" in m["detail"]
    pump(lambda: not c.connected, what="disconnect")
    c2 = connect()                                        # the name still works
    assert c2.request("ping")["ok"] is True


def test_one_client_at_a_time_then_reconnect(live):
    w, _fig, link, _e, connect = live
    first = connect()
    second = Client(link.name)
    m = second.wait_for(lambda m: True)
    assert m == {"v": 1, "id": None, "ok": False, "reason": "busy",
                 "detail": "Another client is connected to this live link."}
    pump(lambda: not second.connected, what="second client closed")
    assert first.request("ping")["ok"] is True
    first.close()
    pump(lambda: link.client is None, what="first client gone")
    assert not link.preview_active
    assert "disconnected" in w.statusBar().currentMessage()
    again = connect()
    assert again.request("ping")["ok"] is True and link.preview_active


def test_closing_event_when_the_window_closes(live):
    w, _fig, link, _e, connect = live
    c = connect()
    w.close()
    pump(lambda: "closing" in c.events(), what="closing event")
    pump(lambda: not c.connected, what="disconnect after closing")
    assert w.live_link is None


def test_read_only_event(live):
    w, _fig, _link, _e, connect = live
    c = connect()
    w._set_read_only(w.project.project.id, True)
    pump(lambda: "read_only" in c.events(), what="read_only event")
    assert c.request("status")["read_only"] is True


def test_a_client_connecting_to_a_read_only_window_is_told(live):
    w, *_rest, connect = live
    w._set_read_only(w.project.project.id, True)
    c = connect()
    pump(lambda: "read_only" in c.events(), what="read_only event on connect")


# ============================================================== the name
def test_a_name_in_use_is_left_alone(app, workspace, mm_tiff, tmp_path, monkeypatch, capsys):
    w, fig = build_window(app, workspace, [mm_tiff], monkeypatch)
    name = link_name()
    other = QLocalServer()
    assert other.listen(name)
    try:
        w.enable_keep(w.project.project.id, fig.id, tmp_path / "cells.pdf")
        w.start_live_link(str(tmp_path / "preview.pdf"), name)
        link = w.live_link
        link.timer.stop()
        assert not link.listening
        assert "is in use by another program" in w.statusBar().currentMessage()
        assert "is in use by another program" in capsys.readouterr().err
        assert link.write_preview() and (tmp_path / "preview.pdf").is_file()   # still works
        assert other.isListening()
    finally:
        other.close()
        w.close()


@pytest.mark.skipif(sys.platform == "win32", reason="a stale socket file is a Unix thing")
def test_a_stale_socket_is_replaced(app, workspace, mm_tiff, tmp_path, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff], monkeypatch)
    name = link_name()
    stale = QLocalServer()
    assert stale.listen(name)
    path = stale.fullServerName()
    # A crash: the socket file stays, nobody accepts on it.
    import os
    import socket
    stale.close()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(path)
    s.close()
    assert os.path.exists(path)
    try:
        w.enable_keep(w.project.project.id, fig.id, tmp_path / "cells.pdf")
        w.start_live_link(str(tmp_path / "preview.pdf"), name)
        link = w.live_link
        link.timer.stop()
        assert link.listening
        c = Client(name, wait_attached=lambda: link.client is not None)
        assert c.request("ping")["ok"] is True
        c.close()
    finally:
        w.close()


# ================================================================== keep
def test_keep_on_the_link(live, dialogs):
    w, fig, link, export_to, connect = live
    c = connect()
    n = len(w.project.operation_log)
    r = keep(w, c)
    assert r["ok"] is True and r["id"] == 1 and dialogs == []
    assert r["path"] == str(export_to) and r["sha256"] == sha256_file(export_to)
    assert r["size"] == export_to.stat().st_size
    side = export_to.with_name(export_to.name + ".provenance.json")
    assert r["sidecar_sha256"] == sha256_file(side)
    exports = [e for e in w.project.operation_log[n:] if e.operation == "export.figure"]
    assert len(exports) == 1 and exports[0].target_id == fig.id
    on_disk = json.loads(w.ws.project_json(w.project.project.id).read_text(encoding="utf-8"))
    assert on_disk["operation_log"][-1]["entry_hash"] == exports[0].entry_hash          # saved
    s = c.request("status")
    assert s["last_kept"]["sha256"] == r["sha256"] and s["last_kept"]["path"] == str(export_to)
    assert w.keep_status_label.isVisible() and r["sha256"][:8] in w.keep_status_label.text()
    assert w.figures_tab.kept_note.isVisible() and w._kept_note_action.isVisible()
    assert w.figures_tab.kept_note.text().startswith("✓ Kept ")


def test_canvas_and_panel_are_the_same_in_the_reply_the_log_and_identify(live):
    w, fig, _link, export_to, connect = live
    fig.page.height_mm += 25                         # stale fit height: Keep re-fits first
    r = keep(w, connect())
    assert r["ok"] is True
    entry = [e for e in w.project.operation_log if e.operation == "export.figure"][-1]
    found = plugin.identify(str(export_to))["provenance"]
    assert r["canvas"] == entry.new_value["canvas"] == found["canvas"]
    assert r["panel"] == entry.new_value["panel"] == found["panel"]
    assert r["panel"]["computed_height_mm"] == pytest.approx(fig.page.height_mm, abs=0.01)


def test_the_consistency_dialog_does_not_block_the_link(live, monkeypatch):
    w, _fig, link, export_to, connect = live
    tab = w.figures_tab
    from pycrograph import consistency as C
    issue = C.Issue("major", "font_size", "a made-up issue", ())
    monkeypatch.setattr(tab, "check_consistency", lambda *a, **k: [issue])
    monkeypatch.setattr(tab, "_compute_issues", lambda *a, **k: [issue])
    c = connect()
    rid = c.send("keep")
    pump(lambda: tab.keep_question is not None, what="the consistency dialog")
    assert tab.keep_question.windowModality() == Qt.WindowModal
    s = c.request("status")                             # answered while the dialog is open
    assert s["keeping"] is True
    busy = c.request("keep")
    assert busy["reason"] == "busy" and busy["ok"] is False
    assert not export_to.exists()
    answer_consistency(w, accept=True)
    r = c.reply(rid)
    assert r["ok"] is True and export_to.is_file()


def test_cancelled(live, monkeypatch):
    w, _fig, _link, export_to, connect = live
    tab = w.figures_tab
    from pycrograph import consistency as C
    issue = C.Issue("major", "font_size", "a made-up issue", ())
    monkeypatch.setattr(tab, "check_consistency", lambda *a, **k: [issue])
    monkeypatch.setattr(tab, "_compute_issues", lambda *a, **k: [issue])
    n = len(w.project.operation_log)
    r = keep(w, connect(), accept=False)
    assert (r["ok"], r["reason"]) == (False, "cancelled")
    assert not export_to.exists()
    assert not any(e.operation == "export.figure" for e in w.project.operation_log[n:])


def test_busy_while_any_dialog_is_open(live):
    w, *_rest, connect = live
    c = connect()
    dlg = QDialog(w)
    dlg.setWindowModality(Qt.ApplicationModal)
    dlg.open()
    pump(lambda: QApplication.activeModalWidget() is not None, what="modal dialog")
    try:
        r = c.request("keep")
        assert r["reason"] == "busy" and "showing a dialog" in r["detail"]
    finally:
        dlg.reject()


def test_read_only(live, dialogs):
    w, *_rest, export_to, connect = live
    c = connect()
    w._set_read_only(w.project.project.id, True)
    r = c.request("keep")
    assert (r["ok"], r["reason"]) == (False, "read_only") and not export_to.exists()
    assert dialogs == []


def test_a_lost_lock_replies_read_only_and_sends_the_event_without_a_dialog(live, dialogs):
    w, _fig, _link, export_to, connect = live
    c = connect()
    take_lock_elsewhere(w)
    n = len(w.project.operation_log)
    r = c.request("keep")
    assert (r["ok"], r["reason"]) == (False, "read_only")
    pump(lambda: "read_only" in c.events(), what="read_only event")
    assert dialogs == [] and not export_to.exists()
    assert len(w.project.operation_log) == n and w._is_read_only()


def test_refused(live, dialogs):
    w, _fig, _link, export_to, connect = live
    export_to.write_bytes(b"%PDF-1.4 someone else's panel")
    r = connect().request("keep")
    assert (r["ok"], r["reason"]) == (False, "refused")
    assert "wasn't exported from this project" in r["detail"] and dialogs == []
    assert export_to.read_bytes() == b"%PDF-1.4 someone else's panel"


def test_errors_multi_page_and_empty(live, dialogs):
    w, fig, _link, export_to, connect = live
    c = connect()
    fig.page.n_pages = 2
    r = c.request("keep")
    assert (r["reason"], r["detail"]) == ("error", "Pyblication panels are one page; "
                                                   "this figure has 2.")
    fig.page.n_pages = 1
    saved = list(fig.panels)
    fig.panels.clear()
    r = c.request("keep")
    assert r["reason"] == "error" and "is empty" in r["detail"]
    fig.panels.extend(saved)
    assert dialogs == [] and not export_to.exists()
    assert "failed" in w.statusBar().currentMessage()


def test_a_failed_save_after_writing_is_an_error_not_ok(live, dialogs, monkeypatch):
    w, _fig, _link, export_to, connect = live
    c = connect()

    def fail(_project):
        raise ProjectFormatError("disk full (injected)")
    monkeypatch.setattr(w.ws, "save_project", fail)
    r = keep(w, c)
    assert (r["ok"], r["reason"]) == (False, "error")
    assert r["detail"] == ("cells.pdf was written, but the project could not be saved, so this "
                           "Keep is not recorded in its log.")
    assert export_to.is_file() and dialogs == []
    assert c.request("status")["last_kept"] is None


def test_canvas_request_error_is_in_every_reply_to_status_and_keep(app, workspace, mm_tiff,
                                                                   tmp_path, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff], monkeypatch)
    err = "Canvas requested by Pyblication not applied: --canvas preset 'X' is not in the catalog."
    link, export_to, _p = go_live(w, fig, tmp_path, canvas_error=err)
    try:
        c = Client(link.name, wait_attached=lambda: link.client is not None)
        assert c.request("status")["canvas_request"] == {"ok": False, "detail": err}
        r = keep(w, c)
        assert r["ok"] is True and r["canvas_request"] == {"ok": False, "detail": err}
        assert "canvas_request" not in c.request("ping")
        c.close()
    finally:
        w.close()


def test_an_unexpected_exception_still_gets_a_reply(live, monkeypatch):
    w, _fig, _link, export_to, connect = live
    c = connect()

    def boom(*a, **k):
        raise RuntimeError("injected")
    monkeypatch.setattr(w.figures_tab, "_keep_checks", boom)
    r = c.request("keep")
    assert (r["ok"], r["reason"], r["detail"]) == (False, "error", "Unexpected error: injected")
    assert w.figures_tab._keeping is False
    assert c.request("ping")["ok"] is True


def test_a_keep_from_the_button_is_reported_like_one_from_the_link(live, monkeypatch):
    """What Pyblication checks after a Keep made in Pycrograph (its watcher
    records the file, then asks status): last_kept is the PDF's sha256, set
    before the event loop runs again (a status queued during the Keep gets
    it), and the preview is not rewritten (its sha is what Pyblication
    compares with the one at the last Keep)."""
    w, _fig, link, export_to, connect = live
    c = connect()
    assert link.write_preview()
    preview = link.preview_to.read_bytes()
    assert keep(w, c)["ok"] is True                              # from the link first
    queued = []
    real = X.export_figure

    def export_and_ask(*a, **k):
        result = real(*a, **k)
        queued.append(c.send("status"))                         # arrives during the Keep
        return result
    monkeypatch.setattr(X, "export_figure", export_and_ask)
    from pycrograph.ui import export_dialogs                     # "Export anyway"
    monkeypatch.setattr(export_dialogs.ConsistencyDialog, "exec", lambda self: QDialog.Accepted)
    w.figures_tab.a_keep.trigger()                               # the button
    kept = sha256_file(export_to)
    assert w.figures_tab.last_kept["sha256"] == kept
    s = c.reply(queued[0])
    assert s["last_kept"] == w.figures_tab.last_kept and s["keeping"] is False
    settle(0.8)
    assert not link.write_preview() and link.preview_to.read_bytes() == preview
