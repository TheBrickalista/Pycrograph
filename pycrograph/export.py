# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
Figure export (design §4) and source-data export, with provenance.

The exported page is the SAME scene as the canvas (ui/scene_builder.py:
FigureScene.populate), with editor decorations off and each panel's raster
at native crop resolution (only the part of the crop on the image, placed
with viewport.image_rect_mm).

- PDF / SVG: text stays text (labels, scale-bar text), lines and shapes
  are vector, rasters are embedded at native resolution. PDF rasters are
  written lossless (QPainter.LosslessImageRendering: Flate, never JPEG);
  fonts are embedded by Qt; one PDF page per figure page, plus an optional
  info page. SVG rasters are embedded PNG; text keeps its font-family; one
  SVG per page.
- TIFF / PNG: the page rendered at a chosen dpi (default: the preset's),
  RGB 8-bit; panel rasters resampled nearest-neighbour (default) or smooth
  (bilinear), recorded in the provenance. TIFF via tifffile with resolution
  tags; one file per page.
- Sources: per panel, the raw cropped planes of the visible channels (or the
  max projection), native dtype, uncompressed OME-TIFF with calibration —
  for journals asking for source data. Raw orientation (not rotated); the
  sidecar gives the panel's orientation.

Every export writes a provenance sidecar (provenance.py), embeds the
sidecar's SHA-256 + a short summary in the file metadata (SVG <metadata>,
PDF info + XMP, TIFF ImageDescription, PNG text chunks), and appends ONE
log entry (paths, format, SHA-256 of every written file and of the
sidecar, consistency warnings that were overridden). Sources are verified
first: missing or modified (SHA-256) sources refuse the export unless
`allow_modified`; a hash never recorded is computed now and reported.
The caller saves the project afterwards.

Every export is staged: the files are written to ".<name>.part" next to
their final names and moved into place together (_install), after
`before_replace()` (Send: the target is still a previous export; every
export: the project's edit lock is still ours). On any failure nothing is
logged and the final files are left as they were.

Exact size (canvas.py): a PDF page is the panel's exact size. Qt's page is
whole points, so the content is drawn 1:1 (1 scene mm = 1 mm) against the
top of a page ceil(w) × ceil(h) pt, then every /MediaBox and /TrimBox is
rewritten in place, at the same byte length, to [0 0 w h]
(`_exact_page_box`, on a memory map: large files are never read into
memory). An SVG gets its exact width / height in mm. A one-page export
records the canvas, the panel, the images and the canvas warnings in its
log entry and sidecar (canvas.records).
"""

from __future__ import annotations

import html
import json
import math
import mmap
import os
import re
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import numpy as np
import tifffile
from PySide6.QtCore import QMarginsF, QRectF, QSize, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPageSize, QPainter, QPdfWriter
from PySide6.QtSvg import QSvgGenerator

from . import __version__
from . import canvas as CV
from .consistency import SMOOTH_INSET_WARNING, check_figure, insets_below_dpi
from .figures import panel_channel
from .jsonsafe import dumps_strict
from .labels import channel_name
from .layout import UNIT_TO_UM
from .logchain import verify_log_chain
from .models import Figure, Project
from .provenance import (
    SOURCES_SIDECAR_VERSION, SOURCES_TYPE, extract_block, figure_sidecar, rendered_crop, sidecar_name,
)
from .render import PanelRenderer, RenderError
from .storage import RefStatus, Workspace, check_image, log_operation, sha256_file, utc_now
from .ui.content_extent import scene_extents
from .ui.scene_builder import export_scene, rgb_to_qimage
from .ui_text import plural

Format = Literal["pdf", "svg", "tiff", "png"]
FORMATS: tuple[str, ...] = ("pdf", "svg", "tiff", "png")
RESAMPLING: tuple[str, ...] = ("nearest", "smooth")
PDF_RESOLUTION = 1200                 # device units of the PDF painter (vector precision)
SVG_UNITS_PER_MM = 10                 # SVG user units per mm (viewBox)
PT_PER_MM = 72.0 / 25.4


class ExportRefused(RuntimeError):
    """The export cannot be made faithfully (missing / modified source)."""


class KeepRefused(ExportRefused):
    """Keep this version declined to overwrite the target file (it is not a
    previous export of this project)."""


class EditLockLost(ExportRefused):
    """Another window took this project's edit lock over while exporting:
    nothing was installed (the log could not record it)."""


class PdfPageBoxError(RuntimeError):
    """The PDF's page box could not be set to the exact panel size (nothing
    is installed or logged)."""


SYNC_WARNING = ("Written, but the folder couldn't be synced to disk; if the computer crashes now "
                "the previous version may come back.")


@dataclass
class ExportSettings:
    format: Format = "pdf"
    dpi: Optional[int] = None          # raster formats; None = page preset dpi
    resampling: str = "nearest"        # raster formats: "nearest" | "smooth"
    info_page: bool = False            # PDF only
    verify_hashes: bool = True         # re-hash every source before exporting
    allow_modified: bool = False       # export despite a modified source (logged)

    def to_dict(self, figure: Figure) -> dict[str, Any]:
        d = asdict(self)
        if self.format in ("tiff", "png"):
            d["dpi"] = self.dpi or figure.page.preset.dpi
            d["resampling_method"] = {"nearest": "nearest-neighbour",
                                      "smooth": "bilinear (Qt SmoothPixmapTransform)"}[self.resampling]
        else:
            d["dpi"] = None
            d["resampling"] = None
            d["raster_embedding"] = ("native crop resolution, lossless (Flate)" if self.format == "pdf"
                                     else "native crop resolution, PNG")
        return d


@dataclass
class ExportResult:
    files: list[Path]
    sidecar: Path
    file_sha256: dict[str, str]
    sidecar_sha256: str
    warnings: list[str] = field(default_factory=list)
    sync_warning: Optional[str] = None     # staged export: files in place, folder not synced


# ------------------------------------------------------------------ sources
def verify_sources(workspace: Workspace, project: Project, image_ids: list[str],
                   verify_hashes: bool = True, allow_modified: bool = False
                   ) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Check every source before an export. Returns ({image id: record},
    warnings); raises ExportRefused for a missing source, or a modified one
    unless allow_modified."""
    records: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for iid in dict.fromkeys(image_ids):
        ref = project.images[iid]
        path = workspace.resolve_image_path(project, ref)
        status = check_image(workspace, project, ref,
                             verify_hash=verify_hashes and ref.sha256 is not None)
        rec: dict[str, Any] = {"resolved_path": str(path), "source_status": status.value,
                               "sha256_verified_at_export": None}
        extract = ref.extract is not None
        if extract:
            # Only the extract file can be checked; the original is absent and its
            # SHA-256 must never be reported as verified.
            rec.update({"original_present": False, "extract_sha256_verified_at_export": None})
            warnings.append(f"{ref.filename}: light-archive extract, original raw file not present")
        if status == RefStatus.MISSING:
            raise ExportRefused(f"{ref.filename}: source file missing ({path})")
        if status == RefStatus.MODIFIED:
            what = "light-archive extract" if extract else "source"
            msg = f"{ref.filename}: {what} MODIFIED since import (SHA-256 differs)"
            if not allow_modified:
                raise ExportRefused(msg)
            warnings.append(msg + " — exported anyway")
            rec["extract_sha256_at_export" if extract else "sha256_at_export"] = sha256_file(path)
        elif status == RefStatus.PENDING_HASH:
            rec["sha256_at_export"] = sha256_file(path)
            warnings.append(f"{ref.filename}: no SHA-256 had been recorded; computed at export")
        elif status == RefStatus.CHANGED:
            warnings.append(f"{ref.filename}: size/date changed since import, not re-hashed")
        elif verify_hashes:
            rec["extract_sha256_verified_at_export" if extract else "sha256_verified_at_export"] = True
        records[iid] = rec
    return records, warnings


# ------------------------------------------------------------------- naming
def output_paths(path: Path, fmt: str, n_pages: int) -> list[Path]:
    if fmt == "pdf" or n_pages == 1:
        return [path]
    return [path.with_name(f"{path.stem}_p{i + 1}{path.suffix}") for i in range(n_pages)]


def _summary(figure: Figure, fmt: str, sidecar: Path, sidecar_sha: str) -> dict[str, str]:
    return {"generator": f"Pycrograph {__version__}", "figure": figure.name, "figure_id": figure.id,
            "format": fmt, "provenance_sidecar": sidecar.name, "provenance_sha256": sidecar_sha}


# ------------------------------------------------------------- staged writing
def part_path(path: Path, tag: str = "") -> Path:
    """".<name><tag>.part" next to path: Pyblication's watcher ignores
    dot-files and .part files."""
    return path.parent / f".{path.name}{tag}.part"


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))   # Windows needs a writable fd
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    """Persist renames on POSIX; Windows has no directory fsync."""
    if sys.platform == "win32":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _backup(final: Path, bak: Path) -> None:
    bak.unlink(missing_ok=True)
    try:
        os.link(final, bak)                    # no copy, no moment without the file
    except OSError:
        shutil.copy2(final, bak)               # file systems without hard links (exFAT, FAT)


def is_previous_export(project: Project, path: Path) -> bool:
    """True if path is missing, or its SHA-256 is a file of an export.figure
    entry of this project (a previous export of it, which may be replaced)."""
    if not path.exists():
        return True
    digest = sha256_file(path)
    for e in project.operation_log:
        files = e.new_value.get("files") if (e.operation == "export.figure"
                                             and isinstance(e.new_value, dict)) else None
        if isinstance(files, list) and any(isinstance(f, dict) and f.get("sha256") == digest
                                           for f in files):
            return True
    return False


def _install(pairs: list[tuple[Path, Path]],
             before_replace: Optional[Callable[[], None]]) -> Optional[str]:
    """Move staged files onto their final names, all or nothing.

    Each staged file is fsynced, before_replace() runs (it raises KeepRefused
    when a target changed meanwhile), each existing target is backed up
    (".<name>.bak.part"), then the files are os.replace()d in order (sidecar
    first, PDF last: when the PDF appears, its sidecar is already there).
    Any failure up to and including the replaces restores every target as it
    was. Once all are replaced the export stands: a failing folder fsync only
    returns SYNC_WARNING (rolling back would make a file Pyblication may
    already have recorded flip back). The caller removes the staged files."""
    for tmp, _final in pairs:
        _fsync_file(tmp)
    if before_replace is not None:
        before_replace()
    backups: dict[Path, Optional[Path]] = {}
    replaced: list[Path] = []
    try:
        for _tmp, final in pairs:
            backups[final] = None
            if final.exists():
                backups[final] = part_path(final, ".bak")
                _backup(final, backups[final])
        for tmp, final in pairs:
            os.replace(tmp, final)
            replaced.append(final)
    except BaseException:
        for final in reversed(replaced):
            try:
                if backups[final] is not None:
                    os.replace(backups[final], final)
                else:
                    final.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        for bak in backups.values():
            if bak is not None:
                bak.unlink(missing_ok=True)
    try:
        _fsync_dir(pairs[-1][1].parent)
    except OSError:
        return SYNC_WARNING
    return None


# ------------------------------------------------------------------- writers
def _pdf(scene, figure: Figure, path: Path, meta: dict[str, str], info_page) -> None:
    """Every page (and the info pages) at the panel's exact size: drawn 1:1
    against the top of a whole-point page, then cut to size
    (_exact_page_box)."""
    w_mm, h_mm = figure.page.size_mm
    w_pt, h_pt = w_mm * PT_PER_MM, h_mm * PT_PER_MM
    page_w, page_h = math.ceil(w_pt - 1e-9), math.ceil(h_pt - 1e-9)
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QSizeF(page_w, page_h), QPageSize.Point, "",
                                 QPageSize.ExactMatch))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0))
    writer.setResolution(PDF_RESOLUTION)
    writer.setTitle(figure.name)
    writer.setCreator(meta["generator"])
    writer.setDocumentXmpMetadata(_xmp(figure, meta).encode("utf-8"))
    painter = QPainter(writer)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing
                           | QPainter.LosslessImageRendering)
    # The exact box keeps the bottom-left w × h of the page: the content
    # goes against its top, (page_h - h_pt) below the whole-point page's.
    dy = (page_h - h_pt) * PDF_RESOLUTION / 72.0
    k = PDF_RESOLUTION / 25.4                          # device px per mm
    for page in range(figure.page.n_pages):
        if page:
            writer.newPage()
        painter.save()
        painter.translate(0.0, dy)
        painter.scale(k, k)
        scene.render(painter, QRectF(0, 0, w_mm, h_mm), scene.page_rect(page),
                     Qt.IgnoreAspectRatio)                 # same size: 1:1
        painter.restore()
    if info_page is not None:
        painter.save()
        painter.translate(0.0, dy)
        info_page(writer, painter)
        painter.restore()
    painter.end()
    _exact_page_box(path, w_pt, h_pt)


def _box_re(name: bytes) -> re.Pattern:
    num = rb"([-\d.]+)"
    return re.compile(b"/" + name + rb"\s*\[\s*" + num + rb"\s+" + num + rb"\s+" + num
                      + rb"\s+" + num + rb"\s*\]")


_MEDIA_BOX_RE = _box_re(b"MediaBox")
_TRIM_BOX_RE = _box_re(b"TrimBox")
_REFUSED_PAGE_BOXES = (b"/CropBox", b"/BleedBox", b"/ArtBox")


def _box_values(match: re.Match) -> tuple[float, ...]:
    return tuple(float(v) for v in match.groups())


def _exact_page_box(path: Path, w_pt: float, h_pt: float) -> None:
    """Set every page box of the PDF at path to [0 0 w_pt h_pt], in place
    and at the same byte length (padded with spaces), so the cross-reference
    offsets stay valid. Works on a memory map: a large PDF is never read
    into memory.

    Qt writes one /MediaBox per page and a /TrimBox equal to it; all are
    rewritten, so they keep agreeing. Raises PdfPageBoxError, changing
    nothing, if a page box is not one Qt wrote (pages of different sizes,
    a /TrimBox that differs, a /CropBox, /BleedBox or /ArtBox) or if an
    exact box would not fit in place of Qt's.
    # SHARED-CORE candidate (from PysternBlot: pysternblot/ui/export_mixin.py _exact_media_box)"""
    with open(path, "r+b") as f, mmap.mmap(f.fileno(), 0) as mm:
        media = list(_MEDIA_BOX_RE.finditer(mm))
        n_media = len(re.findall(rb"/MediaBox", mm))
        if not media or len(media) != n_media:
            raise PdfPageBoxError(f"Unexpected /MediaBox entries in the PDF ({n_media}).")
        refused = [b.decode() for b in _REFUSED_PAGE_BOXES if mm.find(b) >= 0]
        if refused:
            raise PdfPageBoxError(f"Unexpected page boxes in the PDF: {', '.join(refused)}.")
        trim = list(_TRIM_BOX_RE.finditer(mm))
        if len(trim) != len(re.findall(rb"/TrimBox", mm)):
            raise PdfPageBoxError("Unexpected /TrimBox entries in the PDF.")
        values = {_box_values(m) for m in media + trim}
        if len(values) != 1:
            raise PdfPageBoxError("The PDF's pages or page boxes differ in size.")
        edits = []
        for match, name in [(m, b"MediaBox") for m in media] + [(t, b"TrimBox") for t in trim]:
            new = b"/%s [0 0 %.6f %.6f]" % (name, w_pt, h_pt)
            old_len = match.end() - match.start()
            if len(new) > old_len:
                raise PdfPageBoxError("The exact page box does not fit in place of Qt's.")
            edits.append((match.start(), new[:-1] + b" " * (old_len - len(new)) + b"]"))
        for start, new in edits:
            mm[start:start + len(new)] = new
        mm.flush()


def _xmp(figure: Figure, meta: dict[str, str]) -> str:
    e = {k: html.escape(v) for k, v in meta.items()}
    return ('<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
            'xmlns:pycrograph="https://github.com/TheBrickalista/Pycrograph/ns/1.0/">'
            f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{html.escape(figure.name)}'
            '</rdf:li></rdf:Alt></dc:title>'
            f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">Figure exported by '
            f'{e["generator"]}; provenance in {e["provenance_sidecar"]} '
            f'(SHA-256 {e["provenance_sha256"]})</rdf:li></rdf:Alt></dc:description>'
            f'<xmp:CreatorTool>{e["generator"]}</xmp:CreatorTool>'
            f'<pdf:Producer>{e["generator"]}</pdf:Producer>'
            f'<pycrograph:figureId>{e["figure_id"]}</pycrograph:figureId>'
            f'<pycrograph:provenanceSidecar>{e["provenance_sidecar"]}</pycrograph:provenanceSidecar>'
            f'<pycrograph:provenanceSha256>{e["provenance_sha256"]}</pycrograph:provenanceSha256>'
            '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')


def _svg(scene, figure: Figure, page: int, path: Path, meta: dict[str, str]) -> None:
    w_mm, h_mm = figure.page.size_mm
    k = SVG_UNITS_PER_MM
    gen = QSvgGenerator()
    gen.setFileName(str(path))
    gen.setSize(QSize(round(w_mm * k), round(h_mm * k)))
    gen.setViewBox(QRectF(0, 0, w_mm * k, h_mm * k))
    gen.setResolution(round(25.4 * k))                 # -> width/height written in mm
    gen.setTitle(figure.name)
    gen.setDescription(f"{meta['generator']}; provenance {meta['provenance_sidecar']} "
                       f"sha256={meta['provenance_sha256']}")
    painter = QPainter(gen)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    scene.render(painter, QRectF(0, 0, w_mm * k, h_mm * k), scene.page_rect(page), Qt.IgnoreAspectRatio)
    painter.end()
    text = _exact_svg_size(path.read_text(encoding="utf-8"), w_mm, h_mm)
    block = (f'<metadata id="pycrograph-provenance">{html.escape(json.dumps(meta))}</metadata>\n')
    i = text.find(">", text.find("<svg")) + 1
    path.write_text(text[:i] + "\n" + block + text[i:], encoding="utf-8")


def _mm_text(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") + "mm"


def _exact_svg_size(text: str, w_mm: float, h_mm: float) -> str:
    """Qt writes the root size in 0.1 mm (truncated); the viewBox is exact."""
    start = text.find("<svg")
    end = text.find(">", start)
    head = text[start:end]
    head = re.sub(r'\bwidth="[^"]*"', f'width="{_mm_text(w_mm)}"', head, count=1)
    head = re.sub(r'\bheight="[^"]*"', f'height="{_mm_text(h_mm)}"', head, count=1)
    return text[:start] + head + text[end:]


def render_page_raster(scene, figure: Figure, page: int, dpi: int) -> np.ndarray:
    """(H, W, 3) uint8 of one page at `dpi`."""
    w_mm, h_mm = figure.page.size_mm
    w_px, h_px = max(1, round(w_mm / 25.4 * dpi)), max(1, round(h_mm / 25.4 * dpi))
    img = QImage(w_px, h_px, QImage.Format_RGB32)
    img.fill(QColor(figure.page.background))
    painter = QPainter(img)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    scene.render(painter, QRectF(0, 0, w_px, h_px), scene.page_rect(page), Qt.IgnoreAspectRatio)
    painter.end()
    rgb = img.convertToFormat(QImage.Format_RGB888)
    buf = np.frombuffer(rgb.constBits(), np.uint8, rgb.sizeInBytes()).reshape(h_px, rgb.bytesPerLine())
    return np.ascontiguousarray(buf[:, : w_px * 3].reshape(h_px, w_px, 3))


def _tiff(arr: np.ndarray, path: Path, dpi: int, meta: dict[str, str]) -> None:
    tifffile.imwrite(path, arr, photometric="rgb", resolution=(dpi, dpi), resolutionunit="INCH",
                     description=json.dumps(meta), software=meta["generator"], metadata=None)


def _png(arr: np.ndarray, path: Path, dpi: int, meta: dict[str, str]) -> None:
    img = rgb_to_qimage(arr)
    dpm = round(dpi / 0.0254)
    img.setDotsPerMeterX(dpm)
    img.setDotsPerMeterY(dpm)
    img.setText("Software", meta["generator"])
    img.setText("Title", meta["figure"])
    img.setText("pycrograph:provenance", json.dumps(meta))
    if not img.save(str(path), "PNG"):
        raise OSError(f"cannot write {path}")


# ----------------------------------------------------------------- info page
def _info_page(project: Project, figure: Figure, renderer: PanelRenderer, sidecar: dict,
               sidecar_sha: str):
    """OMERO.figure-style info page(s): legend, then per panel a thumbnail,
    the file, its hash and the settings."""
    def draw(writer: QPdfWriter, painter: QPainter) -> None:
        k = writer.resolution() / 25.4                  # device px per mm
        w_mm, h_mm = figure.page.size_mm
        margin, thumb = 12.0, 22.0
        y = margin

        def new_page():
            writer.newPage()
            return margin

        def text(x_mm, y_mm, w_mm_, s, size=7.0, bold=False) -> float:
            f = QFont(figure.page.preset.font_family)
            f.setPointSizeF(size)
            f.setBold(bold)
            painter.setFont(f)
            painter.setPen(QColor("#000000"))
            r = QRectF(x_mm * k, y_mm * k, w_mm_ * k, 1e6)
            used = painter.boundingRect(r, Qt.TextWordWrap, s)
            painter.drawText(r, Qt.TextWordWrap, s)
            return used.height() / k

        y = new_page()
        y += text(margin, y, w_mm - 2 * margin, f"{figure.name} — provenance", 11, True) + 2
        if figure.legend:
            y += text(margin, y, w_mm - 2 * margin, figure.legend, 8) + 3
        y += text(margin, y, w_mm - 2 * margin,
                  f"Pycrograph {__version__} · project {project.project.name} · "
                  f"log chain {sidecar['log_chain'].get('status')} · provenance sidecar "
                  f"SHA-256 {sidecar_sha}", 6) + 4
        for rec, panel in zip(sidecar["panels"], figure.panels):
            if y + thumb > h_mm - margin:
                y = new_page()
            ref = project.images.get(panel.image_id)
            if ref is not None:
                try:
                    img = rgb_to_qimage(renderer.render(ref, panel, max_side=400))
                    s = min(thumb / img.width(), thumb / img.height())
                    painter.drawImage(QRectF(margin * k, y * k, img.width() * s * k,
                                             img.height() * s * k), img)
                except RenderError:
                    pass
            if "image" not in rec:
                continue
            im, c = rec["image"], rec["crop_rendered_px"]
            proj = rec["z_projection"]
            chans = "; ".join(
                f"{ch['label_name']} {ch['lut']} {ch['black']}–{ch['white']}"
                + (f" γ{ch['gamma']:g}" if abs(ch["gamma"] - 1) > 1e-9 else "")
                + (" inv" if ch["invert"] else "") for ch in rec["channels"] if ch["visible"])
            if "extract" in rec:
                ex = rec["extract"]
                sha_line = (f"LIGHT-ARCHIVE EXTRACT (original not present) — extract SHA-256 "
                            f"{ex['extract_sha256']}"
                            + (" verified" if ex["extract_sha256_verified_at_export"] else "")
                            + f"; original SHA-256 (recorded, not verified) {ex['source_sha256']}")
            else:
                sha_line = f"SHA-256 {im['sha256_recorded'] or im.get('sha256_at_export') or '—'}"
            lines = [f"Panel {rec['index']}: {im['filename']}", sha_line,
                     f"T {rec['t'] + 1} · " + (f"max Z {proj['z_start'] + 1}–{proj['z_end'] + 1}"
                                               if proj else f"Z {rec['z'] + 1}")
                     + f" · crop x {c['x0']}–{c['x1']}, y {c['y0']}–{c['y1']} px"
                     + f" · rotation {rec['orientation']['rotation_deg']}°"
                     + f" · {rec['effective_ppi']:.0f} ppi",
                     f"Channels: {chans or '—'}"]
            if rec["labels"]:
                lines.append("Labels: " + " | ".join(lb["text"] for lb in rec["labels"]))
            if rec["flags"]:
                lines.append("Flags: " + ", ".join(rec["flags"]))
            used = text(margin + thumb + 3, y, w_mm - 2 * margin - thumb - 3, "\n".join(lines), 6)
            y += max(thumb, used) + 3
    return draw


# -------------------------------------------------------------------- export
def smooth_inset_warning(project: Project, figure: Figure, settings: ExportSettings) -> bool:
    """A raster export with smooth (bilinear) resampling interpolates the
    enlarged pixels of insets below the preset dpi. Vector formats embed
    each panel at native resolution: never concerned."""
    return (settings.format in ("tiff", "png") and settings.resampling == "smooth"
            and bool(insets_below_dpi(project, figure)))


def export_figure(workspace: Workspace, project: Project, figure: Figure, renderer: PanelRenderer,
                  path: str | Path, settings: ExportSettings,
                  overridden: Optional[list[dict]] = None, *,
                  before_replace: Optional[Callable[[], None]] = None) -> ExportResult:
    """Write the figure, its sidecar, and log one entry. `overridden` = the
    consistency issues the user chose to export despite (logged).

    Staged: every file is written to ".<name>.part" first, and they are
    moved onto their final names together (_install, with before_replace
    as a last check: the edit lock, and for Send the target); the sidecar,
    metadata and log name the final files. On any failure nothing is logged
    and the final files are left as they were."""
    path = Path(path)
    fmt = settings.format
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    if settings.resampling not in RESAMPLING:
        raise ValueError(f"unknown resampling {settings.resampling!r}")
    sources, warnings = verify_sources(workspace, project, [p.image_id for p in figure.panels],
                                       settings.verify_hashes, settings.allow_modified)
    if smooth_inset_warning(project, figure, settings):
        warnings.append(SMOOTH_INSET_WARNING)          # not blocking; in the sidecar and log
    outputs = output_paths(path, fmt, figure.page.n_pages)
    sidecar_path = path.with_name(sidecar_name(path.name))
    scene = export_scene(project, figure, renderer, smooth=settings.resampling == "smooth")
    # Canvas records (one page): the warnings from the checks, on what the
    # export scene draws.
    issues = check_figure(project, figure, extents=scene_extents(scene)) \
        if figure.page.n_pages == 1 else []
    canvas = CV.records(project, figure, issues)
    sidecar = figure_sidecar(project, figure, settings.to_dict(figure), [p.name for p in outputs],
                             sources, verify_log_chain(project).model_dump(), utc_now(),
                             overridden, warnings, canvas)
    text = dumps_strict(sidecar, indent=2, ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    # The bytes go to staged ".part" names next to the final files.
    sidecar_file = part_path(sidecar_path)
    files = [part_path(p) for p in outputs]
    try:
        sidecar_file.write_text(text, encoding="utf-8")
        sidecar_sha = sha256_file(sidecar_file)
        meta = _summary(figure, fmt, sidecar_path, sidecar_sha)

        if fmt == "pdf":
            info = (_info_page(project, figure, renderer, sidecar, sidecar_sha)
                    if settings.info_page else None)
            _pdf(scene, figure, files[0], meta, info)
        elif fmt == "svg":
            for page, out in enumerate(files):
                _svg(scene, figure, page, out, meta)
        else:
            dpi = settings.dpi or figure.page.preset.dpi
            for page, out in enumerate(files):
                arr = render_page_raster(scene, figure, page, dpi)
                (_tiff if fmt == "tiff" else _png)(arr, out, dpi, meta)

        hashes = {str(p): sha256_file(f) for p, f in zip(outputs, files)}
        sync_warning = _install([(sidecar_file, sidecar_path), *zip(files, outputs)],
                                before_replace)
    finally:
        for f in (sidecar_file, *files):
            f.unlink(missing_ok=True)
    note = []
    if overridden:
        note.append(f"exported despite {plural(len(overridden), 'consistency issue')}: "
                    + "; ".join(i["message"] for i in overridden[:10]))
    note += warnings
    log_operation(project, "export.figure", target_type="figure", target_id=figure.id,
                  field="export", new_value={
                      "format": fmt, "settings": settings.to_dict(figure),
                      "files": [{"path": p, "sha256": h} for p, h in hashes.items()],
                      "sidecar": {"path": str(sidecar_path), "sha256": sidecar_sha},
                      "consistency_warnings": overridden or [],
                      **canvas},
                  note="; ".join(note) or None)
    return ExportResult(outputs, sidecar_path, hashes, sidecar_sha, warnings, sync_warning)


def _um(cal) -> Optional[tuple[float, float]]:
    k = UNIT_TO_UM.get(cal.unit)
    if not cal.is_calibrated or k is None:
        return None
    return cal.pixel_size_x * k, cal.pixel_size_y * k


def export_sources(workspace: Workspace, project: Project, figure: Figure, renderer: PanelRenderer,
                   panel_ids: list[str], directory: str | Path, stem: Optional[str] = None,
                   verify_hashes: bool = True) -> ExportResult:
    """Per panel: raw cropped planes of the visible channels (or the max
    projection), native dtype, as an uncompressed OME-TIFF with calibration.
    Pixels are written as read: never resampled, rescaled or re-encoded."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem = stem or figure.name.replace(" ", "_")
    panels = [p for p in figure.panels if p.id in set(panel_ids)]
    sources, warnings = verify_sources(workspace, project, [p.image_id for p in panels],
                                       verify_hashes)
    records, outputs = [], []
    for p in panels:
        k = figure.panels.index(p) + 1
        ref = project.images[p.image_id]
        idx = [c.index for c in sorted(p.channels, key=lambda c: c.index)
               if c.visible and c.index < ref.metadata.shape.C]
        idx = idx or list(range(ref.metadata.shape.C))
        data = np.stack([renderer.crop_plane(ref, p, c) for c in idx])
        out = directory / f"{stem}_panel{k:02d}_{Path(ref.filename).stem}.ome.tif"
        md: dict[str, Any] = {"axes": "CYX", "Name": f"{figure.name} panel {k}",
                              "Channel": {"Name": [channel_name(ref, c) for c in idx]}}
        um = _um(ref.metadata.calibration)
        if um:
            md.update({"PhysicalSizeX": um[0], "PhysicalSizeXUnit": "µm",
                       "PhysicalSizeY": um[1], "PhysicalSizeYUnit": "µm"})
        tifffile.imwrite(out, data, ome=True, photometric="minisblack", metadata=md,
                         software=f"Pycrograph {__version__}", compression=None)
        outputs.append(out)
        proj = p.z_projection
        records.append({
            "file": out.name, "panel_index": k, "panel_id": p.id, "image_id": ref.id,
            "image": {"filename": ref.filename, "path": ref.path, "sha256_recorded": ref.sha256,
                      **sources[ref.id]},
            **({"extract": extract_block(ref, sources[ref.id].get("extract_sha256_verified_at_export")),
                "light_extract": True} if ref.extract is not None else {}),
            "t": p.t, "z": None if proj else p.z,
            "z_projection": {"method": "max", **proj.model_dump()} if proj else None,
            "crop_px": rendered_crop(p, ref), "channels": [
                {"index": c, "name": channel_name(ref, c),
                 "display": (panel_channel(p, c).model_dump() if panel_channel(p, c) else None)}
                for c in idx],
            "dtype": ref.metadata.dtype, "shape_cyx": list(data.shape),
            "calibration_um": list(um) if um else None,
            "orientation_of_panel": {"rotation_deg": p.rotation_deg,
                                     "flip_horizontal": p.flip_horizontal,
                                     "flip_vertical": p.flip_vertical,
                                     "note": "pixels written in raw orientation"},
        })
    sidecar_path = directory / sidecar_name(stem, sources=True)
    sidecar = {"report_type": SOURCES_TYPE, "report_version": SOURCES_SIDECAR_VERSION,
               "generated_utc": utc_now(), "app": {"name": "Pycrograph", "version": __version__},
               "project": {"id": project.project.id, "name": project.project.name},
               "figure": {"id": figure.id, "name": figure.name},
               "export": {"format": "ome-tiff", "compression": "none", "files": [o.name for o in outputs]},
               "log_chain": verify_log_chain(project).model_dump(),
               "warnings": warnings, "panels": records}
    sidecar_path.write_text(dumps_strict(sidecar, indent=2, ensure_ascii=False), encoding="utf-8")
    sidecar_sha = sha256_file(sidecar_path)
    hashes = {str(o): sha256_file(o) for o in outputs}
    log_operation(project, "export.sources", target_type="figure", target_id=figure.id,
                  field="export", new_value={
                      "format": "ome-tiff", "panels": [p.id for p in panels],
                      "files": [{"path": o, "sha256": h} for o, h in hashes.items()],
                      "sidecar": {"path": str(sidecar_path), "sha256": sidecar_sha}},
                  note="; ".join(warnings) or None)
    return ExportResult(outputs, sidecar_path, hashes, sidecar_sha, warnings)
