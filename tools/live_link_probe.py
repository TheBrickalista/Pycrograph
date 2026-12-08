# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""Dev-only: stand in for Pyblication on the live link. Not packaged.

    python tools/live_link_probe.py [--canvas JSON] [--keep-files]

1. Makes a temporary folder with its own workspace (HOME and
   PYCROGRAPH_WORKSPACE point there: ~/.pycrograph is never read or
   written) and a synthetic project in it (tests/synth.py): three MetaMorph
   TIFFs in a dataset and figure "Probe figure" (fit height, labels).
2. Launches Pycrograph with the command the plugin's open_project_live
   builds: --project, --export-to <tmp>/pyblication/panels/figure.pdf,
   --figure, --preview-to <tmp>/pyblication/preview/figure.pdf, --link
   <name> [--canvas JSON]. Pycrograph's stderr is shown here.
3. Connects to the link and prints every reply and event, and a line each
   time the preview or the kept file changes on disk.

Type at the prompt: ping | status | keep | raw <one JSON line> | reconnect |
quit (or Ctrl-D). quit closes the connection only: Pycrograph carries on.
The probe exits once Pycrograph has quit. Protocol: PysternBlot's
docs/live-link-protocol.md (docs/concepts/pyblication-plugin.md).

# SHARED-CORE candidate (from PysternBlot: tools/live_link_probe.py)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))                 # synth.py

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal  # noqa: E402
from PySide6.QtNetwork import QLocalSocket  # noqa: E402

from pycrograph import plugin  # noqa: E402
from pycrograph.figures import FigureEditor, create_figure  # noqa: E402
from pycrograph.models import PanelLabel  # noqa: E402
from pycrograph.paths import WORKSPACE_ENV  # noqa: E402
from pycrograph.storage import (  # noqa: E402
    Workspace, create_dataset, register_image, set_image_hash, sha256_file,
)

CONNECT_TIMEOUT_S = 60


def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def say(text: str) -> None:
    print(f"[{_stamp()}] {text}", flush=True)


def make_project(workspace: Path, images: Path) -> tuple[str, str]:
    """A synthetic project: three channels of a MetaMorph-like acquisition
    in dataset "Probe", and figure "Probe figure" (one row, labels, fit
    height). Returns (project id, figure id)."""
    from synth import metamorph_xml, reference_like_plane, write_metamorph_tiff
    images.mkdir(parents=True)
    ws = Workspace(workspace)
    ws.ensure()
    p = ws.create_project("Live link probe")
    ds = create_dataset(p, "Probe")
    refs = []
    for i, (illum, wl) in enumerate((("1 DAPI", 405), ("3 GFP", 488), ("5 TxRed", 630))):
        path = write_metamorph_tiff(
            images / f"probe_w{i + 1}.tif", [reference_like_plane(256, 256, seed=i)],
            [metamorph_xml(illum=illum, wavelength=wl, width=256, height=256,
                           name=f"probe_w{i + 1}")])
        ref = register_image(p, path, ds.id)
        set_image_hash(p, ref.id, sha256_file(path))
        refs.append(ref)
    fig = create_figure(p, "Probe figure")
    ed = FigureEditor(p, fig, lambda: ws.save_project(p))
    ed.add_images(refs)
    ed.set_page(fig.page.model_copy(update={"height_mode": "fit"}), label="Fit height")
    ids = [q.id for q in fig.panels]
    ed.edit(ids[:1], lambda q, r: q.labels.append(PanelLabel(text="a", position="top-left")))
    ed.edit(ids, lambda q, r: q.labels.append(PanelLabel(text="[channel]", position="bottom")))
    ws.save_project(p)
    return p.project.id, fig.id


class _Stdin(QObject):
    line = Signal(str)

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        for raw in sys.stdin:
            self.line.emit(raw.strip())
        self.line.emit("quit")


class Probe(QObject):
    def __init__(self, app, name: str, files: dict[str, Path], proc: subprocess.Popen):
        super().__init__()
        self.app, self.name, self.files, self.proc = app, name, files, proc
        self.sock: QLocalSocket | None = None
        self.buf = b""
        self.next_id = 0
        self.seen: dict[str, tuple] = {}
        self.waited = 0.0
        self.connect_timer = QTimer(self, interval=250)
        self.connect_timer.timeout.connect(self._try_connect)
        self.watch = QTimer(self, interval=200)
        self.watch.timeout.connect(self._poll)

    def start(self) -> None:
        self.connect_timer.start()
        self.watch.start()

    # -- connection
    def _try_connect(self) -> None:
        self.waited += 0.25
        if self.proc.poll() is not None:
            say(f"Pycrograph exited (code {self.proc.returncode}).")
            self.app.quit()
            return
        sock = QLocalSocket(self)
        sock.connectToServer(self.name)
        if sock.waitForConnected(200):
            self.connect_timer.stop()
            self.sock, self.buf = sock, b""
            sock.readyRead.connect(self._read)
            sock.disconnected.connect(self._gone)
            say(f"connected to link {self.name!r}. Type ping, status, keep, raw …, "
                "reconnect or quit.")
        else:
            sock.deleteLater()
            if self.waited > CONNECT_TIMEOUT_S:
                say("no link after 60 s; giving up (is Pycrograph showing a dialog?).")
                self.connect_timer.stop()

    def _gone(self) -> None:
        say("disconnected.")
        self.sock = None

    def _read(self) -> None:
        if self.sock is None:
            return
        self.buf += bytes(self.sock.readAll().data())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                message = json.loads(line)
                say("<- " + json.dumps(message, indent=2, ensure_ascii=False))
            except ValueError:
                say(f"<- (not JSON) {line!r}")

    def _send(self, data: bytes) -> None:
        if self.sock is None or self.sock.state() != QLocalSocket.ConnectedState:
            say("not connected (type reconnect).")
            return
        self.sock.write(data)
        self.sock.flush()
        say("-> " + data.decode("utf-8", "replace").rstrip())

    # -- commands
    def command(self, text: str) -> None:
        if not text:
            return
        cmd, _, rest = text.partition(" ")
        if cmd in ("ping", "status", "keep"):
            self.next_id += 1
            self._send(json.dumps({"v": 1, "id": self.next_id, "cmd": cmd}).encode() + b"\n")
        elif cmd == "raw":
            self._send(rest.encode("utf-8") + b"\n")
        elif cmd == "reconnect":
            if self.sock is not None:
                self.sock.disconnectFromServer()
            self.waited = 0.0
            self.connect_timer.start()
        elif cmd == "quit":
            if self.sock is not None:
                self.sock.disconnectFromServer()
                say("closed the connection; Pycrograph carries on. Waiting for it to quit…")
            self.connect_timer.stop()
        else:
            say(f"unknown: {cmd!r} (ping, status, keep, raw <json>, reconnect, quit)")

    # -- files and process
    def _poll(self) -> None:
        for label, path in self.files.items():
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            if self.seen.get(label) != sig:
                self.seen[label] = sig
                when = datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S.%f")[:-3]
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                say(f"{label} written: mtime {when}, {st.st_size} bytes, sha256 {digest[:12]}…")
        if self.proc.poll() is not None:
            say(f"Pycrograph exited (code {self.proc.returncode}).")
            self.app.quit()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--canvas", help="the --canvas JSON to ask for (optional), e.g. "
                        '\'{"preset":"Nature single column","page_width_mm":89,'
                        '"page_height_mm":170,"panel_width_mm":89,"panel_height_mm":null}\'')
    parser.add_argument("--keep-files", action="store_true",
                        help="keep the temporary folder when the probe ends")
    args = parser.parse_args(argv)
    canvas = json.loads(args.canvas) if args.canvas else None

    tmp = Path(tempfile.mkdtemp(prefix="pcg-live-probe-"))
    workspace = tmp / "workspace"
    project_id, figure_id = make_project(workspace, tmp / "images")
    panels = tmp / "pyblication" / "panels"
    preview = tmp / "pyblication" / "preview"
    panels.mkdir(parents=True)
    preview.mkdir(parents=True)
    export_to, preview_to = panels / "figure.pdf", preview / "figure.pdf"
    name = f"pcg-probe-{os.getpid()}"

    cmd = plugin._command(project_id, str(export_to), figure_id, preview_to=str(preview_to),
                          link=name, canvas=canvas)
    (tmp / "home").mkdir()
    env = dict(os.environ, HOME=str(tmp / "home"), **{WORKSPACE_ENV: str(workspace)})
    say(f"temporary folder: {tmp}")
    say(f"project {project_id}, figure {figure_id}; launching: {' '.join(cmd[1:])}")
    proc = subprocess.Popen(cmd, env=env, cwd=str(ROOT))

    app = QCoreApplication(sys.argv[:1])
    probe = Probe(app, name, {"preview": preview_to, "kept file": export_to}, proc)
    stdin = _Stdin()
    stdin.line.connect(probe.command)
    probe.start()
    stdin.start()
    try:
        app.exec()
    finally:
        if proc.poll() is None:
            proc.wait()
        if args.keep_files:
            say(f"files kept in {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
