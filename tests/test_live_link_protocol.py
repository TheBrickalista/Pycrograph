# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""The live link without Qt (pycrograph/live_link.py): framing, request
validation, messages, the --canvas option and check_live_options. The
contract is PysternBlot's docs/live-link-protocol.md."""

from __future__ import annotations

import json

import pytest

from pycrograph import live_link as L
from pycrograph import main as main_module
from pycrograph.journal_presets import load_catalog
from pycrograph.models import PageSetup


# ================================================================ framing
def test_encode_is_one_compact_utf8_line():
    data = L.encode({"v": 1, "id": 3, "ok": True, "detail": "µm"})
    assert data == '{"v":1,"id":3,"ok":true,"detail":"µm"}\n'.encode("utf-8")
    assert data.count(b"\n") == 1


def test_line_buffer_splits_and_keeps_partial_lines():
    b = L.LineBuffer()
    assert b.feed(b'{"a":1}\n{"b"') == [b'{"a":1}']
    assert b.feed(b':2}\r\n\n  \n') == [b'{"b":2}']               # CRLF, empty lines dropped
    assert b.feed(b"") == []


def test_line_buffer_limit():
    b = L.LineBuffer(limit=8)
    assert b.feed(b"12345678\n") == [b"12345678"]
    with pytest.raises(L.LineTooLong):
        b.feed(b"123456789")                                       # pending, no newline yet
    b = L.LineBuffer(limit=8)
    with pytest.raises(L.LineTooLong):
        b.feed(b"ok\n123456789\n")
    assert L.MAX_LINE_BYTES == 64 * 1024


# ================================================================ requests
@pytest.mark.parametrize(("line", "rid", "detail"), [
    (b"not json", None, "not a JSON object in UTF-8"),
    (b"\xff\xfe", None, "not a JSON object in UTF-8"),
    (b"[1, 2]", None, "not a JSON object"),
    (b'{"v": 1, "cmd": "ping"}', None, "id must be an integer"),
    (b'{"v": 1, "id": "3", "cmd": "ping"}', None, "id must be an integer"),
    (b'{"v": 1, "id": true, "cmd": "ping"}', None, "id must be an integer"),
    (b'{"v": 2, "id": 4, "cmd": "ping"}', 4, "unsupported protocol version 2 (supported: 1)"),
    (b'{"v": true, "id": 4, "cmd": "ping"}', 4, "unsupported protocol version True"),
    (b'{"id": 5, "cmd": "ping"}', 5, "unsupported protocol version None"),
    (b'{"v": 1, "id": 6, "cmd": "x"}', 6, "unknown command 'x'"),
    (b'{"v": 1, "id": 6}', 6, "unknown command None"),
])
def test_invalid_requests(line, rid, detail):
    request, problem = L.parse_request(line)
    assert request is None
    assert problem["v"] == 1 and problem["id"] == rid and problem["ok"] is False
    assert problem["reason"] == "error" and problem["detail"].startswith(detail)


@pytest.mark.parametrize("cmd", L.COMMANDS)
def test_valid_requests_ignore_extra_keys(cmd):
    request, problem = L.parse_request(json.dumps({"v": 1, "id": 9, "cmd": cmd, "x": 1}).encode())
    assert problem is None and request["cmd"] == cmd and request["id"] == 9


def test_messages():
    assert L.reply(1, sha256="x") == {"v": 1, "id": 1, "ok": True, "sha256": "x"}
    assert L.error_reply(2, "busy", "why") == {"v": 1, "id": 2, "ok": False,
                                               "reason": "busy", "detail": "why"}
    assert L.event("closing") == {"v": 1, "event": "closing"}
    assert L.KEEP_REASONS == ("read_only", "refused", "busy", "cancelled", "error")
    assert L.EVENTS == ("closing", "read_only")


@pytest.mark.parametrize(("name", "ok"), [("pb-probe-1", True), ("a.b_c", True), ("x" * 64, True),
                                          ("", False), ("x" * 65, False), ("a/b", False),
                                          ("a b", False), ("é", False)])
def test_link_name(name, ok):
    assert bool(L.LINK_NAME_RE.match(name)) is ok


# ================================================================ --canvas
def _nature():
    return load_catalog().get("Nature double column")


def _canvas(**over):
    preset = _nature()
    d = {"preset": preset.name, "page_width_mm": preset.width_mm,
         "page_height_mm": preset.max_height_mm, "panel_width_mm": 89, "panel_height_mm": None}
    d.update(over)
    return d


def test_parse_canvas_option():
    req, problem = L.parse_canvas_option(json.dumps(_canvas()))
    assert problem is None and req == _canvas()
    for text, why in [("{", "not valid JSON"), ("[]", "must be a JSON object"),
                      (json.dumps({"preset": None}), "is missing page_width_mm"),
                      (json.dumps(_canvas(extra=1)), "unknown keys: extra"),
                      (json.dumps(_canvas(preset="")), "preset name or null"),
                      (json.dumps(_canvas(preset=3)), "preset name or null"),
                      (json.dumps(_canvas(panel_width_mm="89")), "panel_width_mm must be a number"),
                      (json.dumps(_canvas(page_width_mm=True)), "page_width_mm must be a number"),
                      (json.dumps(_canvas(panel_height_mm="x")), "number or null")]:
        got, problem = L.parse_canvas_option(text)
        assert got is None and why in problem, (text, problem)


def test_resolve_canvas_preset_and_custom():
    req, problem = L.resolve_canvas(_canvas())
    assert problem is None
    assert req.preset_name == "Nature double column" and req.preset.dpi == _nature().page_preset().dpi
    assert req.panel_height_mm is None and "fit to the content" in req.describe()
    custom, problem = L.resolve_canvas(_canvas(preset=None, page_width_mm=150,
                                               page_height_mm=200, panel_height_mm=80))
    assert problem is None and custom.preset is None
    assert custom.describe() == "custom page 150 × 200 mm; panel 89 mm wide, 80 mm high"


@pytest.mark.parametrize(("over", "why"), [
    ({"preset": "No such journal"}, "not in this version's catalog"),
    ({"page_width_mm": 184}, "does not match preset 'Nature double column'"),
    ({"preset": None, "page_width_mm": 9.99, "page_height_mm": 100}, "out of range"),
    ({"preset": None, "page_width_mm": 100, "page_height_mm": 2000.01}, "out of range"),
    ({"panel_width_mm": 5}, "panel_width_mm 5"),
    ({"panel_height_mm": 3000}, "panel_height_mm 3000"),
])
def test_resolve_canvas_refuses(over, why):
    req, problem = L.resolve_canvas(_canvas(**over))
    assert req is None and why in problem


def test_page_tolerance_is_a_hundredth_of_a_mm():
    preset = _nature()
    ok, _ = L.resolve_canvas(_canvas(page_width_mm=preset.width_mm + 0.009))
    assert ok is not None
    bad, _ = L.resolve_canvas(_canvas(page_width_mm=preset.width_mm + 0.02))
    assert bad is None


def test_requested_page_with_a_preset():
    current = PageSetup(width_mm=183, height_mm=120)
    req, _ = L.resolve_canvas(_canvas())
    page = L.requested_page(current, req)
    assert page.preset.name == "Nature double column" and page.width_mm == 89
    assert page.height_mode == "fit" and page.fits and page.n_pages == 1
    assert page.height_mm == current.size_mm[1]                     # re-fitted when applied
    assert L.page_matches(page, req) and not L.page_matches(current, req)


def test_requested_custom_page_keeps_the_figures_rules():
    current = PageSetup(width_mm=183, height_mm=120)
    current.preset.font_size_pt = 7.5
    req, _ = L.resolve_canvas(_canvas(preset=None, page_width_mm=150, page_height_mm=200,
                                      panel_width_mm=120, panel_height_mm=90))
    page = L.requested_page(current, req)
    assert page.preset.name == "Custom" and page.page_mm == (150, 200)
    assert (page.preset.dpi, page.preset.font_size_pt, page.preset.min_line_pt) == \
        (current.preset.dpi, 7.5, current.preset.min_line_pt)
    assert page.size_mm == (120, 90) and page.height_mode == "fixed"
    assert L.page_matches(page, req)
    assert not L.page_matches(page.model_copy(update={"height_mm": 91}), req)
    assert not L.page_matches(page.model_copy(update={"height_mode": "fit"}), req)


# ===================================================== check_live_options
@pytest.fixture
def paths(tmp_path):
    (tmp_path / "panels").mkdir()
    (tmp_path / "preview").mkdir()
    return {"export": str(tmp_path / "panels" / "cells.pdf"),
            "preview": str(tmp_path / "preview" / "cells.pdf"),
            "nodir": str(tmp_path / "no" / "cells.pdf")}


def _check(argv, paths, linked=True):
    argv = [a.format(**paths) if not a.startswith('{"') else a for a in argv]
    return main_module.check_live_options(argv, "p1" if linked else None,
                                          paths["export"] if linked else None,
                                          "f1" if linked else None)


def test_no_live_options_no_change(paths):
    assert _check([], paths) == {}
    assert _check(["--project", "p1"], paths, linked=False) == {}


def test_valid_live_options(paths):
    canvas = json.dumps(_canvas())
    got = _check(["--preview-to", "{preview}", "--link", "pb-1", "--canvas", canvas], paths)
    assert got["preview_to"] == paths["preview"] and got["link"] == "pb-1"
    assert got["canvas"].preset_name == "Nature double column" and set(got) == {"preview_to", "link", "canvas"}


def test_live_options_need_a_valid_send(paths):
    got = _check(["--preview-to", "{preview}", "--link", "pb-1"], paths, linked=False)
    assert got == {"launch_error": "--preview-to, --link ignored: they work only together with "
                                   "--project and a valid --export-to and --figure."}


@pytest.mark.parametrize(("argv", "why"), [
    (["--preview-to", "{preview}"], "must be given together"),
    (["--link", "pb-1"], "must be given together"),
    (["--preview-to", "rel.pdf", "--link", "pb-1"], "must be absolute"),
    (["--preview-to", "{preview}.svg", "--link", "pb-1"], "must end in .pdf"),
    (["--preview-to", "{nodir}", "--link", "pb-1"], "does not exist"),
    (["--preview-to", "{export}", "--link", "pb-1"], "must not be the --export-to file"),
    (["--preview-to", "{preview}", "--link", "a/b"], "--link must be 1 to 64"),
])
def test_invalid_preview_or_link(paths, argv, why):
    got = _check(argv, paths)
    assert "preview_to" not in got and "link" not in got
    assert got["launch_error"].startswith("--preview-to and --link were ignored, so the live "
                                          "link is off: ") and why in got["launch_error"]


def test_invalid_canvas_is_a_canvas_error_not_a_launch_error(paths):
    got = _check(["--preview-to", "{preview}", "--link", "pb-1",
                  "--canvas", json.dumps(_canvas(preset="Nope"))], paths)
    assert "launch_error" not in got and "canvas" not in got and got["link"] == "pb-1"
    assert got["canvas_error"].startswith("Canvas requested by Pyblication not applied: ")
    assert "not in this version's catalog" in got["canvas_error"]


def test_main_passes_live_options_and_prints_problems(monkeypatch, paths, capsys):
    from pycrograph import app as app_module
    calls = []
    monkeypatch.setattr(app_module, "run", lambda *a, **k: calls.append(k))
    main_module.main(["--project", "p1", "--export-to", paths["export"], "--figure", "f1",
                      "--preview-to", paths["preview"], "--link", "pb-1",
                      "--canvas", json.dumps(_canvas(panel_width_mm=1))])
    k = calls[-1]
    assert (k["preview_to"], k["link"]) == (paths["preview"], "pb-1")
    assert "canvas" not in k and "panel_width_mm 1" in k["canvas_error"]
    assert capsys.readouterr().err.startswith("pycrograph: Canvas requested by Pyblication")
    main_module.main(["--project", "p1", "--export-to", paths["export"], "--figure", "f1"])
    assert calls[-1] == {"project_id": "p1", "export_to": paths["export"], "figure_id": "f1"}
