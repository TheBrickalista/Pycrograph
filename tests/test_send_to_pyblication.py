# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Send to Pyblication (--project ID --figure FIG --export-to PATH): the
figure's one-page PDF and its sidecar are written to the panel file
Pyblication watches, staged and moved into place together, replacing only a
previous export of this project. Without the options nothing changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from pycrograph import app as app_module  # noqa: E402
from pycrograph import export as X  # noqa: E402
from pycrograph import main as main_module  # noqa: E402
from pycrograph import paths, plugin  # noqa: E402
from pycrograph.figures import FigureEditor, create_figure  # noqa: E402
from pycrograph.logchain import verify_log_chain  # noqa: E402
from pycrograph.render import PanelRenderer  # noqa: E402
from pycrograph.storage import create_dataset, sha256_file  # noqa: E402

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
    """A window on project "Exp" with figure "Figure 1" (two panels), and
    the panel file Pyblication watches: <tmp>/panels/cells.pdf."""
    from pycrograph.ui.main_window import MainWindow
    monkeypatch.setenv(paths.WORKSPACE_ENV, str(workspace.root))
    w = MainWindow(workspace, auto_open=False)
    w.show()
    p = workspace.create_project("Exp")
    w.open_project_by_id(p.project.id)
    ds = create_dataset(w.project, "A")
    ids = w.import_images(ds.id, [str(mm_tiff), str(stk_tc)])
    assert w.hashq.wait(30000)
    app.processEvents()
    w.add_to_figure(ids)
    fig = w.figures_tab.current_figure()
    panels = tmp_path / "panels"
    panels.mkdir()
    yield w, fig, panels / "cells.pdf"
    w.close()


def _send(w, confirm=lambda issues: True):
    return w.figures_tab.send_to_pyblication(confirm=confirm)


def _sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".provenance.json")


def _state(w, path: Path):
    """What a failed or refused send must leave unchanged."""
    def read(f):
        return f.read_bytes() if f.exists() else None
    return (read(path), read(_sidecar(path)), len(w.project.operation_log),
            w.ws.project_json(w.project.project.id).read_bytes())


def _leftovers(folder: Path) -> list[str]:
    return sorted(f.name for f in folder.iterdir() if f.name.endswith(".part"))


# ============================================================ command line
@pytest.mark.parametrize(("argv", "expected"), [
    ([], (None, None, None)),
    (["--project", "p1", "--export-to", "{pdf}", "--figure", "f1"], ("{pdf}", "f1", None)),
    (["--project=p1", "--export-to={pdf}", "--figure=f1"], ("{pdf}", "f1", None)),
    (["--project", "p1", "--export-to", "{PDF}", "--figure", "f1"], ("{PDF}", "f1", None)),
    (["--project", "p1", "--export-to", "{pdf}", "--figure", "f1", "--figure", "f2",
      "--export-to", "/elsewhere.pdf"], ("{pdf}", "f1", None)),             # first wins
    (["--project", "p1", "--export-to", "{pdf}"], "--export-to only works together with --figure"),
    (["--project", "p1", "--figure", "f1"], "--figure only works together with --export-to"),
    (["--export-to", "{pdf}", "--figure", "f1"], "only work together with --project"),
    (["--project", "p1", "--export-to", "rel/cells.pdf", "--figure", "f1"], "must be absolute"),
    (["--project", "p1", "--export-to", "{svg}", "--figure", "f1"], "must end in .pdf"),
    (["--project", "p1", "--export-to", "{nodir}", "--figure", "f1"], "folder does not exist"),
])
def test_parse_and_check(tmp_path, argv, expected):
    names = {"pdf": str(tmp_path / "cells.pdf"), "PDF": str(tmp_path / "CELLS.PDF"),
             "svg": str(tmp_path / "cells.svg"), "nodir": str(tmp_path / "no" / "cells.pdf")}
    argv = [a.format(**names) for a in argv]
    got = main_module.check_send_args(main_module.parse_export_to_arg(argv),
                                      main_module.parse_figure_arg(argv),
                                      main_module.parse_project_arg(argv))
    if isinstance(expected, tuple):
        assert got == tuple(e.format(**names) if e else e for e in expected)
    else:
        assert got[:2] == (None, None)
        assert got[2].startswith("Send to Pyblication is not available: ") and expected in got[2]


def test_main_routes_the_options(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(app_module, "run", lambda *a, **k: calls.append((a, k)))
    pdf = str(tmp_path / "cells.pdf")
    main_module.main(["--project", "p1", "--export-to", pdf, "--figure", "f1"])
    main_module.main(["--project", "p1", "--export-to", "rel.pdf", "--figure", "f1"])
    main_module.main([])
    main_module.main(["--project", "p1"])
    assert calls[0][1] == {"project_id": "p1", "export_to": pdf, "figure_id": "f1"}
    assert set(calls[1][1]) == {"project_id", "send_error"}
    assert calls[2] == (([],), {})                                   # as before
    assert calls[3] == ((["--project", "p1"],), {"project_id": "p1"})


# ================================================================== action
def test_hidden_without_the_options(app, setup):
    w, _fig, _path = setup
    assert w.figures_tab.send_target is None
    assert not w.figures_tab.a_send.isVisible()
    assert not w.figures_tab.send_btn.isVisibleTo(w)
    assert not w._send_separator.isVisible()


def test_launch_options_show_it_and_select_the_figure(app, setup, dialogs):
    w, fig, path = setup
    other = w.figures_tab.new_figure("Other")
    assert w.figures_tab.current_figure().id == other.id
    w.tabs.setCurrentWidget(w.home)
    app_module.apply_launch_options(w, w.project.project.id, str(path), fig.id)
    tab = w.figures_tab
    assert tab.a_send.isVisible() and tab.send_btn.isVisibleTo(w) and w._send_separator.isVisible()
    assert tab.current_figure().id == fig.id and w.tabs.currentWidget() is tab
    assert tab.a_send.isEnabled() and str(path) in tab.a_send.toolTip()
    assert dialogs == []


def test_bound_to_the_project_and_the_figure(app, setup, workspace, dialogs):
    w, fig, path = setup
    tab = w.figures_tab
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    assert tab.a_send.isEnabled()
    other = tab.new_figure("Other")
    tab.select_figure(other.id)
    assert not tab.a_send.isEnabled()
    assert tab.a_send.toolTip() == f"Open figure “{fig.name}” to send it"
    assert _send(w) is None and not path.exists()
    tab.select_figure(fig.id)
    assert tab.a_send.isEnabled()
    second = workspace.create_project("Second")
    w.open_project_by_id(second.project.id)
    assert not tab.a_send.isEnabled() and "Open project" in tab.a_send.toolTip()


def test_unknown_figure_or_project_leaves_it_disabled(app, setup, dialogs):
    w, _fig, path = setup
    app_module.apply_launch_options(w, w.project.project.id, str(path), "nosuchfigure")
    tab = w.figures_tab
    assert tab.a_send.isVisible() and not tab.a_send.isEnabled()
    assert tab.a_send.toolTip() == "Figure nosuchfigure is not in project “Exp”"
    app_module.apply_launch_options(w, "nosuchproject", str(path), "f1")
    assert [d[1] for d in dialogs] == ["Open project"]               # the usual refusal
    assert tab.a_send.isVisible() and not tab.a_send.isEnabled()


def test_invalid_options_explained_once(app, setup, dialogs):
    w, _fig, _path = setup
    app_module.apply_launch_options(w, w.project.project.id, None, None,
                                    "Send to Pyblication is not available: because.")
    assert dialogs == [("warning", "Send to Pyblication",
                        "Send to Pyblication is not available: because.")]
    assert not w.figures_tab.a_send.isVisible()


# ==================================================================== send
def test_send_writes_pdf_and_sidecar_at_their_final_names(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    n = len(w.project.operation_log)
    statuses = []
    w.figures_tab.status_message.connect(statuses.append)
    result = _send(w)
    assert result is not None and dialogs == []
    assert path.is_file() and _sidecar(path).is_file() and _leftovers(path.parent) == []
    new = w.project.operation_log[n:]
    assert [e.operation for e in new] == ["export.figure"]
    v = new[0].new_value
    assert v["format"] == "pdf" and v["settings"]["info_page"] is False
    assert v["settings"]["verify_hashes"] is True and v["settings"]["allow_modified"] is False
    assert v["files"] == [{"path": str(path), "sha256": sha256_file(path)}]
    assert v["sidecar"] == {"path": str(_sidecar(path)), "sha256": sha256_file(_sidecar(path))}
    side = json.loads(_sidecar(path).read_text(encoding="utf-8"))
    assert side["export"]["files"] == ["cells.pdf"]
    assert b"cells.pdf.provenance.json" in path.read_bytes()        # XMP names the final sidecar
    assert b".part" not in path.read_bytes()
    on_disk = json.loads(w.ws.project_json(w.project.project.id).read_text(encoding="utf-8"))
    assert on_disk["operation_log"][-1]["entry_hash"] == new[0].entry_hash       # saved
    assert verify_log_chain(w.project).status == "ok"
    r = plugin.identify(str(path))
    assert r["project_id"] == w.project.project.id
    assert r["provenance"]["figure"]["id"] == fig.id
    assert r["provenance"]["raw_members_from"] == "sidecar"
    assert statuses[-1].startswith("Sent to Pyblication: cells.pdf")


def test_a_previous_export_is_replaced_with_its_sidecar(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    first = _send(w)
    old_side = _sidecar(path).read_bytes()
    fig.legend = "changed after the first send"
    second = _send(w)
    assert first is not None and second is not None and dialogs == []
    assert _sidecar(path).read_bytes() != old_side
    entries = [e for e in w.project.operation_log if e.operation == "export.figure"]
    assert len(entries) == 2
    assert entries[-1].new_value["files"][0]["sha256"] == sha256_file(path)
    assert _leftovers(path.parent) == []


def test_multi_page_figure_is_refused(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    fig.page.n_pages = 2
    before = _state(w, path)
    assert _send(w) is None
    assert dialogs == [("warning", "Not sent to Pyblication",
                        "Pyblication panels are one page; this figure has 2.")]
    assert _state(w, path) == before


def test_cancelling_the_consistency_dialog_writes_nothing(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    asked = []
    before = _state(w, path)
    assert _send(w, confirm=lambda issues: asked.append(issues) or False) is None
    assert asked and asked[0]                                    # there were issues to confirm
    assert _state(w, path) == before and _leftovers(path.parent) == []


def test_read_only_is_refused(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    w._set_read_only(w.project.project.id, True)
    before = _state(w, path)
    assert _send(w) is None
    assert [d[1] for d in dialogs] == ["Read-only"]
    assert _state(w, path) == before


def test_missing_source_is_refused(app, setup, dialogs, mm_tiff):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    Path(mm_tiff).unlink()
    before = _state(w, path)
    assert _send(w) is None
    assert dialogs[0][1] == "Not sent to Pyblication" and "missing" in dialogs[0][2]
    assert _state(w, path) == before and _leftovers(path.parent) == []


# ======================================================== failure injection
def _fail_nth(monkeypatch, name: str, n: int, folder: Path):
    """Make X.<name> (os.replace, _fsync_file, _fsync_dir) raise on its n-th
    call that concerns `folder` (other calls, e.g. the project save, pass)."""
    if name == "replace":
        real, owner = os.replace, X.os
    else:
        real, owner = getattr(X, name), X
    count = [0]

    def wrapped(*args, **kwargs):
        if Path(args[-1 if name == "replace" else 0]).parent == folder or Path(args[0]) == folder:
            count[0] += 1
            if count[0] == n:
                raise OSError(f"injected failure: {name} #{n}")
        return real(*args, **kwargs)
    monkeypatch.setattr(owner, name if name != "replace" else "replace", wrapped)
    return count


@pytest.mark.parametrize(("previous", "name", "n"), [
    (prev, name, n) for prev in (False, True)
    for name, n in (("_fsync_file", 1), ("_fsync_file", 2), ("replace", 1), ("replace", 2))
] + [(True, "_backup", 1), (True, "_backup", 2)])      # backups exist only when replacing
def test_a_failure_before_or_during_the_replaces_changes_nothing(app, setup, dialogs, monkeypatch,
                                                                 previous, name, n):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    if previous:
        assert _send(w) is not None
        fig.legend = "second version"
    before = _state(w, path)
    _fail_nth(monkeypatch, name, n, path.parent)
    assert _send(w) is None
    assert dialogs[-1][:2] == ("critical", "Send error") and "injected failure" in dialogs[-1][2]
    assert _state(w, path) == before
    assert _leftovers(path.parent) == []


@pytest.mark.parametrize("previous", [False, True], ids=["new", "replacing"])
def test_a_folder_sync_failure_after_the_replaces_keeps_the_new_files(app, setup, dialogs,
                                                                      monkeypatch, previous):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    if previous:
        assert _send(w) is not None
        fig.legend = "second version"
    n = len(w.project.operation_log)
    _fail_nth(monkeypatch, "_fsync_dir", 1, path.parent)
    result = _send(w)
    assert result is not None and result.sync_warning == X.SYNC_WARNING
    assert dialogs[-1] == ("warning", "Send to Pyblication", X.SYNC_WARNING)
    new = w.project.operation_log[n:]
    assert [e.operation for e in new] == ["export.figure"]
    assert new[0].new_value["files"][0]["sha256"] == sha256_file(path)       # the new file stays
    assert new[0].new_value["sidecar"]["sha256"] == sha256_file(_sidecar(path))
    assert _leftovers(path.parent) == []


def test_hard_link_unavailable_falls_back_to_a_copy(app, setup, dialogs, monkeypatch):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    assert _send(w) is not None
    monkeypatch.setattr(X.os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError("no links")))
    fig.legend = "second version"
    before = _state(w, path)
    _fail_nth(monkeypatch, "replace", 2, path.parent)                # PDF replace fails
    assert _send(w) is None
    assert _state(w, path) == before and _leftovers(path.parent) == []


def test_sidecar_lands_before_the_pdf(app, setup, dialogs, monkeypatch):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    order = []
    real = os.replace

    def spy(src, dst, *a, **k):
        if Path(dst).parent == path.parent:
            order.append(Path(dst).name)
        return real(src, dst, *a, **k)
    monkeypatch.setattr(X.os, "replace", spy)
    assert _send(w) is not None
    assert order == ["cells.pdf.provenance.json", "cells.pdf"]


# =========================================================== overwrite guard
def test_a_foreign_file_is_never_overwritten(app, setup, dialogs):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    path.write_bytes(b"%PDF-1.4 someone else's panel")
    asked = []
    before = _state(w, path)
    assert _send(w, confirm=lambda i: asked.append(i) or True) is None
    assert asked == []                                  # refused before the consistency dialog
    assert dialogs == [("warning", "Not sent to Pyblication",
                        f"{path} exists and wasn't exported from this project; not overwritten.")]
    assert _state(w, path) == before


def test_an_export_of_another_project_is_never_overwritten(app, setup, dialogs, workspace,
                                                           mm_tiff):
    w, fig, path = setup
    other = workspace.create_project("Other")
    ref = next(iter(w.project.images.values())).model_copy(deep=True)
    other.images[ref.id] = ref
    ofig = create_figure(other, "O")
    FigureEditor(other, ofig, lambda: None).add_images([ref])
    renderer = PanelRenderer(lambda r: workspace.resolve_image_path(other, r))
    X.export_figure(workspace, other, ofig, renderer, path, X.ExportSettings("pdf"))
    renderer.close()
    workspace.save_project(other)
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    before = _state(w, path)
    assert _send(w) is None
    assert "wasn't exported from this project" in dialogs[-1][2]
    assert _state(w, path) == before


def test_a_change_between_render_and_replace_is_never_overwritten(app, setup, dialogs,
                                                                  monkeypatch):
    w, fig, path = setup
    w.enable_send_to_pyblication(w.project.project.id, fig.id, path)
    assert _send(w) is not None
    fig.legend = "second version"
    real = X._fsync_file

    def meanwhile(p):
        if Path(p).name == ".cells.pdf.part":
            path.write_bytes(b"%PDF-1.4 written by someone else meanwhile")
        return real(p)
    monkeypatch.setattr(X, "_fsync_file", meanwhile)
    n = len(w.project.operation_log)
    side = _sidecar(path).read_bytes()
    assert _send(w) is None
    assert dialogs[-1] == ("warning", "Not sent to Pyblication",
                           f"{path} changed while sending; not overwritten.")
    assert path.read_bytes() == b"%PDF-1.4 written by someone else meanwhile"
    assert _sidecar(path).read_bytes() == side
    assert len(w.project.operation_log) == n and _leftovers(path.parent) == []


# ================================================= normal export unchanged
def test_the_export_dialog_path_writes_directly_as_before(app, setup, dialogs, monkeypatch,
                                                          tmp_path):
    w, _fig, _path = setup
    out = tmp_path / "normal"
    out.mkdir()

    def no_replace(src, dst, *a, **k):
        if Path(dst).parent == out:
            raise AssertionError("normal export must not stage")
        return os.replace(src, dst, *a, **k)
    monkeypatch.setattr(X, "part_path", lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(X, "_install", lambda *a, **k: (_ for _ in ()).throw(AssertionError()))
    statuses = []
    w.figures_tab.status_message.connect(statuses.append)
    result = w.figures_tab.export_figure(out / "fig.pdf", X.ExportSettings("pdf"),
                                         confirm=lambda i: True)
    assert result is not None and result.sync_warning is None
    assert sorted(f.name for f in out.iterdir()) == ["fig.pdf", "fig.pdf.provenance.json"]
    e = w.project.operation_log[-1]
    assert e.new_value["files"] == [{"path": str(out / "fig.pdf"),
                                     "sha256": sha256_file(out / "fig.pdf")}]
    assert statuses[-1].startswith("Exported 1 file + fig.pdf.provenance.json")
    assert dialogs == []


# ==================================================================== plugin
def test_open_project_send_builds_the_command(tmp_path):
    ws = tmp_path / "ws"
    pj = ws / "projects" / "p1" / "project.json"
    with patch.object(plugin.subprocess, "Popen") as popen:
        plugin.open_project_send("p1", str(pj), "/pyb/panels/cells.pdf",
                                 {"figure": {"id": "f1", "name": "Fig"}})
    (cmd,), kwargs = popen.call_args
    assert cmd == [sys.executable, "-m", "pycrograph", "--project", "p1",
                   "--export-to", "/pyb/panels/cells.pdf", "--figure", "f1"]
    assert kwargs["env"][paths.WORKSPACE_ENV] == str(ws)
    assert kwargs["start_new_session"] is True and kwargs["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("provenance", [None, {}, {"figure": None}, {"figure": {"id": ""}},
                                        {"figure": {"name": "no id"}}, {"figure": {"id": 3}}])
def test_open_project_send_needs_a_figure_id(provenance):
    with patch.object(plugin.subprocess, "Popen") as popen:
        with pytest.raises(ValueError, match="figure id"):
            plugin.open_project_send("p1", None, "/pyb/panels/cells.pdf", provenance)
    popen.assert_not_called()


def test_describe_lists_open_project_send_and_open_project_is_unchanged():
    d = plugin.describe()
    assert d["open_project_send"] is plugin.open_project_send and d["protocol"] == 1
    with patch.object(plugin.subprocess, "Popen") as popen:
        plugin.open_project("p1", None)
    assert popen.call_args.args[0] == [sys.executable, "-m", "pycrograph", "--project", "p1"]
