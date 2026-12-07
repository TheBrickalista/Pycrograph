# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""The live link with Pyblication (--preview-to PATH --link NAME): the
live preview and the local socket server. Protocol v1 is PysternBlot's
docs/live-link-protocol.md, implemented unchanged; framing and messages in
pycrograph/live_link.py.

Live preview: every successful save (each committed gesture) restarts a
500 ms single-shot timer; when it fires, the figure Pyblication opened
(--figure, whichever figure is displayed) is laid out by the export code
(export_scene, the same PDF writer as Keep: exact page box) and written to
PATH through a ".part" file. Differences from Keep, all on purpose:

- each panel's raster is capped at its size at the preset's dpi (Keep
  writes native crops), rendered by the preview's own PanelRenderer, so it
  never evicts the screen's cached rasters;
- a fit height is measured on a copy of the figure and never stored: the
  preview never changes the project, the log or the undo stack;
- nothing is logged, no sidecar, no checks: the preview file is
  Pycrograph's to overwrite.

A write is skipped when what the figure is drawn from (live_link.render_key)
is unchanged and the file is still there, except right after a client
(re)connects. Only for the project Pyblication opened, never in read-only
mode; stopped while no client is connected after one has left. A panel that
cannot be rendered means no write; failures go to the status bar.

Socket: a QLocalServer named NAME (UserAccessOption: this user only), one
client at a time (a second one gets one error line and is closed); a client
that leaves can connect again on the same name.

# SHARED-CORE candidate (from PysternBlot: pysternblot/ui/live_link.py)
"""

from __future__ import annotations

import hashlib
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QAbstractSocket, QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from .. import __version__
from .. import canvas as CV
from .. import export as X
from ..live_link import (
    PROTOCOL,
    LineBuffer,
    LineTooLong,
    encode,
    error_reply,
    event,
    image_key,
    parse_request,
    render_key,
    reply,
)
from ..models import Figure, Panel
from ..render import PanelRenderer, RenderError
from .scene_builder import export_scene

PREVIEW_DEBOUNCE_MS = 500
CLOSING_FLUSH_MS = 200
# How long a server already on the name has to answer before it is called stale.
NAME_PROBE_MS = 300
PREVIEW_CACHE = 32


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def preview_max_side(figure: Figure, panel: Panel) -> int:
    """A panel's raster cap in the preview: its larger side at the preset's
    dpi (what the journal needs to see; Keep writes the native crop)."""
    side_mm = max(panel.width_mm, panel.height_mm)
    return max(16, math.ceil(side_mm / 25.4 * figure.page.preset.dpi))


class LiveLink(QObject):
    def __init__(self, window, preview_to: Path, name: str):
        super().__init__(window)
        self._win = window
        self.preview_to = Path(preview_to)
        self.name = name
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._on_new_connection)
        self.listening = False
        self.client: Optional[QLocalSocket] = None
        self._buffer = LineBuffer()
        self.preview_active = True       # stops when a client leaves, resumes on connect
        self._force = True               # the first preview is always written
        self._last_key: Optional[str] = None
        self._last_images: Optional[str] = None
        self.last_preview: Optional[dict] = None   # {sha256, written_utc}
        self._closed = False
        # The preview's own renderer and cache: never the screen's.
        self.renderer = PanelRenderer(
            lambda ref: window.ws.resolve_image_path(window.project, ref),
            cache_size=PREVIEW_CACHE)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(PREVIEW_DEBOUNCE_MS)
        self.timer.timeout.connect(self.write_preview)

    @property
    def _tab(self):
        return self._win.figures_tab

    def _bound_id(self) -> Optional[str]:
        t = self._tab.keep_target
        return t.project_id if t is not None else None

    # ------------------------------------------------------------ setup
    def start(self) -> None:
        """Listen on the name, then schedule the first preview.

        First, see whether a server answers on the name. This must come
        before listen(): with UserAccessOption, Qt on Unix creates the socket
        elsewhere and renames it over the name, replacing a live server's
        socket without any error. If one answers (another Pycrograph, or any
        other program), it is left alone: "link name in use" goes to the
        status bar and stderr, and this session runs without the socket (the
        preview still runs). Otherwise listen, and if a file is in the way
        (a stale socket left by a crash: nobody answered), remove it and
        listen again."""
        problem = None
        ok = False
        if self._name_answers():
            problem = (f"Live link name {self.name!r} is in use by another program; "
                       "running without the link. The live preview still works.")
        else:
            ok = self.server.listen(self.name)
            if not ok and self.server.serverError() == QAbstractSocket.AddressInUseError:
                QLocalServer.removeServer(self.name)       # stale: nobody answered
                ok = self.server.listen(self.name)
            if not ok:
                problem = (f"Live link {self.name!r} could not start: "
                           f"{self.server.errorString()}. The live preview still works.")
        self.listening = ok
        if problem is not None:
            print(f"pycrograph: {problem}", file=sys.stderr)
            self._win.statusBar().showMessage(problem, 30000)
        self._update_label()
        self.schedule(force=True)

    def _name_answers(self) -> bool:
        """True if a server accepts a connection on the name within
        NAME_PROBE_MS (the connection is closed at once)."""
        probe = QLocalSocket()
        probe.connectToServer(self.name)
        answered = probe.waitForConnected(NAME_PROBE_MS)
        if answered:
            probe.disconnectFromServer()
        probe.abort()
        return answered

    def close(self) -> None:
        """Quitting: the closing event (flushed for up to 200 ms), then the
        server stops. No preview after this."""
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        client = self.client
        if client is not None and client.state() == QLocalSocket.ConnectedState:
            client.write(encode(event("closing")))
            client.flush()
            if client.state() == QLocalSocket.ConnectedState and client.bytesToWrite() > 0:
                client.waitForBytesWritten(CLOSING_FLUSH_MS)
            client.disconnectFromServer()
        self.client = None
        self.server.close()
        self.renderer.close()

    def invalidate(self, image_id: Optional[str] = None) -> None:
        """The screen's renderer was invalidated (relink, plane axis): so is
        the preview's."""
        self.renderer.invalidate(image_id)

    # ------------------------------------------------------------ preview
    def _eligible(self) -> bool:
        win = self._win
        project = win.project
        return (not self._closed and self.preview_active and project is not None
                and project.project.id == self._bound_id()
                and not win._is_read_only() and self._tab.keep_figure() is not None)

    def schedule(self, *, force: bool = False) -> None:
        """(Re)start the 500 ms timer; force: write even if unchanged."""
        if not self._eligible():
            return
        self._force = self._force or force
        self.timer.start()

    def _measured(self, figure: Figure) -> Figure:
        """A copy with the fit height as measured now (never stored)."""
        copy = figure.model_copy(deep=True)
        CV.apply_fit(copy, self._tab.measure)
        return copy

    def write_preview(self) -> bool:
        """Write the preview now if what the figure is drawn from changed (or
        forced); True if a file was written."""
        if not self._eligible():
            return False
        if self._tab._keeping:                  # after the Keep, not during it
            self.timer.start()
            return False
        win = self._win
        project = win.project
        fig = self._tab.keep_figure()
        force, self._force = self._force, False
        part = X.part_path(self.preview_to)
        try:
            def resolve(ref):
                return win.ws.resolve_image_path(project, ref)
            images = image_key(project, fig, resolve)
            if images != self._last_images:
                self.renderer.invalidate()       # a relinked or re-read image
            key = render_key(project, fig, resolve)
            if not force and key == self._last_key and self.preview_to.is_file():
                return False
            if fig.page.n_pages > 1:
                raise RuntimeError(f"figure “{fig.name}” has {fig.page.n_pages} pages "
                                   "(a Pyblication panel is one page)")
            if not fig.panels:
                raise RuntimeError(f"figure “{fig.name}” is empty")
            shown = self._measured(fig)
            for p in shown.panels:              # a panel that cannot be rendered: no write
                ref = project.images.get(p.image_id)
                if ref is None:
                    raise RuntimeError(f"panel image {p.image_id} is not in the project")
                try:
                    self.renderer.render(ref, p, max_side=preview_max_side(shown, p))
                except RenderError as exc:
                    raise RuntimeError(f"{ref.filename}: {exc}") from None
            scene = export_scene(project, shown, self.renderer,
                                 max_side=lambda p: preview_max_side(shown, p))
            meta = {"generator": f"Pycrograph {__version__}", "figure": shown.name,
                    "figure_id": shown.id, "format": "pdf",
                    "provenance_sidecar": "none (live preview, not recorded)",
                    "provenance_sha256": "none"}
            X._pdf(scene, shown, part, meta, None)
            X._fsync_file(part)
            os.replace(part, self.preview_to)
            digest = hashlib.sha256(self.preview_to.read_bytes()).hexdigest()
        except Exception as exc:  # noqa: BLE001 (never a dialog: the status bar says it)
            part.unlink(missing_ok=True)
            self._force = force
            win.statusBar().showMessage(f"Live preview not written: {exc}", 15000)
            return False
        self._last_key, self._last_images = key, images
        self.last_preview = {"sha256": digest, "written_utc": _now_utc()}
        self._update_label()
        return True

    def _update_label(self) -> None:
        label = getattr(self._win, "live_link_label", None)
        if label is None:
            return
        if self._win._is_read_only():
            text = "Live preview off (read-only)"
        elif not self.preview_active:
            text = "Live preview stopped (Pyblication disconnected)"
        elif self.last_preview is not None:
            when = datetime.fromisoformat(self.last_preview["written_utc"]).astimezone()
            text = f"Live preview {when:%H:%M:%S}"
        else:
            text = "Live preview on"
        label.setText(text)
        label.setToolTip(f"Live preview: {self.preview_to}\nLink: {self.name}"
                         + ("" if self.listening else " (not listening)"))
        label.setVisible(True)

    def read_only_changed(self, project_id: str, read_only: bool) -> None:
        """The window's read-only state changed: tell the client, stop or
        resume the preview."""
        if project_id != self._bound_id():
            return
        if read_only:
            self.timer.stop()
            self.send(event("read_only"))
        else:
            self.schedule(force=True)
        self._update_label()

    # ------------------------------------------------------------ socket
    def _on_new_connection(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if self.client is not None and self.client.state() == QLocalSocket.ConnectedState:
                socket.write(encode(error_reply(
                    None, "busy", "Another client is connected to this live link.")))
                socket.flush()
                socket.disconnectFromServer()
                socket.disconnected.connect(socket.deleteLater)
                continue
            self._attach(socket)

    def _attach(self, socket: QLocalSocket) -> None:
        self.client = socket
        self._buffer = LineBuffer()
        socket.readyRead.connect(lambda s=socket: self._on_ready_read(s))
        socket.disconnected.connect(lambda s=socket: self._on_disconnected(s))
        self.preview_active = True
        win = self._win
        if win._is_read_only() and win.project is not None \
                and win.project.project.id == self._bound_id():
            self.send(event("read_only"))
        win.statusBar().showMessage("Pyblication connected: live preview on.", 5000)
        self._update_label()
        self.schedule(force=True)        # (re)connected: bypass the de-dup

    def _on_disconnected(self, socket: QLocalSocket) -> None:
        if socket is not self.client:
            return
        self.client = None
        socket.deleteLater()
        if self._closed:
            return
        self.preview_active = False
        self.timer.stop()
        self._win.statusBar().showMessage(
            "Pyblication disconnected: the live preview stopped; "
            "Keep this version still works.", 15000)
        self._update_label()

    def _on_ready_read(self, socket: QLocalSocket) -> None:
        if socket is not self.client:
            return
        try:
            lines = self._buffer.feed(bytes(socket.readAll().data()))
        except LineTooLong as e:
            self.send(error_reply(None, "error", f"{e}; disconnected."))
            socket.flush()
            socket.disconnectFromServer()
            return
        for line in lines:
            self._handle(line)

    def send(self, message: dict) -> bool:
        client = self.client
        if client is None or client.state() != QLocalSocket.ConnectedState:
            return False
        client.write(encode(message))
        client.flush()
        return True

    # ------------------------------------------------------------ requests
    def _handle(self, line: bytes) -> None:
        request, problem = parse_request(line)
        if problem is not None:
            self.send(problem)
            return
        rid, cmd = request["id"], request["cmd"]
        if cmd == "ping":
            self.send(reply(rid))
        elif cmd == "status":
            self.send(reply(rid, **self.status()))
        elif cmd == "keep":
            self._keep(rid)

    def _canvas_request(self) -> dict:
        error = self._win.canvas_request_error
        return {"canvas_request": {"ok": False, "detail": error}} if error else {}

    def _keep(self, rid: int) -> None:
        tab = self._tab
        if tab._keeping or QApplication.activeModalWidget() is not None:
            detail = ("A Keep is already in progress." if tab._keeping
                      else "Pycrograph is showing a dialog; try again when it is closed.")
            self.send(error_reply(rid, "busy", detail, **self._canvas_request()))
            return
        answered: list[bool] = []

        def done(result) -> None:
            answered.append(True)
            self._keep_done(rid, result)
        try:
            tab.keep_version(interactive=False, on_done=done)
        except Exception as exc:  # noqa: BLE001 (the client always gets a reply)
            if not answered:
                self.send(error_reply(rid, "error", f"Unexpected error: {exc}",
                                      **self._canvas_request()))
            self._win.statusBar().showMessage(
                f"Keep this version (requested by Pyblication) failed: {exc}", 15000)

    def _keep_done(self, rid: int, result) -> None:
        extra = self._canvas_request()
        if result.ok:
            self.send(reply(rid, path=result.path, sha256=result.sha256, size=result.size,
                            canvas=result.canvas, panel=result.panel,
                            sidecar_sha256=result.sidecar_sha256, **extra))
        else:
            self.send(error_reply(rid, result.reason or "error", result.detail, **extra))

    def status(self) -> dict:
        win = self._win
        tab = self._tab
        project = win.project
        bound = self._bound_id()
        open_ = project is not None and project.project.id == bound
        fig = tab.keep_figure() if open_ else None
        canvas = panel = None
        if fig is not None and fig.page.n_pages == 1:
            shown = self._measured(fig)
            canvas, panel = CV.page_record(shown), CV.panel_record(shown)
        fields = {
            "app": "Pycrograph",
            "version": __version__,
            "protocol": PROTOCOL,
            "project_id": bound,
            "project_open": open_,
            "project_name": project.project.name if open_ else None,
            "read_only": bool(open_ and win._is_read_only()),
            "canvas": canvas,
            "panel": panel,
            "export_to": str(tab.keep_target.path) if tab.keep_target is not None else None,
            "preview_to": str(self.preview_to),
            "preview": self.last_preview,
            "last_kept": tab.last_kept,
            "keeping": bool(tab._keeping),
            "figure_id": tab.keep_target.figure_id if tab.keep_target is not None else None,
            "figure_name": fig.name if fig is not None else None,
        }
        fields.update(self._canvas_request())
        return fields
