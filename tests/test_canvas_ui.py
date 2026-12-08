# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""The canvas on screen and the fit height measured with Qt (offscreen):
page sheet, shade, outline, guides and handles (editor only, never in an
export), panning and the rubber band over the sheet, a fit height that
follows what Qt draws (nothing cut at the bottom), re-fits, and scaling
the content to the panel."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402

from canvas_fixtures import app_instance, drag, window_with_figure  # noqa: E402
from pycrograph import canvas as CV  # noqa: E402
from pycrograph.models import PanelLabel  # noqa: E402
from pycrograph.ui import content_extent  # noqa: E402
from pycrograph.ui.figure_canvas import CANVAS_ROLE_KEY  # noqa: E402
from pycrograph.ui.panel_handle import HEIGHT, WIDTH, PanelEdgeHandle, snap_mm  # noqa: E402
from pycrograph.ui.scene_builder import export_scene  # noqa: E402


@pytest.fixture
def app():
    return app_instance()


@pytest.fixture
def setup(app, workspace, mm_tiff, stk_tc):
    w, ids, panels = window_with_figure(workspace, [mm_tiff, stk_tc])
    w.resize(1400, 900)
    app.processEvents()
    yield w, ids, panels
    w.close()


def roles(scene) -> dict[str, list]:
    out: dict[str, list] = {}
    for it in scene.items():
        r = it.data(CANVAS_ROLE_KEY)
        if r:
            out.setdefault(r, []).append(it)
    return out


def blank_below(scene, figure, extra_mm=20.0, px_per_mm=20) -> bool:
    """Nothing drawn in the strip just below the panel (what a fit height
    would cut): rendered at px_per_mm, every pixel is the background."""
    w, h = figure.page.size_mm
    img = QImage(int(w * px_per_mm), int(extra_mm * px_per_mm), QImage.Format_RGB32)
    img.fill(QColor("#123456"))
    p = QPainter(img)
    scene.render(p, QRectF(0, 0, img.width(), img.height()), QRectF(0, h, w, extra_mm))
    p.end()
    colours = {img.pixel(x, y) for x in range(0, img.width(), 2) for y in range(img.height())}
    return colours == {QColor("#123456").rgb()}


def lowest_drawn_mm(scene, figure, px_per_mm=10) -> float:
    """The lowest row with anything drawn on it, in mm from the top."""
    w, h = figure.page.size_mm
    tall = h + 30
    img = QImage(int(w * px_per_mm), int(tall * px_per_mm), QImage.Format_RGB32)
    img.fill(QColor("#123456"))
    p = QPainter(img)
    scene.render(p, QRectF(0, 0, img.width(), img.height()), QRectF(0, 0, w, tall))
    p.end()
    bg = QColor("#123456").rgb()
    for y in range(img.height() - 1, -1, -1):
        if any(img.pixel(x, y) != bg for x in range(0, img.width(), 2)):
            return (y + 1) / px_per_mm
    return 0.0


# ======================================================== editor-only items
def test_canvas_items_on_screen_only(setup):
    w, _ids, _panels = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    scene = tab.canvas.figure_scene
    r = roles(scene)
    assert set(r) == {"page_sheet", "panel_shade", "guide", "guide_label", "panel_outline",
                      "panel_handle"}
    assert r["page_sheet"][0].rect() == QRectF(0, 0, 183, 170)              # the page
    assert r["panel_outline"][0].rect() == QRectF(0, 0, *fig.page.size_mm)  # the panel
    guides = sorted(round(g.line().x1(), 3) for g in r["guide"])
    assert guides == [89.0, 120.0, 136.0, 180.0]          # Nature's other widths (< 183)
    assert [h.axis for h in r["panel_handle"]] == [WIDTH]  # fit: no bottom handle
    for item in (it for items in r.values() for it in items):
        if not isinstance(item, PanelEdgeHandle):
            assert item.acceptedMouseButtons() == Qt.NoButton
    exp = export_scene(w.project, fig, tab.renderer)
    assert roles(exp) == {}                                 # never in an export
    assert not any(it.data(CANVAS_ROLE_KEY) for it in exp.items())


def test_fixed_height_has_two_handles_read_only_none_several_pages_no_sheet(setup):
    w, _ids, _panels = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    assert tab.set_page(fig.page.model_copy(update={"height_mode": "fixed", "height_mm": 100.0}))
    assert sorted(h.axis for h in roles(tab.canvas.figure_scene)["panel_handle"]) == \
        [HEIGHT, WIDTH]
    tab.is_read_only = lambda: True
    tab.refresh()
    assert "panel_handle" not in roles(tab.canvas.figure_scene)
    assert "page_sheet" in roles(tab.canvas.figure_scene)
    tab.is_read_only = lambda: False
    assert tab.set_page(fig.page.model_copy(update={"n_pages": 2}))
    assert roles(tab.canvas.figure_scene) == {}


def test_rubber_band_and_pan_work_over_the_sheet(setup, app):
    w, _ids, (pa, pb) = setup
    tab = w.figures_tab
    view = tab.canvas
    view.fit_pages()
    fig = tab.current_figure()
    h = fig.page.size_mm[1]
    assert h < 150                                          # room on the sheet below the panel
    view.select_ids([])
    # From the shaded sheet below the panel up over both panels: a rubber band.
    drag(view, QPointF(fig.page.size_mm[0] - 2, 160), QPointF(1, 1))
    assert set(view.selected_ids()) == {pa.id, pb.id}
    view.zoom_by(4)
    v0 = view.verticalScrollBar().value()
    drag(view, QPointF(100, 150), QPointF(100, 120), button=Qt.MiddleButton)
    assert view.verticalScrollBar().value() != v0           # panned over the sheet


def test_handle_drag_is_one_gesture_in_half_mm_steps(setup, app):
    w, _ids, _panels = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    [handle] = roles(tab.canvas.figure_scene)["panel_handle"]
    assert snap_mm(120.26) == 120.5 and snap_mm(3) == 10.0
    n = len(w.project.operation_log)
    handle.begin_drag()
    handle.drag_to(QPointF(150.2, 40))
    handle.drag_to(QPointF(160.3, 40))                      # nothing logged while dragging
    assert len(w.project.operation_log) == n and fig.page.size_mm[0] == 183
    handle.finish_drag()
    app.processEvents()                                     # applied after the event returns
    assert fig.page.size_mm[0] == 160.5
    [e] = [e for e in w.project.operation_log[n:]]
    assert (e.operation, e.target_type, e.field) == ("figure.page.set", "figure", "page.width_mm")
    assert e.note == "Panel width dragged to 160.5 mm."
    assert tab.current_editor().history.undo_label == "Resize panel width"


# ======================================================== fit, measured
def test_nothing_is_cut_at_the_bottom(setup):
    """Stacked bottom labels and a long vertical label on a short panel:
    the fit height is what Qt draws, so the export has nothing below it."""
    w, _ids, (pa, pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    tab.canvas.select_ids([pb.id])
    for text in ("first line below", "second line below", "third, larger"):
        tab.add_label(text, "bottom", font_size_pt=12 if "third" in text else None)
    tab.canvas.select_ids([pa.id])
    tab.add_label("a long vertical label that is much longer than its panel", "left-vertical")
    est = CV.fit_height(fig, CV.estimated_extents(fig))
    measured = CV.fit_height(fig, content_extent.measure(w.project, fig))
    assert fig.page.height_mm == pytest.approx(measured, abs=1e-6)
    assert measured > est                                   # the estimate would have cut
    vertical = max(content_extent.measure(w.project, fig)[pa.id][3], 0)
    assert vertical > pa.y_mm + pa.height_mm                # below its own panel
    scene = export_scene(w.project, fig, tab.renderer)
    assert blank_below(scene, fig)
    # ... and the height is tight: the glyphs reach to within 1.5 mm of it.
    assert fig.page.height_mm - lowest_drawn_mm(scene, fig) < 1.5


def test_fit_follows_add_move_delete_undo_redo_as_drawn(setup, app):
    """Through the window (the Qt measurer): a stack of bottom labels on the
    lowest panel, then add, move and delete panels, undo and redo. After each
    step the height is what Qt draws, the screen outline follows, and the
    panels' top-left corners never moved except where the user moved them."""
    w, ids, (pa, pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    tab.canvas.select_ids([pa.id])
    tab.add_label("one", "bottom")
    tab.add_label("two", "bottom")

    def check():
        app.processEvents()                     # a canvas move syncs its items next turn
        measured = CV.fit_height(fig, content_extent.measure(w.project, fig))
        assert fig.page.height_mm == pytest.approx(measured, abs=1e-6)
        outline = roles(tab.canvas.figure_scene)["panel_outline"][0]
        assert outline.rect().height() == pytest.approx(fig.page.height_mm)
        return fig.page.height_mm

    h_labels = check()
    assert h_labels > pa.y_mm + pa.height_mm                     # the labels count
    [pc] = w.add_to_figure([ids[0]])                              # add
    h_added = check()
    assert h_added == pytest.approx(max(h_labels, pc.y_mm + pc.height_mm), abs=1e-6)
    corners = {p.id: (p.x_mm, p.y_mm) for p in fig.panels}
    low = h_added + 10.0
    tab._on_geometry_commit({pc.id: (pc.x_mm, low, pc.width_mm, pc.height_mm)},
                            "figure.panel.move")                  # move below everything
    h_moved = check()
    assert h_moved == pytest.approx(low + pc.height_mm, abs=1e-3)
    assert {p.id: (p.x_mm, p.y_mm) for p in fig.panels if p.id != pc.id} == \
        {k: v for k, v in corners.items() if k != pc.id}          # nothing else moved
    tab.canvas.select_ids([pc.id])
    assert tab.delete_selected() == 1                             # delete
    assert check() == pytest.approx(h_labels, abs=1e-6)
    tab.undo()                                                    # the panel is back
    assert check() == pytest.approx(h_moved, abs=1e-6)
    tab.redo()                                                    # deleted again
    assert check() == pytest.approx(h_labels, abs=1e-6)
    tab.undo()
    tab.undo()                                                    # before the move
    assert check() == pytest.approx(h_added, abs=1e-6)
    tab.redo()                                                    # the move again
    assert check() == pytest.approx(h_moved, abs=1e-6)
    fits = [e for e in w.project.operation_log if e.target_type == "figure"
            and e.field == "page.height_mm"]
    assert fits and all(e.operation != "figure.page.fit" for e in fits)  # inside each gesture


def test_label_edits_move_the_fit_height_and_the_canvas_follows(setup):
    w, _ids, (pa, _pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    h0 = fig.page.height_mm
    tab.canvas.select_ids([pa.id])
    tab.add_label("below", "bottom")
    h1 = fig.page.height_mm
    assert h1 > h0
    outline = roles(tab.canvas.figure_scene)["panel_outline"][0]
    assert outline.rect().height() == pytest.approx(h1)     # the screen follows
    tab.undo()
    assert fig.page.height_mm == pytest.approx(h0)
    tab.redo()
    assert fig.page.height_mm == pytest.approx(h1)


def test_opening_or_showing_never_writes(setup, workspace, app):
    """A fit figure whose stored height differs from what this computer
    measures (fonts differ between computers): opening and displaying it
    leave project.json and the log as they were."""
    w, _ids, _panels = setup
    pid = w.project.project.id
    fid = w.figures_tab.current_figure().id
    w.close()
    path = workspace.project_json(pid)
    d = json.loads(path.read_text())
    d["figures"][0]["page"]["height_mm"] = 99.0              # not what is measured here
    path.write_text(json.dumps(d))
    before = path.read_bytes()
    from pycrograph.ui.main_window import MainWindow
    w2 = MainWindow(workspace, auto_open=False)
    w2.show()
    w2.open_project_by_id(pid)
    w2.show_figure(fid)
    w2.figures_tab.refresh()
    w2.figures_tab.run_checks()
    app.processEvents()
    assert path.read_bytes() == before
    assert w2.figures_tab.current_figure().page.height_mm == 99.0
    w2.close()


def test_a_key_value_edit_refits_the_figures_using_the_image(setup):
    w, ids, (pa, _pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    tab.canvas.select_ids([pa.id])
    tab.add_label("[kv:Condition]", "left-vertical")
    h0 = fig.page.height_mm
    depth = len(tab.current_editor().history._undo)
    w._on_annotation(pa.image_id, "key_values",
                     {"Condition": "a very long condition name, longer than the panel itself"})
    assert fig.page.height_mm > h0
    e = w.project.operation_log[-1]
    assert (e.operation, e.note) == ("figure.page.fit", "re-fitted: image key_values changed")
    assert len(tab.current_editor().history._undo) == depth          # not an undo step


LONG = "a very long value, much longer than the panel is tall, so it sticks out"


def _refit_case(w, pa, token):
    """A left-vertical label showing `token` on the first panel; returns
    (figure, height before, undo depth, log length)."""
    tab = w.figures_tab
    fig = tab.current_figure()
    tab.canvas.select_ids([pa.id])
    tab.add_label(token, "left-vertical")
    return fig, fig.page.height_mm, len(tab.current_editor().history._undo), \
        len(w.project.operation_log)


def _assert_refitted(w, fig, h0, depth, n, note):
    tab = w.figures_tab
    assert fig.page.height_mm > h0
    assert fig.page.height_mm == pytest.approx(
        CV.fit_height(fig, content_extent.measure(w.project, fig)), abs=1e-6)
    fits = [e for e in w.project.operation_log[n:] if e.operation == "figure.page.fit"]
    assert [(e.target_id, e.note) for e in fits] == [(fig.id, note)]       # one entry
    assert len(tab.current_editor().history._undo) == depth                # not an undo step
    saved = json.loads(w.ws.project_json(w.project.project.id).read_text())
    assert saved["figures"][0]["page"]["height_mm"] == fig.page.height_mm  # saved


def test_a_stain_edit_refits(setup):
    """Through the Library inspector's stain field (_on_stain)."""
    w, _ids, (pa, _pb) = setup
    fig, h0, depth, n = _refit_case(w, pa, "[channels]")
    w._on_image_selected(pa.image_id)
    w._on_stain(0, LONG)
    _assert_refitted(w, fig, h0, depth, n, "re-fitted: image channel_stains changed")


def test_a_tag_edit_refits(setup):
    w, _ids, (pa, _pb) = setup
    fig, h0, depth, n = _refit_case(w, pa, "[tags]")
    w._on_annotation(pa.image_id, "tags", [LONG])
    _assert_refitted(w, fig, h0, depth, n, "re-fitted: image tags changed")


def test_a_dataset_rename_refits(setup, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    w, _ids, (pa, _pb) = setup
    fig, h0, depth, n = _refit_case(w, pa, "[dataset]")
    [ds] = [d for d in w.project.datasets if pa.image_id in d.image_ids]
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (LONG, True)))
    w._on_context_action("rename_dataset", "dataset", ds.id)
    _assert_refitted(w, fig, h0, depth, n, "re-fitted: dataset renamed")


def test_a_fixed_figure_and_read_only_are_never_refitted(setup):
    w, _ids, (pa, _pb) = setup
    tab = w.figures_tab
    fig, h0, _depth, n = _refit_case(w, pa, "[tags]")
    assert tab.set_page(fig.page.model_copy(update={"height_mode": "fixed"}))
    n = len(w.project.operation_log)
    w._on_annotation(pa.image_id, "tags", [LONG])
    assert fig.page.height_mm == pytest.approx(h0)
    assert not [e for e in w.project.operation_log[n:] if e.operation == "figure.page.fit"]


def test_the_plane_axis_of_an_image_in_a_figure_cannot_change(app, workspace, mm_tiff,
                                                             data_dir, monkeypatch):
    """The plane axis hook has nothing to refit: the change is refused for
    an image any figure uses (storage.set_plane_axis), so its labels and the
    fit height stay as they are."""
    from PySide6.QtWidgets import QMessageBox
    from synth import write_metamorph_planes
    tl = write_metamorph_planes(data_dir / "timelapse.tif", [1234.5] * 5)   # generic axis
    w, _ids, (_pa, pb) = window_with_figure(workspace, [mm_tiff, tl])
    try:
        fig = w.figures_tab.current_figure()
        w.figures_tab.canvas.select_ids([pb.id])
        w.figures_tab.add_label("[time] [z]", "bottom")
        shown = []
        monkeypatch.setattr(QMessageBox, "warning",
                            staticmethod(lambda *a, **k: shown.append(a[1:3])))
        w._on_image_selected(pb.image_id)
        combo = w.plane_axis_combo
        other = next(i for i in range(combo.count()) if i != combo.currentIndex())
        h0, n = fig.page.height_mm, len(w.project.operation_log)
        w._on_plane_axis_chosen(other)
        assert shown and "is used in" in shown[0][1]
        assert fig.page.height_mm == h0 and len(w.project.operation_log) == n
    finally:
        w.close()


def test_export_refits_first(setup, tmp_path):
    w, _ids, (pa, _pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    pa.labels.append(PanelLabel(text="added outside the editor", position="bottom"))
    stale = fig.page.height_mm
    from pycrograph.export import ExportSettings
    result = tab.export_figure(tmp_path / "f.pdf", ExportSettings("pdf"), confirm=lambda i: True)
    assert result is not None and fig.page.height_mm > stale
    e = w.project.operation_log[-1]
    assert e.operation == "export.figure"
    assert e.new_value["panel"]["computed_height_mm"] == round(fig.page.height_mm, 2)
    assert any(x.operation == "figure.page.fit" for x in w.project.operation_log[-3:])


@pytest.mark.parametrize("stored", ["migrated-custom", "custom-fit-panel"])
def test_page_setup_accepted_unchanged_writes_nothing(setup, monkeypatch, stored):
    """An existing Custom figure (as migrated from format 5, or with its own
    panel), reopened in Page setup and accepted: no log entry, no undo step,
    project.json byte for byte the same."""
    from PySide6.QtWidgets import QDialog
    from pycrograph.models import PagePreset, PageSetup
    from pycrograph.ui import page_setup
    w, _ids, _panels = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    preset = PagePreset(name="Custom", width_mm=250.0, max_height_mm=120.125,
                        font_size_pt=7.0, min_line_pt=0.25)
    if stored == "migrated-custom":
        page = PageSetup(preset=preset, width_mm=250.0, height_mm=120.125, height_mode="fixed")
    else:
        page = PageSetup(preset=preset, width_mm=133.333, height_mm=fig.page.height_mm,
                         height_mode="fit")
    assert tab.set_page(page, ask_scale=lambda k: False)
    path = w.ws.project_json(w.project.project.id)
    before = path.read_bytes()
    n, depth = len(w.project.operation_log), len(tab.current_editor().history._undo)
    monkeypatch.setattr(page_setup.PageSetupDialog, "exec", lambda self: QDialog.Accepted)
    tab.page_setup_dialog()
    assert fig.page == page.model_copy(update={"height_mm": fig.page.height_mm})
    assert len(w.project.operation_log) == n
    assert len(tab.current_editor().history._undo) == depth
    assert path.read_bytes() == before


# ======================================================== scale content
def test_scale_offered_when_a_narrower_panel_would_cut(setup):
    w, _ids, (pa, pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    right = max(p.x_mm + p.width_mm for p in fig.panels)
    asked = []
    crops = [p.crop for p in fig.panels]
    depth = len(tab.current_editor().history._undo)
    assert tab.resize_panel("width", 60.0, ask_scale=lambda k: asked.append(k) or True)
    [k] = asked
    assert k is not None and k < 60.0 / right + 1e-6
    assert fig.page.size_mm[0] == 60.0
    box = CV.content_box(fig, content_extent.measure(w.project, fig))
    assert box[2] <= 60.0 + 1e-6 and box[0] >= -1e-6          # fits now
    assert [p.crop for p in fig.panels] == crops              # crops unchanged
    assert len(tab.current_editor().history._undo) == depth + 1     # one gesture
    tab.undo()
    assert fig.page.size_mm[0] == 183.0 and max(p.x_mm + p.width_mm for p in fig.panels) == right


def test_size_only_and_cancel(setup):
    w, _ids, _panels = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    xs = [(p.x_mm, p.width_mm) for p in fig.panels]
    assert not tab.resize_panel("width", 50.0, ask_scale=lambda k: None)     # cancel
    assert fig.page.size_mm[0] == 183.0
    assert tab.resize_panel("width", 50.0, ask_scale=lambda k: False)        # size only
    assert fig.page.size_mm[0] == 50.0 and [(p.x_mm, p.width_mm) for p in fig.panels] == xs
    assert tab.resize_panel("width", 183.0, ask_scale=lambda k: pytest.fail("not cut"))


def test_scale_accounts_for_labels_on_any_panel(setup):
    """Labels keep their size: the factor fits what is measured after
    scaling, whichever panel's label sticks out most."""
    w, _ids, (pa, pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    tab.canvas.select_ids([pb.id])                            # the right panel
    tab.add_label("a top label much wider than its own panel, sticking out right", "top")
    k = tab.scale_content_to_panel()
    assert k is not None and k > 1                            # 183 mm: room to grow
    box = CV.content_box(fig, content_extent.measure(w.project, fig))
    assert box[2] <= fig.page.size_mm[0] + 1e-6
    narrower = CV.fit_scale(fig, tab.measure, 80.0, None)
    fig80 = CV.scaled_copy(fig, narrower)
    assert CV.content_box(fig80, tab.measure(fig80))[2] <= 80.0 + 1e-6
    right = max(p.x_mm + p.width_mm for p in fig.panels)
    assert narrower < 80.0 / right - 0.01                     # the label, not the panel, limits
    slightly_more = CV.scaled_copy(fig, narrower * 1.01)
    assert CV.content_box(slightly_more, tab.measure(slightly_more))[2] > 80.0


def test_no_factor_fits_and_overlaps_are_reported(setup):
    w, _ids, (pa, pb) = setup
    tab = w.figures_tab
    fig = tab.current_figure()
    statuses = []
    tab.status_message.connect(statuses.append)
    tab.canvas.select_ids([pa.id])
    tab.add_label("a very long label on the right of the first panel", "right")
    assert CV.fit_scale(fig, tab.measure, 20.0, None) is None          # labels alone too wide
    asked = []
    assert tab.resize_panel("width", 20.0, ask_scale=lambda k: asked.append(k) or False)
    assert asked == [None]                                              # "no scale fits" asked
    assert tab.resize_panel("width", 183.0)
    tab.scale_content_to_panel()
    assert any("labels now overlap other panels: panel 1 over panel 2" in s for s in statuses)
