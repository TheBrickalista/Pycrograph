# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
Canvas: the page and the panel of a figure, and what an export records
about them. Pure (no Qt).

# SHARED-CORE candidate (from PysternBlot: pysternblot/canvas.py)

Terms (docs/guide/page-setup.md)
--------------------------------
- **page**: the preset's width × maximum height (`PageSetup.page_mm`): a
  reference drawn on screen, never exported;
- **panel**: `PageSetup.size_mm`: the only thing exported. Its height is
  fixed, or follows the content ("fit": the lowest panel or outside label;
  top and left never move, the content is never moved).

Extents
-------
`Extents` maps a panel id to (left, top, right, bottom) in page mm: the
panel with everything drawn outside it (outside labels, a label or scale
bar wider than the panel). The GUI measures them with Qt, as drawn
(ui/content_extent.py); without Qt `estimated_extents` gives the old
estimate (layout.label_band_mm per outside label line, top / bottom /
vertical labels only).

Records (export.figure log entry, sidecar v3, plugin.identify)
--------------------------------------------------------------
One-page exports only, with PysternBlot's shapes::

    canvas   {preset, page_width_mm, page_height_mm}
    panel    {width_mm, height_mm | null, height_mode, computed_height_mm}
    images   [{panel_id, image_id, native_px: [w, h], effective_ppi}]
    warnings [{code, message}]     one entry per code, panels listed in it

`preset` is the built-in catalog name when the figure's preset is that
catalog entry (same sizes within PAGE_TOL_MM), else null (Custom, a user
preset, or a snapshot the catalog has since corrected). There is no
`scale` key (panels are scaled one by one, not by one factor).
"""

from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Optional

from . import layout as L
from . import viewport as V
from .journal_presets import journal_info, load_catalog
from .models import Figure, PagePreset, PageSetup, Panel, Project
from .render import crop_bounds

PAGE_TOL_MM = 0.01            # a page "is" a preset's page within this (live-link spec)
MIN_FIT_MM = 1.0              # a fit height never goes below this
FIT_STEP_MM = 0.001           # fit heights are rounded UP to this (nothing cut)
WARNING_CODES = ("low_ppi", "too_tall", "too_wide", "content_overflow", "font_out_of_range",
                 "line_too_thin")
# consistency code -> canvas warning code (page_size gives too_wide / too_tall)
CODE_MAP = {"resolution": "low_ppi", "off_page": "content_overflow",
            "font_size": "font_out_of_range", "line_width": "line_too_thin"}

Box = tuple[float, float, float, float]        # left, top, right, bottom (page mm)
Extents = dict[str, Box]
Measure = Callable[[Figure], Extents]


# ------------------------------------------------------------------ extents
def estimated_extents(figure: Figure) -> Extents:
    """Without Qt: each panel plus layout.label_band_mm per outside label line
    above / below it and per vertical label left / right of it (the label's
    length, and plain left / right labels, are not known)."""
    preset = figure.page.preset
    out: Extents = {}
    for p in figure.panels:
        def band(pos: str) -> float:
            return sum(L.label_band_mm(lb.font_size_pt or preset.font_size_pt)
                       for lb in p.labels if lb.position == pos)
        out[p.id] = (p.x_mm - band("left-vertical"), p.y_mm - band("top"),
                     p.x_mm + p.width_mm + band("right-vertical"),
                     p.y_mm + p.height_mm + band("bottom"))
    return out


def content_box(figure: Figure, extents: Extents, page: int = 0) -> Optional[Box]:
    """Union of the panels' extents on `page` (None without panels)."""
    boxes = [extents.get(p.id, (p.x_mm, p.y_mm, p.x_mm + p.width_mm, p.y_mm + p.height_mm))
             for p in figure.panels if p.page == page]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def panels_box(panels: Iterable[Panel]) -> Optional[Box]:
    panels = list(panels)
    if not panels:
        return None
    return (min(p.x_mm for p in panels), min(p.y_mm for p in panels),
            max(p.x_mm + p.width_mm for p in panels), max(p.y_mm + p.height_mm for p in panels))


# --------------------------------------------------------------------- fit
def fit_height(figure: Figure, extents: Extents) -> float:
    """The height a fit panel takes: the bottom of the lowest panel or of
    what is drawn below it, rounded up to FIT_STEP_MM; the preset's maximum
    height for an empty figure."""
    box = content_box(figure, extents)
    if box is None:
        return figure.page.preset.max_height_mm
    h = math.ceil(box[3] / FIT_STEP_MM - 1e-6) * FIT_STEP_MM
    return round(max(h, MIN_FIT_MM), 6)


def apply_fit(figure: Figure, measure: Optional[Measure]) -> bool:
    """Set a fit figure's panel height to its content (PageSetup.fits).
    Returns True if it changed. Fixed heights are never touched."""
    page = figure.page
    if not page.fits:
        return False
    extents = measure(figure) if (measure is not None and figure.panels) else \
        estimated_extents(figure)
    h = fit_height(figure, extents)
    if abs(h - page.height_mm) <= 1e-9:
        return False
    page.height_mm = h
    return True


def with_panel_size(page: PageSetup, width_mm: Optional[float] = None,
                    height_mm: Optional[float] = None) -> PageSetup:
    """A copy of page with the panel's laid-out width and/or height set
    (PageSetup stores the portrait size; landscape swaps them)."""
    w, h = page.size_mm
    w = w if width_mm is None else float(width_mm)
    h = h if height_mm is None else float(height_mm)
    if page.orientation == "landscape":
        w, h = h, w
    return page.model_copy(update={"width_mm": w, "height_mm": h}, deep=True)


def cuts_content(figure: Figure, extents: Extents, width_mm: float,
                 height_mm: Optional[float]) -> bool:
    """Would a panel of width_mm × height_mm (None: fit) cut what is drawn?"""
    box = content_box(figure, extents)
    if box is None:
        return False
    if box[2] > width_mm + 1e-6:
        return True
    return height_mm is not None and box[3] > height_mm + 1e-6


# ------------------------------------------------------------ scale content
def scale_content(panels: Iterable[Panel], k: float) -> None:
    """x, y, width and height of every panel times k about the top-left of
    the panels (that corner stays where it is, so labels left of or above
    the content keep their room); crops unchanged, so linked insets stay one
    inset repeated and lock groups are untouched. Fonts and lines keep their
    pt size."""
    panels = list(panels)
    box = panels_box(panels)
    if box is None:
        return
    x0, y0 = box[0], box[1]
    for p in panels:
        p.x_mm = L._r(x0 + (p.x_mm - x0) * k)
        p.y_mm = L._r(y0 + (p.y_mm - y0) * k)
        p.width_mm = L._r(max(0.5, p.width_mm * k))
        p.height_mm = L._r(max(0.5, p.height_mm * k))


def scaled_copy(figure: Figure, k: float) -> Figure:
    fig = figure.model_copy(deep=True)
    scale_content([p for p in fig.panels if p.page == 0], k)
    return fig


def fit_scale(figure: Figure, measure: Measure, width_mm: float,
              height_mm: Optional[float], iterations: int = 30) -> Optional[float]:
    """The largest factor k (scale_content) at which everything drawn fits a
    panel of width_mm × height_mm (None: fit, only the width counts), by
    bisection on measured content (labels keep their size, so the label
    that sticks out most after scaling may be on any panel). None if even
    the smallest factor does not fit (e.g. labels left of the content)."""
    if not any(p.page == 0 for p in figure.panels):
        return None
    start = content_box(figure, measure(figure))
    # Top and left: what already sticks out there is not this size's doing.
    x_min = min(0.0, start[0]) if start else 0.0
    y_min = min(0.0, start[1]) if start else 0.0

    def fits(k: float) -> bool:
        fig = scaled_copy(figure, k)
        box = content_box(fig, measure(fig))
        if box is None:
            return True
        if box[0] < x_min - 1e-6 or box[1] < y_min - 1e-6 or box[2] > width_mm + 1e-6:
            return False
        return height_mm is None or box[3] <= height_mm + 1e-6

    # Not monotone at tiny factors (a label centred on a tiny panel pokes
    # out above it), so look down from 1 for a factor that fits, then up.
    lo = 1.0
    while not fits(lo):
        lo /= 2
        if lo < 0.02:
            return None
    hi = lo * 2
    while fits(hi):
        if hi >= 64:
            return hi
        lo, hi = hi, hi * 2
    for _ in range(iterations):
        mid = (lo + hi) / 2
        if fits(mid):
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-5:
            break
    return lo


# ------------------------------------------------------------------ records
def record_preset_name(preset: PagePreset) -> Optional[str]:
    """The catalog name when `preset` is that built-in entry (same sizes
    within PAGE_TOL_MM), else None (Custom, a user preset, an old snapshot)."""
    entry = load_catalog().get(preset.name)
    if entry is None:
        return None
    if abs(entry.width_mm - preset.width_mm) > PAGE_TOL_MM or \
            abs(entry.max_height_mm - preset.max_height_mm) > PAGE_TOL_MM:
        return None
    return entry.name


def page_record(figure: Figure) -> dict[str, Any]:
    w, h = figure.page.page_mm
    return {"preset": record_preset_name(figure.page.preset),
            "page_width_mm": float(w), "page_height_mm": float(h)}


def panel_record(figure: Figure) -> dict[str, Any]:
    w, h = figure.page.size_mm
    fit = figure.page.fits
    return {"width_mm": float(w), "height_mm": None if fit else float(h),
            "height_mode": "fit" if fit else "fixed",
            "computed_height_mm": round(float(h), 2)}


def effective_ppi(panel: Panel, project: Project) -> Optional[float]:
    ref = project.images.get(panel.image_id)
    if ref is None:
        return None
    s = ref.metadata.shape
    return V.px_per_mm(panel, s.X, s.Y) * 25.4


def image_records(project: Project, figure: Figure) -> list[dict[str, Any]]:
    out = []
    for p in figure.panels:
        ref = project.images.get(p.image_id)
        if ref is None:
            continue
        s = ref.metadata.shape
        x0, y0, x1, y1 = crop_bounds(p.crop, s.X, s.Y)
        w, h = V.oriented_wh(x1 - x0, y1 - y0, p.rotation_deg)
        out.append({"panel_id": p.id, "image_id": ref.id, "native_px": [int(w), int(h)],
                    "effective_ppi": round(V.px_per_mm(p, s.X, s.Y) * 25.4, 1)})
    return out


def _panel_word(figure: Figure, panel_id: str) -> str:
    k = next((i for i, p in enumerate(figure.panels, start=1) if p.id == panel_id), None)
    p = figure.panel(panel_id)
    return f"{'inset' if p is not None and p.inset_of else 'panel'} {k}" if k else panel_id


def canvas_warnings(project: Project, figure: Figure, issues: Iterable[Any]) -> list[dict[str, str]]:
    """PysternBlot's warning codes from the consistency issues (one entry per
    code, the panels concerned listed in its message), in WARNING_CODES
    order. `issues`: consistency.Issue objects of the figure."""
    preset = figure.page.preset
    name = preset.name
    by_code: dict[str, list[Any]] = {}
    sizes: list[str] = []
    for i in issues:
        if i.code == "page_size":
            sizes.append(i.message)
        elif i.code in CODE_MAP:
            by_code.setdefault(CODE_MAP[i.code], []).append(i)
    out: dict[str, str] = {}
    low = [pid for i in by_code.get("low_ppi", []) for pid in i.panel_ids]
    if low:
        parts = []
        for pid in dict.fromkeys(low):
            p = figure.panel(pid)
            ppi = effective_ppi(p, project) if p is not None else None
            parts.append(f"{_panel_word(figure, pid)} {ppi:.0f} ppi" if ppi else
                         _panel_word(figure, pid))
        out["low_ppi"] = f"Below {preset.dpi} ppi at final size: {', '.join(parts)}."
    if sizes:
        w, h = figure.page.size_mm
        if h > preset.max_height_mm + 1e-6:
            out["too_tall"] = (f"The panel ({h:g} mm) is taller than the {preset.max_height_mm:g} mm "
                               f"maximum height of {name}.")
        if w > preset.width_mm + 1e-6:
            out["too_wide"] = (f"The panel ({w:g} mm) is wider than the page "
                               f"({preset.width_mm:g} mm) of {name}.")
    for code, prefix in (("content_overflow", "Content cut off in exports"),
                         ("font_out_of_range", f"Font sizes outside {name}'s range"),
                         ("line_too_thin", f"Lines thinner than {name}'s "
                                           f"{preset.min_line_pt:g} pt minimum")):
        group = by_code.get(code)
        if group:
            out[code] = f"{prefix}: " + "; ".join(i.message for i in group) + "."
    return [{"code": c, "message": out[c]} for c in WARNING_CODES if c in out]


def records(project: Project, figure: Figure, issues: Iterable[Any]) -> dict[str, Any]:
    """canvas, panel, images, warnings of a one-page export ({} otherwise)."""
    if figure.page.n_pages != 1:
        return {}
    return {"canvas": page_record(figure), "panel": panel_record(figure),
            "images": image_records(project, figure),
            "warnings": canvas_warnings(project, figure, issues)}


# ----------------------------------------------------------------- guides
def publisher_of(preset: PagePreset) -> Optional[str]:
    entry = journal_info(preset.name)
    return entry.publisher if entry is not None else None


def publisher_widths(publisher: Optional[str]) -> list[tuple[float, list[str]]]:
    """The distinct preset widths of a publisher, narrowest first, each with
    the names of its presets (the panel's quick widths and the page guides);
    [] for no or an unknown publisher.
    # SHARED-CORE candidate (from PysternBlot: pysternblot/journal_presets.py publisher_widths)"""
    if not publisher:
        return []
    widths: dict[float, list[str]] = {}
    for p in load_catalog().by_publisher(publisher):
        widths.setdefault(float(p.width_mm), []).append(p.name)
    return sorted(widths.items())
