# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""The live preview (--preview-to): written atomically after a successful
save (500 ms later), only when what the figure is drawn from changed; its
own renderer (the screen's cache is untouched); it never changes the
project, the log or the undo stack (a fit height is measured, not stored);
and its layout is Keep's: same page box, text positions and image rects."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication  # noqa: E402

import pdf_reader as R  # noqa: E402
from live_helpers import Client, build_window, go_live, pump, settle  # noqa: E402
from pycrograph import export as X  # noqa: E402
from pycrograph.models import PanelLabel  # noqa: E402
from pycrograph.ui import live_link as UL  # noqa: E402
from test_live_link_socket import keep  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def live(app, workspace, mm_tiff, stk_tc, tmp_path, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff, stk_tc], monkeypatch)
    link, export_to, preview_to = go_live(w, fig, tmp_path)
    yield w, fig, link, export_to, preview_to
    w.close()


def _state(w):
    tab = w.figures_tab
    ed = tab.editor_for(w.figures_tab.keep_figure())
    return (len(w.project.operation_log), w.ws.project_json(w.project.project.id).read_bytes(),
            len(ed.history._undo) if hasattr(ed.history, "_undo") else ed.history.can_undo,
            ed.history.can_redo, w.figures_tab.keep_figure().model_dump_json())


def _edit_label(w, fig, text="edited"):
    ed = w.figures_tab.editor_for(fig)
    pid = fig.panels[0].id
    ed.edit([pid], lambda q, r: q.labels.append(PanelLabel(text=text, position="bottom")))


# ============================================================== writing
def test_the_first_preview_is_written_at_launch(app, workspace, mm_tiff, tmp_path, monkeypatch):
    w, fig = build_window(app, workspace, [mm_tiff], monkeypatch)
    try:
        link, _e, preview_to = go_live(w, fig, tmp_path, start_timer=True)
        assert link.timer.isActive() and link.timer.interval() == UL.PREVIEW_DEBOUNCE_MS
        pump(preview_to.is_file, what="the first preview")
        assert preview_to.read_bytes().startswith(b"%PDF")
        assert link.last_preview["sha256"] and "Live preview" in w.live_link_label.text()
    finally:
        w.close()


def test_a_save_schedules_a_preview(live):
    w, fig, link, _e, preview_to = live
    assert link.write_preview()
    assert not link.timer.isActive()
    _edit_label(w, fig)                                  # a gesture: saved
    assert link.timer.isActive()
    assert link.write_preview()


def test_written_atomically_through_a_part_file(live, monkeypatch):
    w, fig, link, _e, preview_to = live
    replaced = []
    real = os.replace

    def spy(src, dst, *a, **k):
        replaced.append((Path(src).name, Path(dst).name))
        return real(src, dst, *a, **k)
    monkeypatch.setattr(UL.os, "replace", spy)
    assert link.write_preview()
    assert replaced == [(X.part_path(preview_to).name, preview_to.name)]
    assert sorted(f.name for f in preview_to.parent.iterdir()) == [preview_to.name]
    # No sidecar, nothing logged.
    assert not preview_to.with_name(preview_to.name + ".provenance.json").exists()


def test_a_failed_write_leaves_the_previous_preview(live, monkeypatch):
    w, fig, link, _e, preview_to = live
    assert link.write_preview()
    before = preview_to.read_bytes()
    _edit_label(w, fig)

    def boom(*a, **k):
        raise OSError("disk full (injected)")
    monkeypatch.setattr(UL.X, "_fsync_file", boom)
    assert not link.write_preview()
    assert preview_to.read_bytes() == before
    assert sorted(f.name for f in preview_to.parent.iterdir()) == [preview_to.name]
    assert "Live preview not written: disk full" in w.statusBar().currentMessage()


def test_skipped_when_nothing_changed(live):
    w, fig, link, _e, preview_to = live
    assert link.write_preview()
    mtime = preview_to.stat().st_mtime_ns
    w.save()                                             # saved, figure unchanged
    assert not link.write_preview()
    assert preview_to.stat().st_mtime_ns == mtime
    _edit_label(w, fig)
    assert link.write_preview()
    preview_to.unlink()                                  # gone: written again
    assert link.write_preview()


def test_a_keep_does_not_rewrite_an_unchanged_preview(live):
    w, fig, link, export_to, preview_to = live
    assert link.write_preview()
    sha = link.last_preview["sha256"]
    c = Client(link.name, wait_attached=lambda: link.client is not None)
    try:
        assert link.write_preview()                      # (re)connect: forced once
        sha = link.last_preview["sha256"]
        mtime = preview_to.stat().st_mtime_ns
        assert keep(w, c)["ok"] is True
        assert not link.write_preview()                  # logging the Keep changed no figure
        assert preview_to.stat().st_mtime_ns == mtime and link.last_preview["sha256"] == sha
    finally:
        c.close()


def test_a_stain_change_is_a_change(live):
    w, fig, link, _e, _preview_to = live
    assert link.write_preview()
    ref = w.project.images[fig.panels[0].image_id]
    ref.tags = list(ref.tags) + ["new tag"]
    assert link.write_preview()


def test_stopped_while_disconnected_and_forced_on_reconnect(live):
    w, fig, link, _e, preview_to = live
    c = Client(link.name, wait_attached=lambda: link.client is not None)
    link.timer.stop()
    assert link.write_preview()
    c.close()
    pump(lambda: link.client is None, what="disconnect")
    _edit_label(w, fig)
    assert not link.timer.isActive() and not link.write_preview()
    assert "stopped" in w.live_link_label.text()
    mtime = preview_to.stat().st_mtime_ns
    c2 = Client(link.name, wait_attached=lambda: link.client is not None)
    try:
        assert link.timer.isActive()
        link.timer.stop()
        assert link.write_preview() and preview_to.stat().st_mtime_ns != mtime
    finally:
        c2.close()


def test_not_in_read_only(live):
    w, fig, link, _e, preview_to = live
    w._set_read_only(w.project.project.id, True)
    assert not link.write_preview() and not preview_to.exists()
    assert w.live_link_label.text() == "Live preview off (read-only)"
    w._set_read_only(w.project.project.id, False)
    assert link.timer.isActive()


def test_multi_page_or_unrenderable_means_no_write(live, mm_tiff):
    w, fig, link, _e, preview_to = live
    fig.page.n_pages = 2
    assert not link.write_preview() and not preview_to.exists()
    assert "has 2 pages" in w.statusBar().currentMessage()
    fig.page.n_pages = 1
    Path(mm_tiff).unlink()
    link.invalidate()
    assert not link.write_preview() and not preview_to.exists()
    assert w.statusBar().currentMessage().startswith("Live preview not written: ")
    assert sorted(preview_to.parent.iterdir()) == []


# ======================================================= what it changes
def test_the_preview_changes_nothing_in_the_project(live):
    w, fig, link, _e, preview_to = live
    assert fig.page.fits
    measured = fig.page.height_mm
    fig.page.height_mm = measured + 30                   # stale stored fit height
    w.save()
    before = _state(w)
    assert link.write_preview()
    assert _state(w) == before and fig.page.height_mm == measured + 30
    (box,) = R.box(preview_to.read_bytes(), b"MediaBox")
    assert box[3] == pytest.approx(measured / 25.4 * 72, abs=0.01)     # measured, not stored


def test_its_own_renderer_leaves_the_screens_cache(live):
    w, fig, link, _e, _preview_to = live
    assert link.renderer is not w.renderer
    assert link.renderer._cache_size == UL.PREVIEW_CACHE
    w.figures_tab.refresh()
    settle()
    screen = list(w.renderer._cache.keys())
    assert link.write_preview()
    assert list(w.renderer._cache.keys()) == screen
    assert len(link.renderer._cache) >= len(fig.panels)


def test_rasters_are_capped_at_the_presets_dpi(live):
    _w, fig, _link, _e, _p = live
    p = fig.panels[0]
    side = max(p.width_mm, p.height_mm)
    assert UL.preview_max_side(fig, p) == max(16, -(-int(side / 25.4 * fig.page.preset.dpi * 1e6)
                                                   // 1_000_000))


# ======================================================= same layout as Keep
def _layout(pdf: bytes):
    pages = R.walk(pdf)
    texts = sorted((round(v, 2), round(o[0], 2), round(o[1], 2))
                   for page in pages for k, v, o in page if k == "text")
    images = sorted(tuple(round(x, 2) for x in m) for page in pages for k, m, _ in page
                    if k == "image")
    return R.box(pdf, b"MediaBox"), R.box(pdf, b"TrimBox"), texts, images


@pytest.mark.parametrize("edit", ["none", "label", "move", "resize", "page"])
def test_the_preview_has_keeps_layout(live, edit):
    w, fig, link, export_to, preview_to = live
    ed = w.figures_tab.editor_for(fig)
    pid = fig.panels[0].id
    ed.edit([pid], lambda q, r: q.labels.append(PanelLabel(text="A", position="top-left")))
    if edit == "label":
        _edit_label(w, fig, "a longer label below the panel")
    elif edit == "move":
        ed.edit([pid], lambda q, r: setattr(q, "x_mm", q.x_mm + 7.5))
    elif edit == "resize":
        ed.edit([pid], lambda q, r: setattr(q, "width_mm", q.width_mm * 0.8))
    elif edit == "page":
        page = fig.page.model_copy(update={"width_mm": fig.page.width_mm + 12.25})
        ed.set_page(page)
    assert link.write_preview()
    c = Client(link.name, wait_attached=lambda: link.client is not None)
    try:
        link.timer.stop()
        assert keep(w, c)["ok"] is True
    finally:
        c.close()
    preview, kept = _layout(preview_to.read_bytes()), _layout(export_to.read_bytes())
    assert preview[0] == kept[0] and preview[1] == kept[1]            # page box
    assert preview[2] == kept[2] and preview[2]                        # text sizes and positions
    assert len(preview[3]) == len(kept[3]) == len(fig.panels)
    # Image rects: the same placement (the raster inside is capped).
    for a, b in zip(preview[3], kept[3]):
        assert a[4:] == pytest.approx(b[4:], abs=0.05)
