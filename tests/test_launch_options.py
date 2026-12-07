# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Launching from Pyblication with the live options (app.apply_launch_options):
the --canvas question (accepted, with or without scaling: one gesture, one
undo step, already in the first preview; declined: nothing changes), the
one "Opened from Pyblication" dialog, and, without the new options, launch
and Export as before."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import pdf_reader as R  # noqa: E402
from live_helpers import Client, build_window, go_live, link_name  # noqa: E402
from pycrograph import app as app_module  # noqa: E402
from pycrograph import export as X  # noqa: E402
from pycrograph.journal_presets import load_catalog  # noqa: E402
from pycrograph.live_link import page_matches, requested_page, resolve_canvas  # noqa: E402
from test_live_link_socket import keep  # noqa: E402

PT = 72 / 25.4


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
def win(app, workspace, mm_tiff, stk_tc, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff, stk_tc], monkeypatch)
    yield w, fig
    w.close()


def _request(name="Nature single column", panel_width=None, panel_height=None, preset=True):
    p = load_catalog().get(name)
    req, problem = resolve_canvas({
        "preset": p.name if preset else None, "page_width_mm": p.width_mm,
        "page_height_mm": p.max_height_mm, "panel_width_mm": panel_width or p.width_mm,
        "panel_height_mm": panel_height})
    assert problem is None
    return req


def _undo_depth(w, fig):
    return len(w.figures_tab.editor_for(fig).history._undo)


class Asker:
    def __init__(self, choice):
        self.choice, self.calls = choice, []

    def __call__(self, text, k):
        self.calls.append((text, k))
        return self.choice


# ======================================================= --canvas accepted
@pytest.mark.parametrize("choice", ["use", "scale"])
def test_accepted_canvas_is_one_gesture_one_undo_and_in_the_first_preview(win, tmp_path, choice,
                                                                          dialogs):
    w, fig = win
    req = _request(panel_width=30)                         # narrower than the content
    assert not page_matches(fig.page, req)
    before_page = fig.page.model_copy(deep=True)
    boxes = [(p.x_mm, p.y_mm, p.width_mm, p.height_mm) for p in fig.panels]
    n, depth = len(w.project.operation_log), _undo_depth(w, fig)
    ask = Asker(choice)
    link, export_to, preview_to = go_live(w, fig, tmp_path, canvas=req, ask=ask)
    (text, k), = ask.calls
    assert k is not None and 0 < k < 1                     # it would cut: scaling offered
    assert "Pyblication asks for this page and panel" in text and "cut off" in text
    assert page_matches(fig.page, req) and fig.page.preset.name == "Nature single column"
    new = w.project.operation_log[n:]
    assert {e.operation for e in new} == {"figure.page.set"}
    assert any(e.note == "Requested by Pyblication at launch" for e in new)
    assert _undo_depth(w, fig) == depth + 1                # one undo step
    scaled = [(p.x_mm, p.y_mm, p.width_mm, p.height_mm) for p in fig.panels]
    assert (scaled != boxes) is (choice == "scale")
    # The first preview already shows it.
    assert link.write_preview()
    (box,) = R.box(preview_to.read_bytes(), b"MediaBox")
    assert box[2] == pytest.approx(req.panel_width_mm * PT, abs=0.01)
    # And it is undone whole.
    w.figures_tab.editor_for(fig).undo()
    assert fig.page == before_page
    assert [(p.x_mm, p.y_mm, p.width_mm, p.height_mm) for p in fig.panels] == boxes
    assert dialogs == []


def test_a_custom_canvas_keeps_the_figures_rules(win, tmp_path):
    w, fig = win
    rules = (fig.page.preset.dpi, fig.page.preset.font_size_pt, fig.page.preset.min_line_pt)
    req, _ = resolve_canvas({"preset": None, "page_width_mm": 250, "page_height_mm": 250,
                             "panel_width_mm": 240, "panel_height_mm": 150})
    ask = Asker("use")
    go_live(w, fig, tmp_path, canvas=req, ask=ask)
    (_text, k), = ask.calls
    assert k is None                                       # nothing cut: no scaling offered
    assert fig.page.preset.name == "Custom" and fig.page.page_mm == (250, 250)
    assert fig.page.size_mm == (240, 150) and not fig.page.fits
    assert (fig.page.preset.dpi, fig.page.preset.font_size_pt, fig.page.preset.min_line_pt) == rules


def test_the_question_says_when_the_label_size_changes(win):
    w, fig = win
    req = _request("Science: 1 column (57 mm)")
    text = w._canvas_question(fig, req, False, None)
    if req.preset.font_size_pt != fig.page.preset.font_size_pt:
        assert "Labels without their own size change from" in text
    if load_catalog().get(fig.page.preset.name) is not None:
        same = _request(fig.page.preset.name)
        assert "Labels without their own size" not in w._canvas_question(fig, same, False, None)


# ======================================================= --canvas declined
def test_declined_canvas_changes_nothing(win, tmp_path, dialogs):
    w, fig = win
    req = _request()
    page = fig.page.model_copy(deep=True)
    n, depth = len(w.project.operation_log), _undo_depth(w, fig)
    project_json = w.ws.project_json(w.project.project.id).read_bytes()
    ask = Asker("keep")
    link, export_to, _p = go_live(w, fig, tmp_path, canvas=req, ask=ask)
    assert len(ask.calls) == 1
    assert fig.page == page and len(w.project.operation_log) == n
    assert _undo_depth(w, fig) == depth
    assert w.ws.project_json(w.project.project.id).read_bytes() == project_json
    assert w.canvas_request_error is None
    c = Client(link.name, wait_attached=lambda: link.client is not None)
    try:
        link.timer.stop()
        assert "canvas_request" not in c.request("status")
        r = keep(w, c)
        assert r["ok"] is True and "canvas_request" not in r
    finally:
        c.close()
    assert dialogs == []


def test_not_asked_when_already_laid_out_so(win, tmp_path):
    w, fig = win
    req = _request()
    w.figures_tab.editor_for(fig).set_page(requested_page(fig.page, req))
    ask = Asker("use")
    go_live(w, fig, tmp_path, canvas=req, ask=ask)
    assert ask.calls == []


def test_a_multi_page_figure_gets_a_canvas_request_error(win, tmp_path):
    w, fig = win
    fig.page.n_pages = 2
    ask = Asker("use")
    link, *_ = go_live(w, fig, tmp_path, canvas=_request(), ask=ask)
    assert ask.calls == [] and fig.page.n_pages == 2
    assert "has 2 pages" in w.canvas_request_error
    assert link._canvas_request() == {"canvas_request": {"ok": False,
                                                         "detail": w.canvas_request_error}}


def test_not_asked_in_read_only(win, tmp_path):
    w, fig = win
    w._set_read_only(w.project.project.id, True)
    ask = Asker("use")
    go_live(w, fig, tmp_path, canvas=_request(), ask=ask)
    assert ask.calls == []


# ======================================================= apply_launch_options
def test_launch_order_question_before_the_link_and_one_dialog(win, tmp_path, monkeypatch, dialogs):
    w, fig = win
    order = []
    real_start = w.start_live_link
    monkeypatch.setattr(w, "offer_requested_canvas",
                        lambda req: order.append(("canvas", w.live_link is None)))
    monkeypatch.setattr(w, "start_live_link",
                        lambda *a: order.append(("link",)) or real_start(*a))
    (tmp_path / "pv").mkdir()
    app_module.apply_launch_options(
        w, w.project.project.id, str(tmp_path / "cells.pdf"), fig.id,
        preview_to=str(tmp_path / "pv" / "cells.pdf"), link=link_name(), canvas=_request(),
        launch_error="--canvas: something ignored.")
    assert order == [("canvas", True), ("link",)]
    assert dialogs == [("warning", "Opened from Pyblication", "--canvas: something ignored.")]
    assert w.live_link is not None and w.live_link.listening


def test_a_canvas_error_goes_to_the_status_bar_not_a_dialog(win, tmp_path, dialogs):
    w, fig = win
    err = "Canvas requested by Pyblication not applied: out of range."
    app_module.apply_launch_options(w, w.project.project.id, str(tmp_path / "cells.pdf"), fig.id,
                                    canvas_error=err)
    assert dialogs == [] and w.canvas_request_error == err
    assert w.statusBar().currentMessage() == err


def test_without_the_options_send_errors_and_live_errors_share_one_dialog(win, dialogs):
    w, _fig = win
    app_module.apply_launch_options(w, w.project.project.id, None, None,
                                    "Keep this version is not available: x.",
                                    launch_error="--preview-to, --link ignored: y.")
    assert dialogs == [("warning", "Opened from Pyblication",
                        "Keep this version is not available: x.\n\n"
                        "--preview-to, --link ignored: y.")]
    assert w.live_link is None and w.figures_tab.keep_target is None


# ======================================================= as before (stage A)
def test_without_the_new_options_launch_and_export_are_as_before(win, tmp_path, dialogs):
    w, fig = win
    pid = w.project.project.id
    app_module.apply_launch_options(w, pid)
    assert w.figures_tab.keep_target is None and w.live_link is None
    assert w.keep_status_label is None and w.live_link_label is None
    assert not w.figures_tab.a_keep.isVisible()
    app_module.apply_launch_options(w, pid, str(tmp_path / "cells.pdf"), fig.id)
    assert w.live_link is None                              # Keep only, no link
    out = tmp_path / "out"
    out.mkdir()
    n = len(w.project.operation_log)
    result = w.figures_tab.export_figure(out / "fig.pdf", X.ExportSettings("pdf"),
                                         confirm=lambda i: True)
    assert result is not None
    assert sorted(f.name for f in out.iterdir()) == ["fig.pdf", "fig.pdf.provenance.json"]
    assert [e.operation for e in w.project.operation_log[n:]
            if e.operation.startswith("export")] == ["export.figure"]
    assert dialogs == []


def test_main_without_the_new_options_runs_as_before(monkeypatch, tmp_path, capsys):
    from pycrograph import main as main_module
    calls = []
    monkeypatch.setattr(app_module, "run", lambda *a, **k: calls.append((a, k)))
    main_module.main([])
    main_module.main(["--project", "p1"])
    pdf = str(tmp_path / "cells.pdf")
    main_module.main(["--project", "p1", "--export-to", pdf, "--figure", "f1"])
    assert calls == [(([],), {}), ((["--project", "p1"],), {"project_id": "p1"}),
                     ((["--project", "p1", "--export-to", pdf, "--figure", "f1"],),
                      {"project_id": "p1", "export_to": pdf, "figure_id": "f1"})]
    assert capsys.readouterr().err == ""
