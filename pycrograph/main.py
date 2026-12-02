# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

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
    """--figure ID / --figure=ID: the figure to send to Pyblication, or None."""
    return _first_arg(argv, "--figure")


def check_send_args(export_to: str | None, figure_id: str | None, project_id: str | None
                    ) -> tuple[str | None, str | None, str | None]:
    """(export_to, figure_id, None) when Send to Pyblication can be offered,
    (None, None, why not) when the options can't be used, (None, None, None)
    without them. --export-to and --figure go together, with --project; PATH
    is absolute, ends in .pdf and its folder exists. Pure (no Qt): the reason
    is shown once a window exists.
    # SHARED-CORE candidate (from PysternBlot: pysternblot/main.py check_export_to)"""
    if not export_to and not figure_id:
        return None, None, None
    prefix = "Send to Pyblication is not available: "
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
    run(argv, **kwargs)


if __name__ == "__main__":
    main()
