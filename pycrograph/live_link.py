# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""The live link with Pyblication: protocol v1, without Qt.

The contract is PysternBlot's docs/live-link-protocol.md, implemented
unchanged (docs/concepts/pyblication-plugin.md lists what Pycrograph adds).
This module holds what can be checked without a window: the line framing
and its limit, request validation, the reply and event messages, the
--canvas launch option (mapped onto a figure's PageSetup), and the key that
tells whether what the preview is drawn from changed. The local socket
server and the live preview are in ui/live_link.py.

# SHARED-CORE candidate (from PysternBlot: pysternblot/live_link.py)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .canvas import PAGE_TOL_MM, record_preset_name
from .models import Figure, PagePreset, PageSetup, Project

PROTOCOL = 1
MAX_LINE_BYTES = 64 * 1024
COMMANDS = ("ping", "status", "keep")
KEEP_REASONS = ("read_only", "refused", "busy", "cancelled", "error")
EVENTS = ("closing", "read_only")
LINK_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Page sizes in --canvas match the catalog's to within this.
PAGE_TOLERANCE_MM = PAGE_TOL_MM
MIN_MM, MAX_MM = 10.0, 2000.0
CUSTOM_NAME = "Custom"


# -- framing -------------------------------------------------------------------


def encode(message: dict) -> bytes:
    """One message: compact UTF-8 JSON and a newline."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


class LineTooLong(Exception):
    """A line passed MAX_LINE_BYTES before its newline."""


class LineBuffer:
    """Splits a byte stream into newline-terminated lines. feed() returns the
    complete lines (without the newline; empty lines dropped) and raises
    LineTooLong once the pending line, or a complete one, is longer than
    MAX_LINE_BYTES. The server then drops the connection."""

    def __init__(self, limit: int = MAX_LINE_BYTES):
        self._limit = limit
        self._pending = b""

    def feed(self, data: bytes) -> list[bytes]:
        self._pending += data
        *lines, self._pending = self._pending.split(b"\n")
        if len(self._pending) > self._limit or any(len(line) > self._limit for line in lines):
            self._pending = b""
            raise LineTooLong(f"a line is longer than {self._limit} bytes")
        return [line.rstrip(b"\r") for line in lines if line.strip()]


# -- messages -------------------------------------------------------------------


def reply(request_id: Any, **fields) -> dict:
    return {"v": PROTOCOL, "id": request_id, "ok": True, **fields}


def error_reply(request_id: Any, reason: str, detail: str, **fields) -> dict:
    return {"v": PROTOCOL, "id": request_id, "ok": False, "reason": reason,
            "detail": detail, **fields}


def event(name: str) -> dict:
    return {"v": PROTOCOL, "event": name}


def parse_request(line: bytes) -> tuple[Optional[dict], Optional[dict]]:
    """(request, None) for a valid request, else (None, the error reply).

    A request is a JSON object {"v": 1, "id": n, "cmd": "ping"|"status"|
    "keep"}; n is an integer, echoed in the reply (null in the reply to a
    request whose id could not be read). Extra keys are ignored."""
    try:
        data = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, error_reply(None, "error", "not a JSON object in UTF-8")
    if not isinstance(data, dict):
        return None, error_reply(None, "error", "not a JSON object")
    request_id = data.get("id")
    if not isinstance(request_id, int) or isinstance(request_id, bool):
        return None, error_reply(None, "error", "id must be an integer")
    version = data.get("v")
    if version != PROTOCOL or isinstance(version, bool):
        return None, error_reply(request_id, "error",
                                 f"unsupported protocol version {version!r} (supported: {PROTOCOL})")
    cmd = data.get("cmd")
    if cmd not in COMMANDS:
        return None, error_reply(request_id, "error", f"unknown command {cmd!r}")
    return data, None


# -- --canvas -------------------------------------------------------------------

_CANVAS_KEYS = ("preset", "page_width_mm", "page_height_mm", "panel_width_mm", "panel_height_mm")


def _number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def parse_canvas_option(text: str) -> tuple[Optional[dict], Optional[str]]:
    """The --canvas JSON as a request dict, or (None, why not).

    Shape: {"preset": name | null, "page_width_mm", "page_height_mm",
    "panel_width_mm", "panel_height_mm": number | null}; every key is
    required, others are refused. Whether the preset exists and the page
    matches it is checked by resolve_canvas."""
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, f"--canvas is not valid JSON ({e})."
    if not isinstance(data, dict):
        return None, "--canvas must be a JSON object."
    missing = [k for k in _CANVAS_KEYS if k not in data]
    if missing:
        return None, f"--canvas is missing {', '.join(missing)}."
    extra = sorted(set(data) - set(_CANVAS_KEYS))
    if extra:
        return None, f"--canvas has unknown keys: {', '.join(extra)}."
    if data["preset"] is not None and (not isinstance(data["preset"], str) or not data["preset"]):
        return None, "--canvas preset must be a preset name or null."
    for key in _CANVAS_KEYS[1:4]:
        if not _number(data[key]):
            return None, f"--canvas {key} must be a number."
    if data["panel_height_mm"] is not None and not _number(data["panel_height_mm"]):
        return None, "--canvas panel_height_mm must be a number or null."
    return {k: data[k] for k in _CANVAS_KEYS}, None


@dataclass(frozen=True)
class CanvasRequest:
    """A valid --canvas: the page (a catalog preset's snapshot, or None for
    a custom page) and the panel (height None: fit to the content)."""
    preset: Optional[PagePreset]
    page_width_mm: float
    page_height_mm: float
    panel_width_mm: float
    panel_height_mm: Optional[float]

    @property
    def preset_name(self) -> Optional[str]:
        return self.preset.name if self.preset is not None else None

    def describe(self) -> str:
        page = (self.preset_name or f"custom page {self.page_width_mm:g} × "
                f"{self.page_height_mm:g} mm")
        height = ("fit to the content" if self.panel_height_mm is None
                  else f"{self.panel_height_mm:g} mm high")
        return f"{page}; panel {self.panel_width_mm:g} mm wide, {height}"


def resolve_canvas(request: dict, catalog=None) -> tuple[Optional[CanvasRequest], Optional[str]]:
    """The canvas a --canvas request asks for, or (None, why it is not
    applied): an unknown preset, a page that is not the preset's (width x
    maximum height, within 0.01 mm), or a size out of 10-2000 mm. With a
    preset, the page takes the catalog's rules (dpi, font, thinnest line)
    as the Page setup dialog does."""
    preset = None
    name = request.get("preset")
    if name is not None:
        if catalog is None:
            from .journal_presets import load_catalog
            catalog = load_catalog()
        found = catalog.get(name)
        if found is None:
            return None, f"--canvas preset {name!r} is not in this version's catalog."
        page = (request["page_width_mm"], request["page_height_mm"])
        if (abs(page[0] - found.width_mm) > PAGE_TOLERANCE_MM
                or abs(page[1] - found.max_height_mm) > PAGE_TOLERANCE_MM):
            return None, (f"--canvas page {page[0]:g} × {page[1]:g} mm does not match preset "
                          f"{name!r} ({found.width_mm:g} × {found.max_height_mm:g} mm).")
        preset = found.page_preset()
    sizes = {k: request[k] for k in _CANVAS_KEYS[1:] if request[k] is not None}
    out = [f"{k} {v:g}" for k, v in sizes.items() if not MIN_MM <= v <= MAX_MM]
    if out:
        return None, (f"--canvas is out of range ({', '.join(out)}; sizes are "
                      f"{MIN_MM:g} to {MAX_MM:g} mm).")
    height = request["panel_height_mm"]
    return CanvasRequest(preset, float(request["page_width_mm"]), float(request["page_height_mm"]),
                         float(request["panel_width_mm"]),
                         None if height is None else float(height)), None


def requested_page(current: PageSetup, request: CanvasRequest) -> PageSetup:
    """The figure's page as the request asks: its page (the catalog preset,
    or a Custom page that keeps the figure's dpi, font and thinnest line),
    its panel width and its height (fit, or fixed), on one portrait page.
    Background, grid and snap are kept."""
    if request.preset is not None:
        preset = request.preset.model_copy(deep=True)
    else:
        preset = current.preset.model_copy(update={
            "name": CUSTOM_NAME, "width_mm": request.page_width_mm,
            "max_height_mm": request.page_height_mm})
    fit = request.panel_height_mm is None
    height = current.size_mm[1] if fit else request.panel_height_mm
    return current.model_copy(update={
        "preset": preset, "width_mm": request.panel_width_mm, "height_mm": height,
        "orientation": "portrait", "n_pages": 1, "height_mode": "fit" if fit else "fixed"})


def page_matches(current: PageSetup, request: CanvasRequest) -> bool:
    """True if the figure already is laid out as requested: same preset name
    (canvas.record_preset_name: None for a custom page), page size and panel
    size (fit or the same fixed height). The preset's rules are not
    compared."""
    def near(a: float, b: float) -> bool:
        return abs(a - b) <= PAGE_TOLERANCE_MM

    pw, ph = current.page_mm
    w, h = current.size_mm
    if record_preset_name(current.preset) != request.preset_name:
        return False
    if not (near(pw, request.page_width_mm) and near(ph, request.page_height_mm)
            and near(w, request.panel_width_mm)):
        return False
    if request.panel_height_mm is None:
        return current.fits
    return not current.fits and near(h, request.panel_height_mm)


# -- render inputs -------------------------------------------------------------------


def _file_stat(path: Path) -> Optional[tuple[int, int]]:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def image_key(project: Project, figure: Figure, resolve: Callable[[Any], Path]) -> str:
    """A digest of the images the figure draws from: each image record
    (metadata, calibration, plane axis, stains, tags, key-values, path) with
    the size and date of its file, and the names of the datasets holding it
    ([dataset] labels). A change here means cached rasters may be stale."""
    h = hashlib.sha256()
    for image_id in sorted({p.image_id for p in figure.panels}):
        ref = project.images.get(image_id)
        if ref is None:
            h.update(f"\nmissing:{image_id}".encode())
            continue
        h.update(json.dumps(ref.model_dump(mode="json"), sort_keys=True,
                            separators=(",", ":")).encode("utf-8"))
        try:
            stat = _file_stat(Path(resolve(ref)))
        except Exception:  # noqa: BLE001 (an unresolvable path is a state too)
            stat = None
        names = sorted(d.name for d in project.datasets if image_id in d.image_ids)
        h.update(f"\n{stat}|{names}".encode())
    return h.hexdigest()


def render_key(project: Project, figure: Figure, resolve: Callable[[Any], Path]) -> str:
    """A digest of everything the preview of `figure` is drawn from: the
    figure (page, panels, labels, shapes, legend) and image_key. Not the
    operation log nor the project's metadata: logging a Keep or saving does
    not change the figure."""
    h = hashlib.sha256()
    h.update(json.dumps(figure.model_dump(mode="json"), sort_keys=True,
                        separators=(",", ":")).encode("utf-8"))
    h.update(image_key(project, figure, resolve).encode())
    return h.hexdigest()
