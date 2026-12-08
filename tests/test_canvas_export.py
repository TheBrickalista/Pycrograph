# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Exports at the exact panel size (PDF MediaBox/TrimBox, SVG width/height),
1:1 text and line sizes, the info page under the new transform, a refused
page box writing nothing, and the canvas records (log entry, sidecar v3,
identify())."""

from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication  # noqa: E402

import pdf_reader as R  # noqa: E402
from pycrograph import canvas as CV  # noqa: E402
from pycrograph import export as X  # noqa: E402
from pycrograph import paths, plugin  # noqa: E402
from pycrograph.figures import FigureEditor, create_figure  # noqa: E402
from pycrograph.models import PageSetup, PanelLabel, Shape  # noqa: E402
from pycrograph.preferences import Preferences  # noqa: E402
from pycrograph.render import PanelRenderer  # noqa: E402
from pycrograph.storage import create_dataset, register_image, set_image_hash, sha256_file  # noqa: E402

PT = 72.0 / 25.4


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def env(app, workspace, mm_tiff, stk_tc, tmp_path, monkeypatch):
    monkeypatch.setenv(paths.WORKSPACE_ENV, str(workspace.root))
    p = workspace.create_project("Exact")
    ds = create_dataset(p, "A")
    refs = [register_image(p, f, ds.id) for f in (mm_tiff, stk_tc)]
    for r in refs:
        set_image_hash(p, r.id, sha256_file(r.path))
    fig = create_figure(p, "Fig 1", Preferences().new_page())       # fit, 183 mm
    ed = FigureEditor(p, fig, lambda: workspace.save_project(p))
    pa, pb = ed.add_images(refs, width_mm=40)
    renderer = PanelRenderer(lambda r: workspace.resolve_image_path(p, r))
    yield p, fig, ed, (pa, pb), renderer, tmp_path / "out"
    renderer.close()


def export(workspace, env, name, fmt="pdf", **kw):
    p, fig, _ed, _panels, renderer, out = env
    res = X.export_figure(workspace, p, fig, renderer, out / name, X.ExportSettings(fmt, **kw))
    workspace.save_project(p)
    return res


def exact(box, w_mm, h_mm):
    return box[:2] == (0.0, 0.0) and box[2] == pytest.approx(w_mm * PT, abs=1e-5) \
        and box[3] == pytest.approx(h_mm * PT, abs=1e-5)


# ======================================================== exact size
@pytest.mark.parametrize("w_mm,h_mm", [(89.0, None), (183.0, None), (47.33, 40.25)])
def test_pdf_page_box_is_the_panel_size(workspace, env, w_mm, h_mm):
    _p, fig, ed, _panels, _r, _out = env
    page = CV.with_panel_size(fig.page, width_mm=w_mm)
    if h_mm is not None:
        page = CV.with_panel_size(page.model_copy(update={"height_mode": "fixed"}), height_mm=h_mm)
    ed.set_page(page)
    w, h = fig.page.size_mm
    data = export(workspace, env, "f.pdf").files[0].read_bytes()
    [media], [trim] = R.box(data, b"MediaBox"), R.box(data, b"TrimBox")
    assert exact(media, w, h) and exact(trim, w, h)
    assert R.xref_is_valid(data)
    assert not re.search(rb"/(CropBox|BleedBox|ArtBox)", data)


def test_several_pages_and_the_info_page_are_exact(workspace, env):
    _p, fig, ed, (pa, pb), _r, _out = env
    ed.set_page(fig.page.model_copy(update={"height_mode": "fixed", "height_mm": 60.0,
                                            "width_mm": 89.0, "n_pages": 2}))
    pb.page = 1
    data = export(workspace, env, "f.pdf", info_page=True).files[0].read_bytes()
    medias, trims = R.box(data, b"MediaBox"), R.box(data, b"TrimBox")
    assert len(medias) >= 3 and len(trims) == len(medias)
    assert all(exact(b, 89.0, 60.0) for b in medias + trims)
    assert R.xref_is_valid(data)


def test_text_and_lines_are_drawn_1_to_1(workspace, env):
    _p, fig, ed, (pa, _pb), _r, _out = env
    pa.labels = [PanelLabel(text="A", position="top-left"),
                 PanelLabel(text="nine and a half", position="bottom", font_size_pt=9.5)]
    pa.shapes = [Shape(id="s1", kind="arrow", points=[(5, 5), (30, 20)], width_pt=0.75)]
    pa.scale_bar.visible = True
    ed.refit("labels added")
    data = export(workspace, env, "f.pdf").files[0].read_bytes()
    sizes = R.text_sizes(data)
    assert any(s == pytest.approx(9.5, abs=0.01) for s in sizes)
    assert any(s == pytest.approx(fig.page.preset.font_size_pt, abs=0.01) for s in sizes)
    widths = R.stroke_widths(data)
    assert widths and min(widths) >= fig.page.preset.min_line_pt - 1e-3     # none cosmetic (0)
    assert any(w == pytest.approx(0.75, abs=1e-3) for w in widths)


def first_ink_mm(pdf_path, page: int, px_per_mm: float = 8.0) -> tuple[float, float]:
    """(left, top) of the first non-white pixel of a rendered PDF page, mm."""
    from PySide6.QtCore import QSize
    from PySide6.QtPdf import QPdfDocument
    doc = QPdfDocument()
    doc.load(str(pdf_path))
    size_pt = doc.pagePointSize(page)
    img = doc.render(page, QSize(round(size_pt.width() / PT * px_per_mm),
                                 round(size_pt.height() / PT * px_per_mm)))
    ink = [(x, y) for y in range(img.height()) for x in range(0, img.width(), 2)
           if img.pixelColor(x, y).alpha() > 128 and img.pixelColor(x, y).lightness() < 200]
    doc.close()
    return min(x for x, _ in ink) / px_per_mm, min(y for _, y in ink) / px_per_mm


def test_the_info_page_looks_as_before(workspace, env):
    """Same margins on the info page under the new painter transform: the
    first text 12 mm from the left and (with the ascent) from the top."""
    _p, fig, _ed, _panels, _r, _out = env
    fig.legend = "Figure 1. Legend line."
    path = export(workspace, env, "f.pdf", info_page=True).files[0]
    left, top = first_ink_mm(path, 1)
    assert left == pytest.approx(12.0, abs=0.5)
    assert 12.0 <= top < 14.0


def test_svg_size_is_exact(workspace, env):
    _p, fig, ed, _panels, _r, _out = env
    ed.set_page(CV.with_panel_size(fig.page.model_copy(update={"height_mode": "fixed"}),
                                   width_mm=47.33, height_mm=40.25))
    svg = export(workspace, env, "f.svg", fmt="svg").files[0].read_text()
    root = re.search(r"<svg[^>]*>", svg).group(0)
    assert 'width="47.33mm"' in root and 'height="40.25mm"' in root


def test_an_existing_fixed_figure_exports_at_the_same_size_and_layout(workspace, env):
    _p, fig, ed, _panels, _r, _out = env
    fig.page = PageSetup(width_mm=183.0, height_mm=170.0)      # as migrated: fixed
    geometry = [(q.x_mm, q.y_mm, q.width_mm, q.height_mm) for q in fig.panels]
    data = export(workspace, env, "f.pdf").files[0].read_bytes()
    assert exact(R.box(data, b"MediaBox")[0], 183.0, 170.0)
    assert fig.page.size_mm == (183.0, 170.0)
    assert [(q.x_mm, q.y_mm, q.width_mm, q.height_mm) for q in fig.panels] == geometry
    # the images sit where they did: top-left panel at the page's top-left
    [first, *_] = [v for page in R.walk(data) for v in page if v[0] == "image"]
    ctm = first[1]
    assert ctm[4] == pytest.approx(0.0, abs=0.05)                              # x = 0 pt
    assert ctm[5] + abs(ctm[3]) == pytest.approx(170.0 * PT, abs=0.05) or \
        ctm[5] == pytest.approx(170.0 * PT, abs=0.05)                         # flush with the top


def test_a_refused_page_box_writes_and_logs_nothing(workspace, env, monkeypatch):
    p, _fig, _ed, _panels, _r, out = env

    def refuse(path, w_pt, h_pt):
        raise X.PdfPageBoxError("CropBox present")

    monkeypatch.setattr(X, "_exact_page_box", refuse)
    n = len(p.operation_log)
    with pytest.raises(X.PdfPageBoxError):
        export(workspace, env, "f.pdf")
    assert len(p.operation_log) == n
    assert not out.exists() or list(out.iterdir()) == []


def test_exact_page_box_refuses_other_boxes_and_mismatched_sizes(tmp_path):
    f = tmp_path / "x.pdf"
    f.write_bytes(b"<< /MediaBox [0 0 100.000000 200.000000] /CropBox [0 0 100 200] >>")
    with pytest.raises(X.PdfPageBoxError):
        X._exact_page_box(f, 99.6, 199.6)
    f.write_bytes(b"<< /MediaBox [0 0 100.000000 200.000000] >> << /MediaBox [0 0 101 200] >>")
    with pytest.raises(X.PdfPageBoxError):
        X._exact_page_box(f, 99.6, 199.6)
    qt = b"<< /MediaBox [0 0 100.000000 200.000000] /TrimBox [0 0 100.000000 200.000000] >>"
    f.write_bytes(qt)
    X._exact_page_box(f, 99.6, 199.6)
    out = f.read_bytes()
    assert len(out) == len(qt)
    assert R.box(out, b"MediaBox") == R.box(out, b"TrimBox") == [(0.0, 0.0, 99.6, 199.6)]
    f.write_bytes(b"<< /MediaBox [0 0 100 200] >>")                       # no room: refused
    with pytest.raises(X.PdfPageBoxError):
        X._exact_page_box(f, 99.6, 199.6)
    assert f.read_bytes() == b"<< /MediaBox [0 0 100 200] >>"


# ======================================================== records
def test_records_in_the_log_and_sidecar(workspace, env):
    p, fig, _ed, (pa, pb), _r, _out = env
    res = export(workspace, env, "f.pdf")
    e = p.operation_log[-1]
    v = e.new_value
    assert v["canvas"] == {"preset": "Nature double column",
                           "page_width_mm": 183.0, "page_height_mm": 170.0}
    assert v["panel"] == {"width_mm": 183.0, "height_mm": None, "height_mode": "fit",
                          "computed_height_mm": round(fig.page.height_mm, 2)}
    assert "scale" not in v
    imgs = {i["panel_id"]: i for i in v["images"]}
    assert set(imgs) == {pa.id, pb.id}
    assert imgs[pa.id]["image_id"] == pa.image_id
    assert len(imgs[pa.id]["native_px"]) == 2 and imgs[pa.id]["effective_ppi"] > 0
    side = json.loads(res.sidecar.read_text())
    assert side["report_version"] == 3
    assert (side["canvas"], side["panel"], side["images"]) == (v["canvas"], v["panel"], v["images"])
    assert side["canvas_warnings"] == v["warnings"]
    assert isinstance(side["warnings"], list)                                # unchanged (strings)


def test_one_warning_per_code_with_the_panels_listed(workspace, env):
    p, fig, ed, (pa, pb), _r, _out = env
    ed.add_images([p.images[pa.image_id]] * 6, width_mm=25)                            # 8 low-ppi panels
    export(workspace, env, "f.pdf")
    warnings = p.operation_log[-1].new_value["warnings"]
    codes = [w["code"] for w in warnings]
    assert codes.count("low_ppi") == 1 and len(codes) == len(set(codes))
    [low] = [w for w in warnings if w["code"] == "low_ppi"]
    for k in range(1, len(fig.panels) + 1):
        assert f"panel {k} " in low["message"]
    assert all(set(w) == {"code", "message"} for w in warnings)


def test_multi_page_exports_have_no_records(workspace, env):
    p, fig, ed, (_pa, pb), _r, _out = env
    ed.set_page(fig.page.model_copy(update={"height_mode": "fixed", "n_pages": 2}))
    res = export(workspace, env, "f.pdf")
    v = p.operation_log[-1].new_value
    assert not set(v) & {"canvas", "panel", "images", "warnings", "scale"}
    side = json.loads(res.sidecar.read_text())
    assert not set(side) & {"canvas", "panel", "images", "canvas_warnings"}
    prov = plugin.identify(str(res.files[0]))["provenance"]
    assert not set(prov) & set(plugin.CANVAS_RECORD_KEYS)                  # absent, not null


def test_identify_copies_the_records_verbatim(workspace, env):
    p, _fig, _ed, _panels, _r, _out = env
    res = export(workspace, env, "f.pdf")
    v = p.operation_log[-1].new_value
    prov = plugin.identify(str(res.files[0]))["provenance"]
    for key in ("canvas", "panel", "images", "warnings"):
        assert prov[key] == v[key]
    assert "scale" not in prov
