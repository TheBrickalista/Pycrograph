# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Helpers for the live-link tests: a Pyblication stand-in on the local
socket (in this process, driven by the Qt event loop), waiting on a
condition, and the window a launch with the live options gives."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QEventLoop
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QApplication

from pycrograph.storage import create_dataset


def pump(cond: Callable[[], bool], timeout: float = 10.0, what: str = "condition") -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        QApplication.processEvents(QEventLoop.AllEvents, 20)
        time.sleep(0.002)


def settle(seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents(QEventLoop.AllEvents, 10)
        time.sleep(0.002)


def link_name() -> str:
    return f"pcg-t-{uuid.uuid4().hex[:10]}"


class Client:
    """Pyblication's side of the link: JSON lines in, messages out."""

    def __init__(self, name: str, wait_attached=None):
        self.sock = QLocalSocket()
        self.buf = b""
        self.messages: list[dict] = []
        self.raw_lines: list[bytes] = []
        self.sock.readyRead.connect(self._read)
        self.sock.connectToServer(name)
        pump(lambda: self.sock.state() == QLocalSocket.ConnectedState, what="connection")
        if wait_attached is not None:
            pump(wait_attached, what="server attached the client")
        self.next_id = 0

    def _read(self) -> None:
        self.buf += bytes(self.sock.readAll().data())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.raw_lines.append(line)
            self.messages.append(json.loads(line))

    @property
    def connected(self) -> bool:
        return self.sock.state() == QLocalSocket.ConnectedState

    def write(self, data: bytes) -> None:
        self.sock.write(data)
        self.sock.flush()

    def send(self, cmd: str, **extra) -> int:
        self.next_id += 1
        self.write(json.dumps({"v": 1, "id": self.next_id, "cmd": cmd, **extra}).encode() + b"\n")
        return self.next_id

    def wait_for(self, pred: Callable[[dict], bool], timeout: float = 20.0,
                 what: str = "a message") -> dict:
        found: list[dict] = []

        def check() -> bool:
            for m in self.messages:
                if pred(m):
                    found.append(m)
                    return True
            return False
        pump(check, timeout, what)
        self.messages.remove(found[0])
        return found[0]

    def reply(self, rid: int, timeout: float = 20.0) -> dict:
        return self.wait_for(lambda m: m.get("id") == rid and "ok" in m, timeout,
                             f"the reply to request {rid}")

    def request(self, cmd: str, timeout: float = 20.0) -> dict:
        return self.reply(self.send(cmd), timeout)

    def events(self) -> list[str]:
        return [m["event"] for m in self.messages if "event" in m]

    def close(self) -> None:
        if self.connected:
            self.sock.disconnectFromServer()
        self.sock.abort()


def build_window(app, workspace, images: list[Path], monkeypatch, name: str = "Exp"):
    """A main window on a new project with one figure made of `images`."""
    from pycrograph import paths
    from pycrograph.ui.main_window import MainWindow
    monkeypatch.setenv(paths.WORKSPACE_ENV, str(workspace.root))
    w = MainWindow(workspace, auto_open=False)
    w.show()
    p = workspace.create_project(name)
    w.open_project_by_id(p.project.id)
    ds = create_dataset(w.project, "A")
    ids = w.import_images(ds.id, [str(i) for i in images])
    assert w.hashq.wait(30000)
    app.processEvents()
    w.add_to_figure(ids)
    return w, w.figures_tab.current_figure()


def go_live(w, fig, tmp_path: Path, *, canvas=None, canvas_error: Optional[str] = None,
            ask=None, start_timer: bool = False):
    """What app.apply_launch_options does with valid live options: Keep this
    version for `fig`, the --canvas question (answered by `ask`), then the
    link. The 500 ms preview timer is stopped unless start_timer (tests
    write the preview themselves). Returns (link, export_to, preview_to)."""
    panels, preview = tmp_path / "pyb" / "panels", tmp_path / "pyb" / "preview"
    panels.mkdir(parents=True, exist_ok=True)
    preview.mkdir(parents=True, exist_ok=True)
    export_to, preview_to = panels / "cells.pdf", preview / "cells.pdf"
    w.enable_keep(w.project.project.id, fig.id, export_to)
    if canvas_error:
        w.note_canvas_request_error(canvas_error)
    elif canvas is not None:
        w.offer_requested_canvas(canvas, ask=ask)
    w.start_live_link(str(preview_to), link_name())
    if not start_timer:
        w.live_link.timer.stop()
    return w.live_link, export_to, preview_to


def answer_consistency(w, accept: bool, timeout: float = 20.0) -> None:
    """Answer the consistency dialog a Keep on the live link opened."""
    tab = w.figures_tab
    pump(lambda: tab.keep_question is not None, timeout, "the consistency dialog")
    dlg = tab.keep_question
    (dlg.accept if accept else dlg.reject)()
