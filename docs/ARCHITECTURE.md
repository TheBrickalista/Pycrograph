# Architecture

Pycrograph mirrors PysternBlot's layout: a flat `pycrograph/` package (no
`src/`), Pydantic models serialised to one `project.json` per project, a
hash-chained operation log, and a PySide6 `QGraphicsView` UI.

## Hard rules

- **Figures only, no analysis.** No segmentation, measurements or ROI statistics.
- **Display-only transforms.** Raw pixels are never modified; everything is
  re-rendered from the raw file + saved settings.
- **Local only.** No server, no database. The only network access is the opt-in update check
  (`update_check.py`, off until the user says yes); no other module opens a
  URL (`tests/test_update_check.py` checks).
- **Lazy loading.** Target machine: M1, 8 GB RAM; a time-lapse can be
  ~1.1 GB. A reader returns one plane at a time (memory-map or per-page read).

## Modules

| Module | Role |
|---|---|
| `models.py` | `Project › Dataset › ImageRef`, `ChannelSettings`, `ImageDisplay`, `Figure` (`PageSetup`, `legend`), `Panel` (`PanelBorder`, `InsetStyle`, `Shape`), `OperationLogEntry`. `PROJECT_FORMAT_VERSION = 6` (older projects migrated on load, `migrations.py`). `PageSetup`: `page_mm` (the preset's page, a reference), `size_mm` (the panel, exported), `height_mode` fit / fixed, `fits` |
| `migrations.py` | Raw-dict migrations of `project.json` applied before validation (1 → 2: `Figure.page` `PagePreset` → `PageSetup`; … 5 → 6: `PageSetup.height_mode = "fixed"`) |
| `canvas.py` | Canvas without Qt: content extents (estimate; `Extents` = panel id → box in page mm), fit height, panel size, `fit_scale` (largest factor at which the measured content fits) and `scale_content`, and the records of a one-page export (`canvas`, `panel`, `images`, `warnings` in PysternBlot's codes) — **shared-core candidate** (from PysternBlot `canvas.py`) |
| `figures.py` | Figure editing without Qt: create/rename figures, panels from library images (copy of display settings), move/resize/delete, `FigureEditor` gestures with snapshot undo/redo |
| `viewport.py` | Viewport = crop (pure geometry): uniform scale, zoom % (100 % = whole image fitted), pan, resize at constant scale, rotation about the crop centre, orientation mapping, where the image sits in its panel |
| `layout.py` | Layout tools (pure): align, distribute, grid with gap, nudge, same size, align magnification (µm per page-mm), auto-layouts (split channels, montage, condition grid) with `lock_group` |
| `preferences.py` | App preferences in `<workspace>/preferences.json`: the user's own page presets, default preset, layout gap, canvas outlines. Built-in presets always come from the catalog (never saved). Not project data, not logged |
| `journal_presets.py` | Journal presets catalog (`resources/journal_presets.json`, validated at load): `JournalPreset` (sizes + publisher, status, `unverified`, font range, journals, source, note), looked up by preset name. Only the `PagePreset` part is stored in a figure (snapshot); no project data |
| `archive.py` | `.pcarchive` export / import (light: OME-TIFF extracts of what the figures use; complete: raw files), streamed + hashed, untrusted-input checks — **shared-core** helpers (adapted) |
| `consistency.py` | Pre-export check (§2.9), pure: per row / column / lock group and per panel; `Issue(level, code, message, panel_ids, rule)`, levels critical / major / minor from one `RULES` table; rows / columns compare stains by identity, lock groups by index. Live in the Figures tab's Checks panel (ui/checks_panel.py, debounced after each committed gesture). `page_size` / `font_size` use the figure's preset snapshot and its catalog entry |
| `export.py` | Figure export (PDF, SVG, TIFF, PNG) from the shared scene, source-data export (OME-TIFF), source verification, metadata embedding, one log entry per export |
| `provenance.py` | Export sidecar (pure): per panel source + hash, crop as rendered, orientation, channels, flags, resolved labels, scale-bar basis, insets, shapes |
| `insets.py` | Dynamic insets (pure): create (2× magnification, placement), rectangle on the parent derived from the inset's crop, edit it back, follow-parent sync, links on copy/paste; replication (compatibility, stage positions, region / size links; `sync_group` keeps a linked group one inset repeated, `group_invariant_issues` checks it) |
| `labels.py` | Label tokens resolved at render time ([channels], [time…], [z…], [zoom], [image], [dataset], [tags], [kv:Key]); unresolved → "?" + reported |
| `selfcheck.py` | `--selfcheck`: offline check of an installed / packaged app (metadata, resources, Qt plugins, certifi's CA bundle loaded without connecting, render + export), run by the release builds |
| `update_check.py` | Opt-in update check, the only network access (no Qt): GitHub `/releases?per_page=10`, version parser, pre-release rule, install type and instruction, failure categories — **shared-core candidate** (from PysternBlot, adapted) |
| `scalebar.py` | Scale bar length on the page from the calibration and the viewport scale; reason when unavailable; non-isotropic pixels |
| `render.py` | `PanelRenderer`: raw plane(s) or max projection → crop by array slicing → `render_composite` → orientation; LRU cache keyed by source hash + settings |
| `readers/` | `ImageSource` interface (T, Z, C, Y, X; lazy `get_plane`); `open_image_ref` (original or light-archive extract, `extract.py`). `tiff.py`: plain TIFF, MetaMorph TIFF (XML), MetaMorph STK (UIC tags), T vs Z of a generic plane axis. `metamorph.py`: metadata parsing |
| `display.py` | window → gamma → invert → LUT → additive composite → RGB8; orientation; saturation; auto-window |
| `storage.py` | `Workspace` (atomic saves; refuses read-only projects and newer on-disk formats; edit locks), import **by reference**, SHA-256, `check_image`, relink (single + drive-prefix), copy into project, annotations, thumbnails |
| `paths.py` | `default_workspace()` (`~/.pycrograph`, `PYCROGRAPH_WORKSPACE`); standard library only |
| `project_lock.py` | Advisory per-project edit lock `projects/<id>/.lock` (atomic create, token, stale takeover, local-time display) — **shared-core** (from PysternBlot) |
| `plugin.py` | Pyblication plugin, protocol v1 (`describe`, `identify`, `open_project`, `open_project_send`, `open_project_live`); no Qt, read-only — **shared-core** (adapted from PysternBlot) |
| `live_link.py` | Live link protocol v1 without Qt: framing, requests, replies, events, `--canvas`, preview de-dup keys — **shared-core candidate** (from PysternBlot) |
| `logchain.py` | Hash-chained log — **shared-core** (verbatim from PysternBlot) |
| `jsonsafe.py` | Strict JSON — **shared-core** (verbatim) |
| `integrity.py` | Integrity report (JSON + HTML, exports re-checked) — **shared-core** (adapted) |
| `ui/main_window.py` | Tabs Home · Projects · Library · Figures · Preferences · About (opens on Home). Library tab = tree (left) · viewer (centre) · inspector (right); gesture commit; edit lock and read-only mode (`save()` is the single gate); update check (first-launch question, one check at a time) |
| `ui/home_tab.py` | Start page (PysternBlot style): logo, version, licence, big buttons to the entry points; emits intents only. `set_banner` (update check) |
| `ui/update_prefs.py`, `ui/update_worker.py`, `ui/update_banner.py` | Update check: the choice in QSettings (`updates/prompted`, `updates/check_enabled`), the background `QRunnable`, the Home banners and failure dialog — **shared-core candidates** (from PysternBlot) |
| `ui/projects_tab.py` | Project list (new / open / archive / restore), figures of the open project |
| `ui/figures_tab.py`, `ui/figure_canvas.py` | Figure selector, page canvas in mm at journal width, panel items (select, rubber band, move, resize handle), undo/redo, live-gesture commit, Preview · Info inspector |
| `ui/archive_dialog.py` | Archive level and optional contents |
| `ui/export_dialogs.py` | Consistency dialog (click selects panels; "Export anyway") and export settings dialog |
| `ui/content_extent.py` | What Qt draws, measured: `scene_extents` (each panel plus its outside labels, from the same overlays as the canvas and the export), `measure(project, figure)` on an offscreen scene (the fit height's and scale's measurer), `label_overlaps` |
| `ui/panel_handle.py` | Panel edge handles (right; bottom when fixed): 0.5 mm steps, live size tag, one commit on release — **shared-core candidate** (from PysternBlot) |
| `ui/scene_builder.py` | Panel visual + overlay builder shared by canvas and export; `export_scene` (decorations off, native rasters) |
| `ui/live_link.py` | `LiveLink`: local socket server and live preview (own renderer, capped rasters, atomic write) — **shared-core candidate** (from PysternBlot) |
| `ui/replicate_dialog.py` | Replicate-inset dialog (targets, compatibility, mode, keep linked) |
| `ui/insets_inspector.py` | Insets & Shapes tab: create inset, inset style and follow flags, shapes (draw, list, style, delete, copy/paste) |
| `ui/labels_inspector.py` | Labels tab: labels, scale bar and border of all selected panels |
| `ui/panel_overlays.py` | Labels, scale bar, border, inset rectangles / borders / numbers and shapes as vector child items of each panel (page mm), tagged by kind for the export; interactive inset rectangles and shapes |
| `ui/page_setup.py` | Page setup dialog: Page (preset, or a Custom page size) and Panel (width: full page / publisher width / typed; height: fit / fixed), orientation, pages, background, grid, snap |
| `ui/panel_inspector.py` | Preview tab: edits all selected panels with mixed states; viewport mini-view, zoom, rotation/flips, T/Z + max projection, channel controls by index, copy/paste rendering and viewport, image defaults, replace image |
| `ui/info_tabs.py` | Preferences (editable journal presets, default preset, Software updates box) and About (Legal / Copyright & Credits / Repository, as in PysternBlot) |
| `credits.py` | Authors, copyright line, third-party list, citation and DOI line from the bundled `CITATION.cff` (Home and About tabs) |
| `ui/library_panel.py` | Virtual tree, search/rating filter, metadata, tags / rating / key–values |
| `ui/channel_controls.py` | One channel: visibility, LUT, histogram gates, Black/White, gamma, invert, saturation; mixed state for multi-panel editing |
| `ui/workers.py` | Background hashing (`QThreadPool`, one file at a time) |
| `ui/zoomable_graphics_view.py`, `ui/levels_histogram.py` | **shared-core** (verbatim from PysternBlot) |

Files copied from PysternBlot carry a `# SHARED-CORE candidate (from PysternBlot: <path>)`
header (checked by `tests/test_project_hygiene.py`). They are extracted into a
common package once both apps use them; PysternBlot itself is not modified.

## Images are registered by reference

`register_image()` stores the absolute path, size, mtime, reader + version and
parsed metadata; the SHA-256 is computed afterwards in the background
(`set_image_hash`). `check_image()` is cheap (exists + size + mtime);
`verify_hash=True` re-reads the file. A relink is only accepted when the new
file hashes to the recorded SHA-256. When the external drive is remounted
under another name (`/Volumes/LaCie` → `/Volumes/LaCie 1`), relinking one
image offers the same prefix change for every other missing image.

## Display pipeline

For each visible channel: `raw → [black, white] → x**(1/gamma) → invert → × LUT colour`,
summed over channels, clipped, quantised once to RGB8. The window/gamma curve
is precomputed into a 65 536-entry table per channel. Rotation (multiples of
90°) and flips act on the final RGB; nothing is resampled.

Saturation is computed on the raw plane against `2**bit_depth − 1` (MetaMorph
`bits-per-pixel`, else the dtype width), with PysternBlot's 3×3 erosion to
separate solid saturated structures from hot pixels.

## Operation log

Every model change is logged once per gesture (slider release, field commit,
or 700 ms without a tick), then the project is saved: `project.json` and the
log never disagree. Field paths look like `display.channels[1].white`.

## Figures

Scene unit = 1 mm; pages are stacked vertically (`Panel.page`). The canvas
never writes the model: on mouse release it reports changed geometry once,
and `FigureEditor` applies it as one gesture — snapshot before, mutate, one
log entry per panel added / removed / changed (`target_type="panel"`,
`asset_sha256` = the panel's image), push the (before, after) snapshots on
the undo stack, save. Undo/redo restore a snapshot and are logged the same
way (`figure.undo` / `figure.redo`). The undo stack is in memory only.

Continuous controls (sliders, mini-view drag, wheel zoom) use
`FigureEditor.edit(..., final=False)`: every tick changes the model and
redraws; the gesture is committed on release, after 700 ms idle, or when
anything else happens. Log field paths name the changed leaves
(`channels[1].white`, keyed by channel index; `crop.x`).

Layout tools run as one `FigureEditor.layout()` gesture each
(`figure.layout.*`, one entry per panel changed or added). The canvas moves
the selection itself as one block: the grabbed panel snaps to alignment
guides (edges/centres of other panels and of the page) or else to the grid,
and every selected panel gets the same offset. Outlines, selection,
handles, guides and the page border are decorations
(`FigureScene.decorations`), off for exports.

The viewport is `Panel.crop` (raw pixels). The panel shows it at one
uniform scale; the canvas draws only the part of the crop that lies on the
image, at its proportional place, clipped to the panel — the image is never
stretched and the rest is page background.

On screen, panels are decimated by an integer stride to at most 1024 px per
side (no interpolation); export will render at native crop resolution.

### Lock groups

`Panel.lock_group` shares **black, white, gamma, LUT and invert per channel
index** between the panels of a group — never visibility, T/Z, projection,
crop, orientation or labels. `FigureEditor.edit()` propagates: locked fields
changed on the first edited panel of a group (or the typed values, passed as
`lock_values`) are applied to every other member, clamped to each image's
bit depth; members lacking the channel are skipped. It happens inside the
same gesture: one undo step, one log entry per panel changed. Locking a
selection syncs the others to its first panel.

### Labels, scale bar, border

Overlays are rebuilt from the model whenever a panel changes (and live while
resizing): child `QGraphicsTextItem` / `QGraphicsRectItem`s of the panel item
in page mm, tagged with `data(KIND_KEY)` = `label`, `scalebar`,
`scalebar-text` or `border`, so export can keep text as text. Each panel item
holds Python references to its overlays (PySide does not keep a child of a
Python-subclassed item alive on its own).

### Insets and shapes

An inset is a Panel with `inset_of` + `InsetStyle`; its crop is the only
record of the region. The rectangle on the parent is derived at render
(`insets.rect_on_parent`, through `viewport.raw_rect_to_panel`), and
editing it writes the inset's crop (`insets.set_from_parent_rect`). Follow
flags are applied by `FigureEditor.edit` after the edit and lock
propagation, in the same gesture. Shapes are stored in raw pixels and drawn
through `viewport.raw_to_panel`, so they follow crop, zoom and orientation;
stroke widths are page points. Shapes and inset rectangles sit in a clipping
container the size of the panel. Interactive overlay items only react when
their panel is selected, and commit after their mouse handler returns (the
commit rebuilds the overlays).

Tests: `tests/conftest.py` makes any unexpected modal dialog fail the test
(offscreen, a dialog would block forever).

### Canvas: page and panel

The page (`PageSetup.page_mm`, the preset's width × maximum height) is a
reference: the editor draws it as a white sheet, the panel
(`PageSetup.size_mm`, what is exported) outlined on it, the rest shaded,
dashed guides at the publisher's other widths, and the edge handles. These
are built only when `FigureScene.editor` is set and the figure has one page;
every one is a decoration that takes no mouse button (panning and the
rubber band work over the sheet), and `export_scene` never builds them.
Orientation turns only the panel.

A **fit** panel (`height_mode == "fit"`, one portrait page) has its height
set to the lowest panel or outside label. `FigureEditor` is Qt-free, so it
takes a measurer (`ui/content_extent.measure`, the same overlays Qt draws;
`canvas.estimated_extents` without Qt). The fit is applied inside each
commit, undo and redo (same log batch, same undo step); `refit(note)` is a
logged, non-undoable `figure.page.fit` for label text changed outside the
editor (stains, tags, key-values, dataset rename / hide / membership; the
plane-axis hook is defensive, since `set_plane_axis` refuses an image used
in a figure, and calibration is read from the file, never edited) and
before an export. Displaying or opening a figure never refits (fonts
differ between computers).

## Export and provenance

`ui/scene_builder.export_scene` builds the same scene as the canvas
(`FigureScene.populate`) with editor decorations off and every panel raster
at native crop resolution (`PanelRenderer.render(max_side=None)`: only the
part of the crop on the image, placed with `viewport.image_rect_mm`).
`export.py` renders a page rect of that scene into `QPdfWriter` (lossless
image hint, fonts embedded, XMP), `QSvgGenerator` (+ `<metadata>`) or a
`QImage` at the chosen dpi (TIFF via tifffile with resolution tags, PNG with
pHYs + text chunks). Order: verify sources → write the sidecar
(`provenance.py`) and hash it → write the file(s) embedding that hash →
hash them → one log entry (`export.figure` / `export.sources`). The
integrity report lists every logged export and re-hashes its files.

Every figure export is staged: the files are written as `.part` and moved
into place together (`_install`), after a last `before_replace` check (the
edit lock; for Keep, the target). The PDF page is Qt's whole-point page
(`ceil`); the scene is drawn 1:1 at the top, then every `/MediaBox` and
`/TrimBox` is patched in place, same byte length, on a memory map of the
`.part` file, to the exact panel size (`PdfPageBoxError` for anything Qt
did not write: nothing installed, nothing logged). The SVG root
`width`/`height` are rewritten exactly. A one-page export records
`canvas.records()` in its log entry and sidecar (v3), with the consistency
issues computed on the export scene's measured extents.

## Archives

`.pcarchive` = zip: `pcarchive/manifest.json` (SHA-256 + size of every
member, SHA-256 of the project state, level, log-chain status) and
`pcarchive/project/` mirroring a project directory (`project.json`, plus
`images/` for a complete archive or `extracts/` for a light one), optional
`exports/` and `reports/`. The archived project.json has its image refs
relinked inside the archive and one `project.archive` log entry saying so;
the live project logs `export.archive`. A light extract keeps only the
planes and region the figures use; its ImageRef keeps the original metadata
and SHA-256 and gains `extract`, and `readers/extract.ExtractSource`
presents it with the original geometry (zeros outside the region, planes not
archived refused). Import: container checks, every member streamed into a
staging directory outside the workspace and hashed, project-state hash, log
chain and image records checked; then a new project is created and
`project.import_archive` logged. Image members are stored uncompressed (raw
data does not compress), so the compression-ratio limit (1000:1) flags bombs;
text members have their own cap (200:1, 64 MB) and the exporter stores a text
member uncompressed when it would come near it. Free disk space (members + 5 %)
is checked in the staging and workspace locations first.

Provenance of restored light extracts: `provenance.extract_block` (export
sidecar, source-data sidecar, PDF info page, integrity report) says the
original is not present, gives the extract's own SHA-256 (the one verified)
and the original's as recorded only; the consistency check adds an info item.

## Pyblication plugin and edit locks

`plugin.py` implements Pyblication's plugin protocol v1 (Pyblication's
`docs/plugin-protocol.md`; user-facing: `docs/concepts/pyblication-plugin.md`),
registered as the `pyblication.plugins` entry point `pycrograph`. Pycrograph
never imports Pyblication. Rules:

- **No Qt in the plugin's import chain.** It imports the standard library,
  `paths.py` and, lazily, `models` / `migrations` / `logchain` (pydantic only);
  never `storage`, `export` (QPdfWriter), `provenance` (imports `render`) or
  `ui`. project.json is read as raw JSON. A subprocess test checks that PySide6
  stays out of `sys.modules`.
- **Read-only.** `identify` hashes the export, finds the `export.figure` entry
  listing it (`new_value.files[*].sha256`), and reports project.json, the
  sidecar (if its hash matches the log) and the raw images, taken from the
  sidecar's panel records (fallback: the figure's current panels), each
  resolved like `Workspace.resolve_image_path`. It ignores edit locks.
- `open_project` runs `sys.executable -m pycrograph --project <id>` in a new
  session, with `PYCROGRAPH_WORKSPACE` inferred from the project path.
- The export's log entry is saved before the window reports "Exported"
  (`tests/test_pyblication_ui.py`).

`project_lock.py` (from PysternBlot) is the per-project edit lock for
several windows or installations on one workspace. `Workspace` keeps
`held_locks` (id → token) and `read_only_ids`. `save_project` refuses a
read-only id (`ProjectReadOnlyError`) and a project.json whose on-disk format
is newer (`ProjectFormatTooNewError`, also raised on load) or that cannot
be read as a project (`ProjectFormatError`). The check decodes only the
leading `"project"` object when it fits in the first 8 KB, and parses the
whole file otherwise. `MainWindow`
takes the lock in `open_project_by_id` (read-only / open anyway / cancel),
releases it in `_close_project` and `closeEvent`, and gates every save in
`save()`: skipped when read-only, and the token is re-checked so a window
whose lock was taken over turns read-only. Imports and exports refuse up front
in read-only mode. Releasing a lock removes the project folder with
`os.rmdir` only, if nothing else is left in it. The lock is never read by
the plugin or archived.

**Keep this version** (`--project`, `--figure`, `--export-to`; parsed in
`main.check_send_args`, Qt-free; `app.apply_launch_options`):
`FiguresTab.keep_version` writes the target figure (whichever is displayed)
with fixed PDF settings through `export.export_figure(..., before_replace=…)`:
refit, consistency check, then the write and its records, so the reply, the
log entry and `identify()` carry the same `canvas`/`panel`. Staged files
`.<name>.part` are moved into place by `export._install`: fsync, re-check the
target (`KeepRefused`) and the edit lock (`EditLockLost`), back up, replace
the sidecar and then the PDF, fsync the folder. A failure before or during the
replaces restores both files. After both replaces, a failed folder fsync only
warns. `export.is_previous_export` is the overwrite guard. Keep returns a
`KeepResult` (ok only if the project was saved). The plugin's optional
`open_project_send` launches it.

**Live link** (`--preview-to`, `--link`, `--canvas`; PysternBlot's
`docs/live-link-protocol.md`, implemented unchanged):

- `live_link.py` (Qt-free, **shared-core candidate**): line framing (64 KiB),
  `parse_request`, replies and events, `--canvas` parsing and resolution
  against the built-in catalog (`requested_page`, `page_matches`), and
  `render_key`/`image_key`, the preview's de-dup digests.
- `main.check_live_options` (Qt-free) validates the options;
  `app.apply_launch_options` opens the project, enables Keep, shows one
  "Opened from Pyblication" dialog, asks the canvas question
  (`MainWindow.offer_requested_canvas`: one `FigureEditor.set_page` gesture),
  then `MainWindow.start_live_link`.
- `ui/live_link.py` (`LiveLink`, **shared-core candidate**): a
  `QLocalServer` (UserAccessOption; the name is probed first and a stale
  socket removed), one client at a time, the `closing`/`read_only` events.
  The preview is scheduled 500 ms after each successful `MainWindow.save()`,
  measures the fit height on a copy (`canvas.apply_fit`), renders with its own
  `PanelRenderer` (cache 32, rasters capped at the preset's dpi) through
  `export_scene` and `export._pdf` to a `.part` file, then `os.replace`. A
  socket `keep` calls `keep_version(interactive=False)`: the consistency
  dialog opens window-modal without a nested loop; replies go out from
  `on_done`. `busy` = a Keep in progress or `QApplication.activeModalWidget()`.
- `selfcheck.py` checks QtNetwork (QLocalServer listen/close); the macOS and
  Windows build workflows check that the bundle contains QtNetwork.
- `tools/live_link_probe.py` (development only) stands in for Pyblication.

`list_projects` also lists projects written by a newer Pycrograph, from
their raw JSON (`needs_newer_app`); opening one is refused.
`tests/test_format_version_guard.py` records a fingerprint of the `Project`
schema per `PROJECT_FORMAT_VERSION`, so a schema change without a version
bump (and migration) fails.

## Update check

The only network access, opt-in. At first launch (`app.run`, once the event
loop runs and only for a visible window) the user is asked once, default No;
closing the box is No. The choice is in QSettings, not in `preferences.json`
(it belongs to the installation, not to a workspace). Preferences › Software
updates changes it and has *Check for updates now*.

`update_check.py` makes one HTTPS GET to
`api.github.com/repos/TheBrickalista/Pycrograph/releases?per_page=10`
(`/releases/latest` ignores GitHub pre-releases, which an installed
pre-release must see), verified against certifi's CA bundle (system trust store if certifi is
missing), 3 s timeout, reply capped at 1 MB. Drafts and tags that do not match
`v?N(.N)*((a|b|rc)N)?` exactly are skipped; the highest version wins (1.0 ==
1.0.0; a < b < rc < final). Pre-releases (GitHub's flag, a missing flag, or an
a/b/rc version) are offered only when the installed version is itself a
pre-release, for every install type: from 0.3.0 every 0.x beta is a normal
release, and a/b/rc test builds are GitHub-only (never on PyPI). The instruction depends on the install: frozen app (Releases
page), git clone (`git fetch --tags && git checkout <tag>`) or pip
(`pip install -U pycrograph`, `--pre` for a pre-release).

Failures are classified (tls_certificate, network, http, bad_response,
unexpected) and never reported as up to date. The startup check is silent
when up to date, offline or rate-limited (HTTP 403 / 429); other failures get
a small banner with Details. A manual check answers with a dialog, or the
update banner (and switches to Home). The banner's *Release notes* opens
`RELEASES_PAGE_URL`, a constant, never a URL from the reply.

The check runs in a `QRunnable` on the window's own one-thread pool, one at a
time; the worker is kept referenced until it reports, and a result arriving
after the window closed is ignored. `PYCROGRAPH_FAKE_VERSION` overrides the
installed version for the check only (testing). The release builds bundle
certifi's data (`--collect-data certifi`); `--selfcheck` loads it without
connecting.

## Release pipeline

Mirrors PysternBlot (files marked shared-core). `publish.yml` runs on a
published GitHub release (or manually as a dry run): tests → sdist / wheel
(`uv build` with `ci/build-constraints.txt`, hash-pinned setuptools) + `twine
check` → `build-macos.yml` and `build-windows.yml` (called only after the tests
pass; they attach `Pycrograph-<tag>-macOS.zip` / `-Windows.exe` to the
release) → PyPI trusted publishing (environment `pypi`), skipped for
pre-releases. `scripts/make_version_file.py` validates the version (x.y.z or a
PEP 440 a/b/rc pre-release) for the release-tag check, Info.plist and the
Windows version resource. Both builds regenerate
`resources/THIRD_PARTY_NOTICES.txt` from their locked environment
(`scripts/make_third_party_notices.py`) before PyInstaller, bundle
`pycrograph/resources` (logo, icon, `LICENSE.txt`, notices, `CITATION.cff`)
and certifi's CA bundle (`--collect-data certifi`), and run `--selfcheck` on the artifact, which checks those files.
`tests/test_workflows_hardening.py` guards permissions, pinned actions and
runners, credentials, event data in shell, and the release gating.

## Format migrations

`load_project_file` parses the JSON, refuses newer versions, applies
`migrations.migrate_project_dict` and validates. A migration is logged
(`project.migrate`) in memory; the file is only rewritten — new format and
that entry together — at the next save.

## STK axis inference

An STK stores N planes in one IFD. If the per-plane wavelengths (UIC3) repeat
with a period c > 1 the planes are channel-interleaved (C = c). The remaining
axis is Z when the Z distances (UIC2) between plane groups are non-zero, else
T. Timestamps come from UIC2 creation date/time.

## Generic plane axis: T or Z

tifffile names a plane axis it cannot identify `I` (or `Q`, …): a
multi-page TIFF with one page per plane (axes `IYX`, e.g. MetaMorph output)
stores a Z-stack and a time-lapse the same way. When a series has exactly one such axis with more than one
plane, and no T or Z axis of its own, `TiffSource` maps it:

- **forced** (`plane_axis="T"|"Z"`): the user override, or the mapping
  recorded at import;
- **inferred** at import: Pycrograph reads per-plane z-positions when the
  file records them (currently MetaMorph `z-position`, one page per plane);
  Z if they form a regular series (`regular_z_step`: every
  value present, at least `MIN_PLANES_FOR_Z` = 3 planes, strictly monotonic,
  `std(|Δz|) / mean(|Δz|) ≤ Z_STEP_REL_TOL` = 10 %). Then `z_step` = mean
  |Δz| (µm, as written by MetaMorph) and there are no time offsets.
  Otherwise T, the old rule: a time-lapse at fixed focus has a constant z, one
  with autofocus moves z irregularly or both ways. Files without per-plane
  z-positions: T.

The decision is kept in `metadata.raw["tiff.axis_inference"]`, e.g.
`I→Z (MetaMorph z-position, step 0.5 µm)`, `I→T (default)`,
`I→Z (user override)`.

**Never re-inferred.** `ImageRef.metadata` is written once, by
`register_image` (or `set_plane_axis`); opening, rendering, thumbnails,
archives and Check Sources never refresh it from the file.
`readers.open_image_ref` reopens a file with the mapping the project
records (`recorded_plane_axis`: the override, else the letter in the
inference string, else T for images imported before the inference existed),
so a newer reader cannot change the shape of an image that panels and
display settings already index. Light-archive extracts read `ref.metadata`
(the archived T/Z indices) and cannot be switched.

**Override.** `ImageRef.plane_axis_override` (format 5) is set by
`storage.set_plane_axis(workspace, project, ref, "T"|"Z")`: it re-reads the
file with the override, replaces `ref.metadata`, resets the library position
to T1 Z1 and logs `image.set` (field `plane_axis`, old → new; the raw file
and its SHA-256 are untouched). It is refused when any figure panel or inset
shows the image: panels keep T / Z indices and projections that would point
at other planes, and remapping them is out of scope. Also refused for a
single plane, a file without a generic axis (STK, hyperstacks), an extract, or
a file changed since import. The mapping and inference string appear in the
Library info, the integrity report and the provenance sidecar
(`plane_axis`).
