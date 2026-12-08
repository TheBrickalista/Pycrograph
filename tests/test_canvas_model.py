# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Canvas model: PageSetup.height_mode (format 5 -> 6), page vs panel, the
fit height (pure: FigureEditor with the estimate), records (canvas.py)."""

from __future__ import annotations

import json

import pytest

from pycrograph import canvas as CV
from pycrograph import consistency as C
from pycrograph.figures import FigureEditor, create_figure
from pycrograph.logchain import verify_log_chain
from pycrograph.migrations import migrate_project_dict
from pycrograph.models import PROJECT_FORMAT_VERSION, PagePreset, PageSetup, Panel, PanelLabel
from pycrograph.preferences import Preferences
from pycrograph.storage import register_image


def P(pid, x, y, w=40.0, h=30.0, **kw):
    return Panel(id=pid, image_id="img", x_mm=x, y_mm=y, width_mm=w, height_mm=h, **kw)


# ------------------------------------------------------------------ migration
def test_v5_to_v6_keeps_every_existing_figure_fixed(workspace):
    p = workspace.create_project("Old")
    fig = create_figure(p, "F", PageSetup(width_mm=150, height_mm=120))
    fig.panels.append(P("p1", 3, 4))
    workspace.save_project(p)
    path = workspace.project_json(p.project.id)
    d = json.loads(path.read_text())
    d["project"]["format_version"] = 5
    for f in d["figures"]:
        f["page"].pop("height_mode")
    path.write_text(json.dumps(d))
    out, old = migrate_project_dict(json.loads(path.read_text()))
    assert old == 5 and out["figures"][0]["page"]["height_mode"] == "fixed"
    q = workspace.load_project(p.project.id)
    assert q.project.format_version == PROJECT_FORMAT_VERSION == 6
    page = q.figures[0].page
    assert page.height_mode == "fixed" and page.size_mm == (150.0, 120.0)    # same size
    assert [(x.x_mm, x.y_mm, x.width_mm, x.height_mm) for x in q.figures[0].panels] == \
        [(3.0, 4.0, 40.0, 30.0)]                                             # same layout
    last = q.operation_log[-1]
    assert last.operation == "project.migrate" and (last.old_value, last.new_value) == (5, 6)
    assert verify_log_chain(q).status == "ok"


# ------------------------------------------------------------------ page / panel
def test_page_is_the_preset_and_the_panel_is_size_mm():
    preset = PagePreset(name="Nature double column", width_mm=183, max_height_mm=170)
    page = PageSetup(preset=preset, width_mm=89, height_mm=40)
    assert page.page_mm == (183, 170) and page.size_mm == (89, 40)
    assert page.height_mode == "fixed" and not page.fits
    assert page.model_copy(update={"height_mode": "fit"}).fits
    assert not page.model_copy(update={"height_mode": "fit", "n_pages": 2}).fits
    assert not page.model_copy(update={"height_mode": "fit", "orientation": "landscape"}).fits
    turned = page.model_copy(update={"orientation": "landscape"})
    assert turned.page_mm == (183, 170) and turned.size_mm == (40, 89)       # the panel turns
    assert CV.with_panel_size(turned, width_mm=50).size_mm == (50, 89)


def test_new_figures_fit_and_slides_stay_fixed():
    prefs = Preferences()
    assert prefs.new_page().height_mode == "fit" and prefs.new_page().fits
    prefs.default_preset = "PowerPoint widescreen 16:9 (13.333 x 7.5 in)"
    page = prefs.new_page()
    assert page.orientation == "landscape" and page.height_mode == "fixed"


# ------------------------------------------------------------------ fit (pure)
def _fit_editor(workspace, mm_tiff):
    p = workspace.create_project("Fit")
    ref = register_image(p, mm_tiff)
    fig = create_figure(p, "F", Preferences().new_page())
    saved = []
    return p, ref, fig, FigureEditor(p, fig, lambda: saved.append(1)), saved


def test_fit_follows_the_content_without_moving_it(workspace, mm_tiff):
    p, ref, fig, ed, _saved = _fit_editor(workspace, mm_tiff)
    assert fig.page.height_mm == 170.0                                     # empty: max height
    [a] = ed.add_images([ref], width_mm=40)
    assert fig.page.height_mm == pytest.approx(a.y_mm + a.height_mm)
    n = len(p.operation_log)
    ed.set_geometry({a.id: (5.0, 12.0, a.width_mm, a.height_mm)})
    assert fig.page.height_mm == pytest.approx(12.0 + a.height_mm)
    assert (a.x_mm, a.y_mm) == (5.0, 12.0)                                  # never moved
    entries = p.operation_log[n:]
    assert [e.target_type for e in entries] == ["panel", "figure"]          # one batch
    assert entries[1].field == "page.height_mm"
    band = 2 * CV.L.label_band_mm(fig.page.preset.font_size_pt)
    ed.edit([a.id], lambda q, r: q.labels.extend([PanelLabel(text="x", position="bottom"),
                                                 PanelLabel(text="y", position="bottom")]))
    assert fig.page.height_mm == pytest.approx(12.0 + a.height_mm + band, abs=1e-3)
    ed.undo()
    assert fig.page.height_mm == pytest.approx(12.0 + a.height_mm)
    ed.redo()
    assert fig.page.height_mm == pytest.approx(12.0 + a.height_mm + band, abs=1e-3)
    ed.delete_panels([a.id])
    assert fig.page.height_mm == 170.0
    assert verify_log_chain(p).status == "ok"


def test_a_fixed_height_is_never_touched(workspace, mm_tiff):
    p, ref, fig, ed, _saved = _fit_editor(workspace, mm_tiff)
    fig.page.height_mode = "fixed"
    ed.add_images([ref])
    assert fig.page.height_mm == 170.0


def test_refit_is_logged_but_not_an_undo_step(workspace, mm_tiff):
    p, ref, fig, ed, saved = _fit_editor(workspace, mm_tiff)
    [a] = ed.add_images([ref])
    depth = len(ed.history._undo)
    assert not ed.refit("nothing moved")                                    # no change: no entry
    a.labels.append(PanelLabel(text="below", position="bottom"))             # outside the editor
    n = len(saved)
    assert ed.refit("re-fitted: stains changed")
    e = p.operation_log[-1]
    assert (e.operation, e.field, e.note) == ("figure.page.fit", "page.height_mm",
                                              "re-fitted: stains changed")
    assert len(ed.history._undo) == depth and len(saved) == n + 1


# ------------------------------------------------------------------ records
def test_record_preset_is_a_catalog_name_only_when_it_is_that_entry():
    assert CV.record_preset_name(PagePreset(name="Nature double column")) == "Nature double column"
    assert CV.record_preset_name(PagePreset(name="Custom", width_mm=150)) is None
    assert CV.record_preset_name(PagePreset(name="My lab preset")) is None
    # a snapshot whose sizes no longer match the catalog
    assert CV.record_preset_name(PagePreset(name="Nature double column", width_mm=180)) is None


def test_page_and_panel_records():
    fig = create_figure_like(PageSetup(height_mode="fit", width_mm=89, height_mm=40.254))
    assert CV.page_record(fig) == {"preset": "Nature double column",
                                   "page_width_mm": 183.0, "page_height_mm": 170.0}
    assert CV.panel_record(fig) == {"width_mm": 89.0, "height_mm": None, "height_mode": "fit",
                                    "computed_height_mm": 40.25}
    fig.page.height_mode = "fixed"
    assert CV.panel_record(fig)["height_mm"] == 40.254
    fig.page.n_pages = 2
    assert CV.records(None, fig, []) == {}                                  # multi-page: none


def create_figure_like(page: PageSetup):
    from pycrograph.models import Figure
    return Figure(id="f", name="F", page=page)


# ------------------------------------------------------------------ scale content
import test_inset_groups as G  # noqa: E402
from test_inset_groups import consistent, geometry, one_step, rect  # noqa: E402
from pycrograph import figures as F  # noqa: E402
from pycrograph import insets as I  # noqa: E402


env = G.env                       # the linked-inset fixture (three images, a group of three)


def _state(p, fig):
    return {q.id: (rect(fig, q.id, p.images), q.lock_group, F.locked_state(q)) for q in fig.panels}


@pytest.mark.parametrize("how", ["scale_content", "set_page"])
def test_scaling_keeps_linked_insets_and_lock_groups_consistent_in_one_step(env, how):
    """Linked insets stay one inset repeated (same page size; the size-linked
    member at another pixel size keeps the same µm per page-mm), lock groups
    and every crop are unchanged; one undo step, undone and redone whole."""
    p, fig, ed, refs, (a, b, c), (src, cb, cc) = env
    ed.layout([a.id, b.id], lambda ps, _r: F.lock_panels(ps, p.images, "lock:t"),
              "figure.lock.set", "Lock")
    consistent(p, fig)
    before = _state(p, fig)

    def lock_issues():
        return sorted((i.rule, i.panel_ids) for i in C.check_figure(p, fig)
                      if i.code in ("levels", "channels", "inset_group"))
    issues = lock_issues()
    boxes = {q.id: (q.x_mm, q.y_mm, q.width_mm, q.height_mm) for q in fig.panels}
    k = 0.73
    if how == "scale_content":
        one_step(ed, lambda: ed.scale_content(k))
    else:
        page = CV.with_panel_size(fig.page, width_mm=round(fig.page.size_mm[0] * k, 3))
        one_step(ed, lambda: ed.set_page(page, scale=k))
        assert fig.page.size_mm[0] == page.size_mm[0]
    consistent(p, fig)
    assert geometry(fig, src.id) == geometry(fig, cb.id) == geometry(fig, cc.id)
    assert I.physical_per_mm(fig.panel(cc.id), refs[2]) == \
        pytest.approx(I.physical_per_mm(fig.panel(src.id), refs[0]), rel=1e-6)
    assert _state(p, fig) == before                       # crops, lock groups, levels
    x0, y0 = min(v[0] for v in boxes.values()), min(v[1] for v in boxes.values())
    for q in fig.panels:                                  # every panel, about the top-left
        x, y, w, h = boxes[q.id]
        assert (q.x_mm, q.y_mm) == pytest.approx((x0 + (x - x0) * k, y0 + (y - y0) * k), abs=1e-3)
        assert (q.width_mm, q.height_mm) == pytest.approx((w * k, h * k), abs=1e-3)
    assert lock_issues() == issues                       # no lock or group issue added
    entries = [e for e in p.operation_log if e.operation in ("figure.layout.scale",
                                                             "figure.page.set")]
    assert entries and len({e.entry_hash for e in entries}) == len(entries)
