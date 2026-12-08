# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
Pydantic data model for a Pycrograph project file (project.json).

Hierarchy (logical, OMERO-style — not a mirror of disk folders):

    Project
      ├── datasets: [Dataset]            (each lists image ids; an image may
      │                                    sit in several datasets)
      ├── images: {id: ImageRef}         (raw files registered BY REFERENCE)
      ├── figures: [Figure]              (canvas pages made of Panels)
      └── operation_log: [OperationLogEntry]  (hash-chained, see logchain.py)

Raw pixels are never modified. Everything shown or exported is re-rendered
from the raw file + the display settings stored here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# Bump when the on-disk schema changes incompatibly; storage.load_project
# refuses files with a higher version than it knows.
PROJECT_FORMAT_VERSION = 6   # 2: Figure.page is a PageSetup; 3: InsetStyle region group;
                             # 4: InsetStyle.show_number; 5: ImageRef.plane_axis_override;
                             # 6: PageSetup.height_mode (migrations.py)

Rotation = Literal[0, 90, 180, 270]

# --------------------------------------------------------------------------
# Image metadata (parsed by a reader at import time, stored for display)
# --------------------------------------------------------------------------


class Shape5D(BaseModel):
    """Canonical dimension sizes. Every reader maps its file onto T, Z, C, Y, X."""
    T: int = Field(1, ge=1)
    Z: int = Field(1, ge=1)
    C: int = Field(1, ge=1)
    Y: int = Field(ge=1)
    X: int = Field(ge=1)

    def as_tuple(self) -> tuple[int, int, int, int, int]:
        return (self.T, self.Z, self.C, self.Y, self.X)


class Calibration(BaseModel):
    pixel_size_x: Optional[float] = None   # in `unit` per pixel
    pixel_size_y: Optional[float] = None
    z_step: Optional[float] = None
    unit: str = "um"
    # Where the numbers came from: "metamorph-xml", "stk-uic", "tiff-resolution",
    # "user" or "none". Recorded so provenance can say how a scale bar was derived.
    source: str = "none"

    @property
    def is_calibrated(self) -> bool:
        return bool(self.pixel_size_x) and bool(self.pixel_size_y)


class ChannelInfo(BaseModel):
    """What the file says about one channel (never edited by the user)."""
    index: int = Field(ge=0)
    name: str = ""                          # e.g. MetaMorph _IllumSetting_ "5 TxRed"
    wavelength_nm: Optional[float] = None
    exposure_ms: Optional[float] = None


class ImageMetadata(BaseModel):
    shape: Shape5D
    dtype: Literal["uint8", "uint16"]
    # Significant bits (MetaMorph bits-per-pixel, else dtype width). Sets the
    # saturation ceiling (2**bit_depth - 1) and the levels range.
    bit_depth: int = Field(ge=1, le=16)
    calibration: Calibration = Field(default_factory=Calibration)
    channels: List[ChannelInfo] = Field(default_factory=list)
    objective: Optional[str] = None
    numerical_aperture: Optional[float] = None
    acquisition_time: Optional[str] = None          # ISO 8601, local time as written by the instrument
    # Seconds from the first time point, one per T (None when unknown).
    time_offsets_s: Optional[List[float]] = None
    # Selected raw key/values kept verbatim for provenance and the info panel.
    raw: Dict[str, Any] = Field(default_factory=dict)

    @property
    def full_scale(self) -> int:
        return (1 << self.bit_depth) - 1


# --------------------------------------------------------------------------
# Display settings (display-only, re-applied to raw pixels at every render)
# --------------------------------------------------------------------------


class ChannelSettings(BaseModel):
    index: int = Field(ge=0)
    visible: bool = True
    # Named LUT ("grey", "red", "green", "blue", "cyan", "magenta", "yellow")
    # or a "#RRGGBB" colour. See display.lut_rgb.
    lut: str = "grey"
    black: int = Field(0, ge=0, le=65535)
    white: int = Field(65535, ge=1, le=65535)
    gamma: float = Field(1.0, gt=0)     # same convention as PysternBlot: out = x ** (1/gamma)
    invert: bool = False


class ImageDisplay(BaseModel):
    """Per-image viewing state in the library viewer. Panels copy it."""
    channels: List[ChannelSettings] = Field(default_factory=list)
    t: int = Field(0, ge=0)
    z: int = Field(0, ge=0)
    rotation_deg: Rotation = 0
    flip_horizontal: bool = False
    flip_vertical: bool = False


class SaturationStats(BaseModel):
    """Same fields as PysternBlot's SaturationStats (uint sources only)."""
    max_value: int
    full_scale: int
    saturated_count: int
    total_pixels: int
    saturated_fraction: float
    solid_saturated_count: int   # pixels surviving 3x3 erosion of the mask


# --------------------------------------------------------------------------
# Library: images registered by reference, datasets
# --------------------------------------------------------------------------


class ExtractInfo(BaseModel):
    """This ImageRef reads a LIGHT-archive extract, not the original file:
    an OME-TIFF holding only the planes (t × z × c) and the region (origin,
    size, raw pixels of the ORIGINAL image) that the figures used. The
    ImageRef keeps the original's metadata, shape and SHA-256; the extract
    reader (readers/extract.py) presents it with the original geometry."""
    sha256: str                          # of the extract file itself
    origin_x: int = Field(ge=0)
    origin_y: int = Field(ge=0)
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    t: List[int]
    z: List[int]
    c: List[int]
    source_sha256: Optional[str] = None  # the original raw file (also ImageRef.sha256)
    source_size_bytes: Optional[int] = None
    margin_px: int = 0


class ImageRef(BaseModel):
    id: str
    filename: str
    # Absolute path the image is read from. For an image copied into the
    # project, `stored_relpath` wins and `path` keeps the original location.
    path: str
    original_path: str
    stored_relpath: Optional[str] = None
    # None while the background hash is still running.
    sha256: Optional[str] = None
    size_bytes: int = Field(ge=0)
    mtime_ns: int
    reader: str
    reader_version: str
    imported_utc: str
    metadata: ImageMetadata
    display: ImageDisplay = Field(default_factory=ImageDisplay)

    # User annotations (searchable/filterable in the library)
    tags: List[str] = Field(default_factory=list)
    key_values: Dict[str, str] = Field(default_factory=dict)
    rating: int = Field(0, ge=0, le=5)
    # Free text per channel index, e.g. {0: "anti-Lamin A/C (Alexa 594)"}.
    # The PysternBlot "antibody name per blot" equivalent.
    channel_stains: Dict[int, str] = Field(default_factory=dict)

    # Import-time warnings recorded for the integrity report (8-bit, ...).
    warnings: List[str] = Field(default_factory=list)
    # Set when the image was restored from a light archive (an extract).
    extract: Optional[ExtractInfo] = None
    # User choice for a file's single generic plane axis (tifffile "I"): T or
    # Z. None = the mapping recorded at import (metadata.raw
    # ["tiff.axis_inference"]). Set through storage.set_plane_axis (logged).
    plane_axis_override: Optional[Literal["T", "Z"]] = None


class Dataset(BaseModel):
    id: str
    name: str
    description: str = ""
    image_ids: List[str] = Field(default_factory=list)
    hidden: bool = False


# --------------------------------------------------------------------------
# Figures (canvas). See docs/design/figure-editor.md §3.
# Kept independent of microscopy specifics where possible so the layout code
# can become shared-core with PysternBlot's planned "structured figure
# composition".
# --------------------------------------------------------------------------


class Crop(BaseModel):
    """Rectangle in raw-image pixel coordinates (before rotation/flip).
    It may extend past the image (zoomed out, panned to an edge): the part
    outside is drawn as page background, never padded into the pixels."""
    x: float
    y: float
    w: float = Field(gt=0)
    h: float = Field(gt=0)


LabelPosition = Literal[
    "top", "bottom", "left", "right", "left-vertical", "right-vertical",
    "top-left", "top-right", "bottom-left", "bottom-right",
]


class PanelLabel(BaseModel):
    """Text drawn with a panel. `text` may hold tokens ([channels], [time],
    [kv:Key], ...) resolved at render time (labels.py)."""
    text: str = ""
    # Unused (kept for files written by 0.1): tokens in `text` replace it.
    source: str = ""
    position: LabelPosition = "top"
    font_family: Optional[str] = None    # None = page preset font
    font_size_pt: Optional[float] = Field(None, gt=0)   # None = page preset size
    # None = automatic: black outside the panel, white inside.
    color: Optional[str] = None


class ScaleBar(BaseModel):
    visible: bool = False
    length: float = Field(10.0, gt=0)    # in `unit`
    unit: str = "um"                     # "um", "nm" or "mm" (converted from the calibration)
    position: Literal["bottom-left", "bottom-right", "top-left", "top-right"] = "bottom-right"
    thickness_pt: float = Field(2.0, gt=0)
    show_label: bool = True
    color: str = "#FFFFFF"
    font_size_pt: Optional[float] = None         # None = page preset font size
    label_position: Literal["below", "above"] = "below"


class ZProjection(BaseModel):
    method: Literal["max"] = "max"
    z_start: int = Field(ge=0)
    z_end: int = Field(ge=0)             # inclusive


class PanelBorder(BaseModel):
    visible: bool = False
    color: str = "#FFFFFF"
    width_pt: float = Field(0.5, gt=0)


class InsetStyle(BaseModel):
    """Style and links of an inset panel (Panel.inset_of is set). The
    rectangle on the parent is derived from the inset's crop at render time."""
    color: str = "#FFFFFF"
    width_pt: float = Field(0.75, gt=0)
    show_on_parent: bool = True               # rectangle (numbered) drawn on the parent
    border_on_inset: bool = True              # matching border drawn on the inset itself
    show_number: bool = True                  # number on the inset and next to its rectangle
    follow_parent_tz: bool = True             # T, Z, projection follow the parent
    follow_parent_rendering: bool = True      # channel settings follow the parent
    # Replicated insets (insets.replicate_inset) share a region group: editing
    # one updates the others — "region": the same raw-pixel rectangle (images
    # of the same geometry only); "size": the same physical size (µm), each at
    # its own position.
    region_group: Optional[str] = None
    region_link: Literal["region", "size"] = "region"


class Shape(BaseModel):
    """Vector shape drawn on a panel, in raw-image pixel coordinates, so it
    follows the crop and zoom. Annotation only — never touches pixels."""
    id: str
    kind: Literal["arrow", "line", "rect", "ellipse"]
    # Two raw-pixel points: start -> end (line, arrow) or opposite corners
    # (rect, ellipse).
    points: List[tuple[float, float]] = Field(default_factory=list)
    color: str = "#FFFFFF"
    width_pt: float = Field(1.0, gt=0)            # page points: equal on every panel
    head_size_pt: float = Field(5.0, gt=0)        # arrowhead length, page points


class Panel(BaseModel):
    id: str
    image_id: str
    # Page index (0-based) and position/size on that page, in millimetres.
    page: int = Field(0, ge=0)
    x_mm: float = 0.0
    y_mm: float = 0.0
    width_mm: float = Field(40.0, gt=0)
    height_mm: float = Field(40.0, gt=0)
    t: int = Field(0, ge=0)
    z: int = Field(0, ge=0)
    z_projection: Optional[ZProjection] = None
    channels: List[ChannelSettings] = Field(default_factory=list)
    # Viewport = crop, in raw pixels (None = the whole image).
    crop: Optional[Crop] = None
    rotation_deg: Rotation = 0
    flip_horizontal: bool = False
    flip_vertical: bool = False
    labels: List[PanelLabel] = Field(default_factory=list)
    scale_bar: ScaleBar = Field(default_factory=ScaleBar)
    border: PanelBorder = Field(default_factory=PanelBorder)
    shapes: List[Shape] = Field(default_factory=list)
    # Offsets for [time] / [z] label tokens (t = 0 at drug addition, ...).
    time_offset_s: float = 0.0
    z_offset: float = 0.0
    # Panels sharing a non-empty lock group share levels/LUT (row/column lock).
    lock_group: Optional[str] = None
    # Inset support: parent panel id; the region shown is this panel's crop.
    inset_of: Optional[str] = None
    inset_style: Optional[InsetStyle] = None


class PagePreset(BaseModel):
    name: str = "Nature double column"
    width_mm: float = Field(183.0, gt=0)
    max_height_mm: float = Field(170.0, gt=0)
    dpi: int = Field(300, ge=72)
    font_family: str = "Arial"
    font_size_pt: float = 8.0
    min_line_pt: float = 0.5


# A preset at least this much wider than tall is a landscape page (slides:
# 4:3 = 1.33 and wider; Letter 1.29, A4 1.41). Journal presets stay below
# (the widest, Nature double column, is 183 / 170 = 1.08).
LANDSCAPE_ASPECT = 1.25


class PageSetup(BaseModel):
    """Paper of a figure: a journal preset plus the actual page size.
    width_mm / height_mm are the portrait size; landscape swaps them.

    Canvas terms (docs/guide/page-setup.md): the *page* is the preset's
    width × maximum height (`page_mm`), a reference drawn on screen and
    never exported; the *panel* is `size_mm`, the only thing exported.

    `height_mode` "fit": the panel's height follows the content (the lowest
    panel or outside label; FigureEditor stores it in height_mm at every
    change, so every reader sees the real size). It applies only to one
    portrait page (`fits`); otherwise the height is fixed.

    A preset gives the size as laid out (width × maximum height). A clearly
    landscape page — at least LANDSCAPE_ASPECT (1.25) times wider than tall:
    every slide (4:3 and wider), landscape paper — opens in landscape with
    its short side as the portrait width, so switching orientation turns
    the same paper (`preset_layout`). A journal preset is a column width
    with a maximum height, portrait by convention even when slightly wider
    than tall (Nature double column, 183 × 170 mm): it opens in portrait,
    as before."""
    preset: PagePreset = Field(default_factory=PagePreset)
    width_mm: float = Field(183.0, gt=0)
    height_mm: float = Field(170.0, gt=0)
    orientation: Literal["portrait", "landscape"] = "portrait"
    n_pages: int = Field(1, ge=1)
    background: str = "#FFFFFF"
    grid_mm: float = Field(1.0, gt=0)
    snap: bool = True
    height_mode: Literal["fixed", "fit"] = "fixed"

    @staticmethod
    def preset_layout(preset: PagePreset) -> tuple[float, float, str]:
        """(portrait width, portrait height, orientation) that lay the
        preset's page out at its own width × maximum height."""
        w, h = preset.width_mm, preset.max_height_mm
        return (h, w, "landscape") if w >= LANDSCAPE_ASPECT * h else (w, h, "portrait")

    @classmethod
    def from_preset(cls, preset: PagePreset, **kw: Any) -> "PageSetup":
        """A page at the preset's size; `orientation` in `kw` overrides the
        preset's own (then the same paper, turned)."""
        w, h, orientation = cls.preset_layout(preset)
        kw.setdefault("orientation", orientation)
        return cls(preset=preset, width_mm=w, height_mm=h, **kw)

    @property
    def size_mm(self) -> tuple[float, float]:
        """(width, height) as laid out on screen and paper."""
        if self.orientation == "landscape":
            return self.height_mm, self.width_mm
        return self.width_mm, self.height_mm

    @property
    def page_mm(self) -> tuple[float, float]:
        """The page (reference, never exported): the preset's width × maximum
        height. Orientation turns only the panel (size_mm)."""
        return self.preset.width_mm, self.preset.max_height_mm

    @property
    def layout_mm(self) -> tuple[float, float]:
        """Where new content is placed (insets, auto-layout warnings): the
        panel, except that a fit panel grows down to the page's maximum
        height (or its current height, if taller)."""
        w, h = self.size_mm
        return (w, max(h, self.preset.max_height_mm)) if self.fits else (w, h)

    @property
    def fits(self) -> bool:
        """The panel's height follows the content: "fit", one page, portrait."""
        return self.height_mode == "fit" and self.n_pages == 1 and self.orientation == "portrait"


class Overlay(BaseModel):
    """Vector annotation (annotation only — never touches pixels)."""
    id: str
    kind: Literal["arrow", "line", "rect", "ellipse"]
    panel_id: Optional[str] = None       # None = page coordinates
    points: List[tuple[float, float]] = Field(default_factory=list)
    color: str = "#FFFFFF"
    width_pt: float = 1.0


class Figure(BaseModel):
    id: str
    name: str
    page: PageSetup = Field(default_factory=PageSetup)
    panels: List[Panel] = Field(default_factory=list)
    overlays: List[Overlay] = Field(default_factory=list)
    legend: str = ""                     # goes to the export info page
    hidden: bool = False

    def panel(self, panel_id: str) -> Optional[Panel]:
        return next((p for p in self.panels if p.id == panel_id), None)


# --------------------------------------------------------------------------
# Project
# --------------------------------------------------------------------------


class ProjectMeta(BaseModel):
    id: str
    name: str
    created_utc: str
    modified_utc: Optional[str] = None
    app_version: str
    format_version: int = PROJECT_FORMAT_VERSION
    license: Literal["GPL-3.0-only", "GPL-3.0-or-later"] = "GPL-3.0-only"
    # Soft-hide (restorable) instead of deleting, as in PysternBlot.
    is_archived: bool = False


class OperationLogEntry(BaseModel):
    """Identical shape to PysternBlot's OperationLogEntry so logchain.py is
    shared verbatim."""
    timestamp_utc: str
    operation: str

    target_type: Optional[str] = None   # "project", "dataset", "image", "panel", "figure", "export"
    target_id: Optional[str] = None
    asset_sha256: Optional[str] = None

    field: Optional[str] = None         # e.g. "display.channels[0].white"
    old_value: Optional[Any] = None
    new_value: Optional[Any] = None

    note: Optional[str] = None

    prev_hash: Optional[str] = None
    entry_hash: Optional[str] = None


class Project(BaseModel):
    project: ProjectMeta
    datasets: List[Dataset] = Field(default_factory=list)
    images: Dict[str, ImageRef] = Field(default_factory=dict)
    figures: List[Figure] = Field(default_factory=list)
    operation_log: List[OperationLogEntry] = Field(default_factory=list)

    # ---- convenience lookups -------------------------------------------
    def dataset(self, dataset_id: str) -> Optional[Dataset]:
        return next((d for d in self.datasets if d.id == dataset_id), None)

    def datasets_containing(self, image_id: str) -> List[Dataset]:
        return [d for d in self.datasets if image_id in d.image_ids]

    def figure(self, figure_id: str) -> Optional[Figure]:
        return next((f for f in self.figures if f.id == figure_id), None)

