<p align="center">
  <img src="https://raw.githubusercontent.com/TheBrickalista/Pycrograph/main/pycrograph/resources/pycrograph_logo.png" width="220" alt="Pycrograph logo">
</p>

# Pycrograph

**Publication figures from fluorescence microscopy images — non-destructive and provenance-tracked.**

[![DOI](https://zenodo.org/badge/1462903688.svg)](https://doi.org/10.5281/zenodo.24404763)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows-lightgrey.svg)](https://github.com/TheBrickalista/Pycrograph/releases)
[![Release](https://img.shields.io/github/v/release/TheBrickalista/Pycrograph?include_prereleases&label=release)](https://github.com/TheBrickalista/Pycrograph/releases)
[![Documentation Status](https://readthedocs.org/projects/pycrograph/badge/?version=latest)](https://pycrograph.readthedocs.io/en/latest/)
[![Tests](https://github.com/TheBrickalista/Pycrograph/actions/workflows/pytest.yml/badge.svg?branch=main)](https://github.com/TheBrickalista/Pycrograph/actions/workflows/pytest.yml)

→ **[Quick Start](https://github.com/TheBrickalista/Pycrograph/blob/main/QUICKSTART.md)** — get up and running in a few minutes  
→ **[Documentation](https://pycrograph.readthedocs.io)** — installation, user guide and concepts  
→ **[Download](https://github.com/TheBrickalista/Pycrograph/releases)** — macOS and Windows apps (latest release), no Python needed; or `pip install pycrograph`

Pycrograph is the imaging sister of [PysternBlot](https://github.com/TheBrickalista/PysternBlot)
(Western blot figures). It keeps what OMERO.figure does well — figures re-rendered
from raw data with recorded display settings — without a server.

> **Status: beta (0.3.0).** Every 0.x version is a beta: features and project
> files may still change between betas (a project saved by a newer beta may not
> open in an older one). Each beta is a normal GitHub release with signed apps,
> archived on Zenodo with a DOI and, from 0.3.0, published on PyPI. 1.0.0 will
> be the first stable release.
> Library, TIFF-family readers (plain, ImageJ, MetaMorph TIFF/STK), the
> per-channel display pipeline, the figure
> editor (layout, labels, scale bars, insets, shapes), consistency check,
> provenance-tracked export and `.pcarchive` archives work (see
> [Roadmap](https://github.com/TheBrickalista/Pycrograph/blob/main/Roadmap.md)).

## Principles

- **Figures only.** No segmentation, measurements or intensity statistics.
- **Raw pixels are never modified.** Levels, gamma, LUTs, rotation and flips
  are display settings re-applied at every render.
- **Local only.** No server, no database. The only network access is the opt-in update check
  (asked once at first launch, off unless you say yes): one request to
  GitHub, nothing about you or your images is sent.
- **Provenance as in PysternBlot.** SHA-256 of every source file, hash-chained
  operation log, integrity report; 8-bit sources flagged, JPEG rejected,
  non-linear gamma flagged.
- **Big files, small laptop.** Images are registered *by reference* (not copied)
  and read one plane at a time, so a 1 GB time-lapse opens on an 8 GB Mac.

## What works now

- Projects › Datasets › Images (OMERO-style virtual tree; one file can sit in
  several datasets), tags, key–value pairs, ratings, search.
- TIFF: plain, ImageJ (hyperstacks) and multi-page, with multi-T / multi-Z /
  interleaved channels. MetaMorph TIFF and STK are the formats whose metadata
  is read in full: pixel size, illumination, wavelength, objective/NA,
  exposure, acquisition time, and Z vs T of the planes.
- Background SHA-256; missing/changed/modified detection; hash-verified relink,
  including "drive was remounted as `/Volumes/LaCie 1`" for all images at once.
- Per channel: on/off, LUT (named or custom colour), histogram with draggable
  gates, Black/White typed or dragged, gamma, invert, saturation badge,
  free-text stain/antibody. T/Z navigation, 90° rotation, flips.
- Page setup from a sourced catalog of journal presets (57 presets, 20
  publishers, slide sizes): publisher, then size; each preset shows its
  source and whether the journal states each value.
- Consistency check in three levels (critical / major / minor), live while
  editing: stains compared across rows and columns, lock groups, scale bars,
  resolution, page and font size against the journal preset, sources.
- Integrity report (JSON).

## Install

| Platform | Download | Notes |
|---|---|---|
| **macOS** | `Pycrograph-vX.Y.Z-macOS.zip` from the [Releases page](https://github.com/TheBrickalista/Pycrograph/releases) (latest release) | macOS 15 or later, Apple Silicon. Signed and notarized: unzip, move to Applications, open. |
| **Windows** | `Pycrograph-vX.Y.Z-Windows.exe` from the [Releases page](https://github.com/TheBrickalista/Pycrograph/releases) (latest release) | Not yet code-signed: Windows SmartScreen shows a warning on first run — click **More info → Run anyway**. |
| **Python (any OS)** | `pip install pycrograph` (from 0.3.0, beta), or from source (see [Installation](https://pycrograph.readthedocs.io/en/latest/installation.html)) | Python 3.11 or later; also for Intel Macs (macOS 15 or later). |

macOS versions before 15 are not supported (PySide6 6.11's binding modules
require macOS 15). All 0.x versions are betas: features and project files may
change between betas. From 0.3.0 each one is a normal GitHub release with
signed apps, archived on Zenodo and published on PyPI; only a/b/rc test builds
(such as `0.4.0rc1`) are marked *Pre-release* on GitHub, and they are not on
PyPI. Full documentation:
<https://pycrograph.readthedocs.io>.

### Development

```bash
git clone https://github.com/TheBrickalista/Pycrograph.git
cd Pycrograph
uv sync --extra dev        # or: pip install -e ".[dev]"
uv run python -m pycrograph
```

Python ≥ 3.11. The workspace lives in `~/.pycrograph` (override with
`PYCROGRAPH_WORKSPACE`).

## Using Pycrograph with Pyblication

[Pyblication](https://github.com/TheBrickalista/Pyblication) tracks the figures
of a manuscript. Pycrograph works with it without depending on it:

- **Recognised exports.** Pycrograph registers a Pyblication plugin, so
  Pyblication can tell which project and figure produced a panel file. It keeps
  that project, the provenance sidecar and the raw images with every version of
  the panel.
- **Edit.** Pyblication opens the right project with `--project <id>`.
- **Keep this version.** Pyblication can start Pycrograph with
  `--project <id> --figure <figure id> --export-to <panel>.pdf`. A **Keep this
  version** button then appears in the toolbar and next to **Export…** in the
  Figures tab. It writes that figure as a one-page PDF, with its provenance
  sidecar, straight to the panel file Pyblication watches, and Pyblication
  records a new version of the panel. Both files are moved into place together,
  the sidecar first. It only replaces a previous export of the same project, and
  is checked and logged like any other figure export.
- **Live link.** With `--preview-to` and `--link` (and optionally `--canvas`),
  Pycrograph writes a live preview of that figure after every change and
  answers Pyblication's requests on a local socket, including Keep, following
  PysternBlot's live-link protocol.

Launched without these options, Pycrograph works exactly as before.

## Tests

```bash
uv run pytest
# with the real reference image:
PYCROGRAPH_SAMPLE_TIFF="/Volumes/LaCie/…/Nuc_ER_ER.tif" uv run pytest -m sample
```

## Citing

If you use Pycrograph in published work, please cite it:

> Boulter E, Féral CC (2026). Pycrograph [Computer software].
> https://doi.org/10.5281/zenodo.24404763

This is the Zenodo **concept DOI**: it always resolves to the latest version.
Each release also has its own version DOI on Zenodo, so you can cite the exact
version you used. The citation metadata is in [`CITATION.cff`](https://github.com/TheBrickalista/Pycrograph/blob/main/CITATION.cff); GitHub
renders it through **Cite this repository**.

## License

GPL-3.0-only. Copyright © 2026 Etienne Boulter, Chloé C. Féral — Université Côte d'Azur, CNRS,
Inserm, IRCAN.
