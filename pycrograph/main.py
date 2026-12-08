# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

import os
import sys
from pathlib import Path


def _first_arg(argv: list[str], name: str) -> str | None:
    """The value of the first `name VALUE` / `name=VALUE` in argv, or None."""
    for i, arg in enumerate(argv):
        if arg == name and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1] or None
    return None


def parse_project_arg(argv: list[str]) -> str | None:
    """The project id given with --project ID / --project=ID, or None.

    Used by the Pyblication plugin's open_project() to open a given project;
    without it the app starts exactly as before."""
    # SHARED-CORE candidate (from PysternBlot: pysternblot/main.py parse_project_arg)
    return _first_arg(argv, "--project")


def parse_export_to_arg(argv: list[str]) -> str | None:
    """--export-to PATH / --export-to=PATH: the panel file Pyblication watches
    (from the plugin's open_project_send()), or None."""
    return _first_arg(argv, "--export-to")


def parse_figure_arg(argv: list[str]) -> str | None:
    """--figure ID / --figure=ID: the figure Keep this version writes, or None."""
    return _first_arg(argv, "--figure")


def check_send_args(export_to: str | None, figure_id: str | None, project_id: str | None
                    ) -> tuple[str | None, str | None, str | None]:
    """(export_to, figure_id, None) when Keep this version can be offered,
    (None, None, why not) when the options can't be used, (None, None, None)
    without them. --export-to and --figure go together, with --project; PATH
    is absolute, ends in .pdf and its folder exists. Pure (no Qt): the reason
    is shown once a window exists.
    # SHARED-CORE candidate (from PysternBlot: pysternblot/main.py check_export_to)"""
    if not export_to and not figure_id:
        return None, None, None
    prefix = "Keep this version is not available: "
    if not export_to:
        return None, None, prefix + "--figure only works together with --export-to."
    if not figure_id:
        return None, None, prefix + "--export-to only works together with --figure."
    if not project_id:
        return None, None, prefix + "--export-to and --figure only work together with --project."
    p = Path(export_to)
    if not p.is_absolute():
        return None, None, prefix + f"the path must be absolute (got {export_to!r})."
    if p.suffix.lower() != ".pdf":
        return None, None, prefix + f"the path must end in .pdf (got {export_to!r})."
    if not p.parent.is_dir():
        return None, None, prefix + f"its folder does not exist ({str(p.parent)!r})."
    return export_to, figure_id, None


def _given(argv: list[str], name: str) -> bool:
    return any(arg == name or arg.startswith(name + "=") for arg in argv)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(a.resolve()) == os.path.normcase(b.resolve())
    except OSError:
        return os.path.normcase(str(a)) == os.path.normcase(str(b))


def check_live_options(argv: list[str], project_id: str | None, export_to: str | None,
                       figure_id: str | None) -> dict:
    """The live-link launch options (PysternBlot's docs/live-link-protocol.md),
    checked. Returns a dict with the usable ones and the problems:
      preview_to, link     both or neither (they only work together);
      canvas               a live_link.CanvasRequest (the --canvas request);
      launch_error         combinations that were ignored (one launch
                           dialog, and stderr);
      canvas_error         a --canvas that was not applied (status bar,
                           stderr, and canvas_request in replies).
    Every option needs --project and a valid --export-to with --figure.
    Pure (no Qt).
    # SHARED-CORE candidate (from PysternBlot: pysternblot/main.py check_live_options)"""
    from .live_link import LINK_NAME_RE, parse_canvas_option, resolve_canvas

    out: dict = {}
    errors: list[str] = []
    preview_raw = _first_arg(argv, "--preview-to")
    link_raw = _first_arg(argv, "--link")
    canvas_raw = _first_arg(argv, "--canvas")
    named = [n for n in ("--preview-to", "--link", "--canvas") if _given(argv, n)]
    if not named:
        return out
    if not project_id or not export_to or not figure_id:
        errors.append(f"{', '.join(named)} ignored: they work only together with --project "
                      "and a valid --export-to and --figure.")
        out["launch_error"] = "\n".join(errors)
        return out

    if _given(argv, "--preview-to") or _given(argv, "--link"):
        prefix = "--preview-to and --link were ignored, so the live link is off: "
        problem = None
        if not preview_raw or not link_raw:
            problem = "they must be given together, each with a value."
        else:
            p = Path(preview_raw)
            if not p.is_absolute():
                problem = f"--preview-to must be absolute (got {preview_raw!r})."
            elif p.suffix.lower() != ".pdf":
                problem = f"--preview-to must end in .pdf (got {preview_raw!r})."
            elif not p.parent.is_dir():
                problem = f"the folder of --preview-to does not exist ({str(p.parent)!r})."
            elif _same_file(p, Path(export_to)):
                problem = "--preview-to must not be the --export-to file."
            elif not LINK_NAME_RE.match(link_raw):
                problem = ("--link must be 1 to 64 letters, digits, dots, dashes or "
                           f"underscores (got {link_raw!r}).")
        if problem:
            errors.append(prefix + problem)
        else:
            out["preview_to"] = preview_raw
            out["link"] = link_raw

    if _given(argv, "--canvas"):
        request, problem = parse_canvas_option(canvas_raw or "")
        canvas = None
        if request is not None:
            canvas, problem = resolve_canvas(request)
        if canvas is not None:
            out["canvas"] = canvas
        else:
            out["canvas_error"] = f"Canvas requested by Pyblication not applied: {problem}"
    if errors:
        out["launch_error"] = "\n".join(errors)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--selfcheck" in argv:
        # Offline check of an installed / packaged app (see selfcheck.py).
        out = None
        if "--selfcheck-out" in argv:
            i = argv.index("--selfcheck-out")
            out = argv[i + 1] if i + 1 < len(argv) else None
        from .selfcheck import run_selfcheck
        sys.exit(run_selfcheck(out))
    from .app import run
    project_id = parse_project_arg(argv)
    export_to, figure_id, send_error = check_send_args(
        parse_export_to_arg(argv), parse_figure_arg(argv), project_id)
    kwargs = {k: v for k, v in (("project_id", project_id), ("export_to", export_to),
                                ("figure_id", figure_id), ("send_error", send_error)) if v}
    # Live link (Pyblication's open_project_live); nothing when not given.
    kwargs.update(check_live_options(argv, project_id, export_to, figure_id))
    for key in ("send_error", "launch_error", "canvas_error"):
        if kwargs.get(key):
            print(f"pycrograph: {kwargs[key]}", file=sys.stderr)
    run(argv, **kwargs)


if __name__ == "__main__":
    main()
