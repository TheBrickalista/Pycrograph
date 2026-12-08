# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Just enough PDF reading for the tests (Qt writes object dictionaries
uncompressed; content streams are Flate): page boxes, the cross-reference
table, and the effective sizes in pt of text (Tf × current matrices) and
stroked lines (w × CTM).

# SHARED-CORE candidate (from PysternBlot: tests/_canvas_fixtures.py)"""

from __future__ import annotations

import math
import re
import zlib


def content_streams(pdf: bytes) -> list[bytes]:
    out = []
    for m in re.finditer(rb"<<(?:[^<>]|<<[^<>]*>>)*>>\s*stream\r?\n", pdf):
        d = m.group(0)
        if re.search(rb"/Subtype\s*/Image\b", d) or b"/Length1" in d:
            continue
        end = pdf.index(b"endstream", m.end())
        raw = pdf[m.end():end]
        try:
            out.append(zlib.decompress(raw) if b"FlateDecode" in d else raw)
        except zlib.error:
            continue
    return out


_TOKEN = re.compile(rb"/[^\s/\[\]()<>]+|[-+]?\d*\.?\d+|[A-Za-z'\"*]+")
# Strings are operands, never operators: <hex> (not <<) and (literal).
_STRINGS = re.compile(rb"(?<!<)<(?!<)[0-9A-Fa-f\s]*>|\((?:\\.|[^\\()])*\)")


def _mul(a, b):
    a0, a1, a2, a3, a4, a5 = a
    b0, b1, b2, b3, b4, b5 = b
    return (a0 * b0 + a1 * b2, a0 * b1 + a1 * b3, a2 * b0 + a3 * b2, a2 * b1 + a3 * b3,
            a4 * b0 + a5 * b2 + b4, a4 * b1 + a5 * b3 + b5)


def _scale(m) -> float:
    return math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))


def walk(pdf: bytes):
    """Per content stream: [(kind, value, ctm)] with kind "text" (pt size,
    origin (x, y) in PDF points), "stroke" (pt width) or "image" (CTM)."""
    pages = []
    for stream in content_streams(pdf):
        out = []
        ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        stack, width_stack = [], []
        nums: list[float] = []
        tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        font_size = width = None
        for tok in _TOKEN.findall(_STRINGS.sub(b" ", stream)):
            if re.fullmatch(rb"[-+]?\d*\.?\d+", tok):
                nums.append(float(tok))
                continue
            if tok == b"q":
                stack.append(ctm)
                width_stack.append(width)
            elif tok == b"Q":
                ctm = stack.pop() if stack else ctm
                width = width_stack.pop() if width_stack else width
            elif tok == b"cm" and len(nums) >= 6:
                ctm = _mul(tuple(nums[-6:]), ctm)
            elif tok == b"Tm" and len(nums) >= 6:
                tm = tuple(nums[-6:])
            elif tok == b"BT":
                tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            elif tok == b"Tf" and nums:
                font_size = nums[-1]
            elif tok in (b"Tj", b"TJ") and font_size is not None:
                m = _mul(tm, ctm)
                out.append(("text", round(font_size * _scale(m), 3), (m[4], m[5])))
            elif tok == b"w" and nums:
                width = round(nums[-1] * _scale(ctm), 4)
            elif tok in (b"S", b"s", b"B", b"b", b"B*", b"b*") and width is not None:
                out.append(("stroke", width, None))
            elif tok == b"Do":
                out.append(("image", ctm, None))
            if not tok.startswith(b"/"):
                nums = []
        pages.append(out)
    return pages


def text_sizes(pdf: bytes) -> list[float]:
    return [v for page in walk(pdf) for k, v, _ in page if k == "text"]


def stroke_widths(pdf: bytes) -> list[float]:
    return [v for page in walk(pdf) for k, v, _ in page if k == "stroke"]


def box(pdf: bytes, name: bytes) -> list[tuple[float, ...]]:
    return [tuple(float(v) for v in m.group(1).split())
            for m in re.finditer(b"/" + name + rb"\s*\[([^\]]*)\]", pdf)]


def xref_is_valid(pdf: bytes) -> bool:
    """Every in-use cross-reference entry points at the start of its object."""
    m = re.search(rb"xref\s+(\d+)\s+(\d+)\s+((?:\d{10} \d{5} [nf]\s*)+)", pdf)
    if not m:
        return False
    first = int(m.group(1))
    for i, entry in enumerate(re.findall(rb"(\d{10}) (\d{5}) ([nf])", m.group(3))):
        offset, _gen, kind = entry
        if kind == b"n" and not pdf[int(offset):].startswith(b"%d 0 obj" % (first + i)):
            return False
    return True
