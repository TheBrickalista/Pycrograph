# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""
Main window: top-level tabs Home · Projects · Library · Figures · Preferences ·
About. The app opens on Home (ui/home_tab.py: logo and entry-point buttons).

The Library tab is the session-1 view (tree on the left, single-image viewer
in the centre, per-channel inspector on the right); settings made there are
the image's defaults, copied into a panel by "Add to figure". The Figures
tab is the figure editor (ui/figures_tab.py).

Model changes follow PysternBlot's rule: the screen updates on every tick of
a continuous control, but one operation-log entry (old -> new) and one save
happen per gesture, so project.json and the hash-chained log never disagree.

Opening a project takes its edit lock (project_lock.py). If another window
or installation holds it, the user chooses: open read-only (default), open
anyway, or cancel. A read-only window never saves (so no log entry reaches
disk), imports or exports; save() is the single gate, and it also notices
when another window took the lock over (the window then turns read-only).

Update check (opt-in; Pycrograph's only network access, update_check.py):
asked once at first launch (maybe_prompt_and_check_updates, called by
app.run), choice in QSettings (update_prefs.py). One check at a time, in the
window's own one-thread pool; the running worker is kept referenced until it
reports. Results go to a banner at the top of Home (update_banner.py) or, for
"Check for updates now", a dialog; a result arriving after the window was
closed is ignored.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np
from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QGraphicsPixmapItem, QGraphicsScene,
    QHBoxLayout,
    QInputDialog, QLabel, QMainWindow, QMessageBox, QProgressDialog, QPushButton,
    QScrollArea, QSlider, QSplitter, QTabWidget, QToolBar, QVBoxLayout, QWidget,
)

from .. import __version__
from ..display import apply_orientation, auto_window, compute_saturation_stats, render_composite
from ..integrity import build_integrity_report, write_integrity_html, write_integrity_json
from ..models import ChannelSettings, ImageRef, Project, SaturationStats
from ..readers import (
    IMPORT_FILE_FILTER, ImageSource, UnsupportedImageError, open_image_ref, plane_axis_record,
)
from ..preferences import load_preferences, save_preferences
from ..render import PanelRenderer
from ..storage import (
    expected_sha256,
    HashCancelled, ProjectFormatError, ProjectReadOnlyError, RefStatus, RelinkError, Workspace,
    add_image_to_dataset, check_image, needs_newer_app,
    common_prefix_change, copy_into_project, create_dataset, log_operation, register_image,
    relink_by_prefix, relink_image, remove_image_from_dataset, rename_dataset,
    PlaneAxisError, set_dataset_hidden, set_image_annotation, set_image_hash, set_plane_axis,
    sha256_file, write_thumbnail,
)
from ..ui_text import plural
from ..update_check import OUTCOME_UP_TO_DATE, OUTCOME_UPDATE_AVAILABLE, should_show_auto_failure
from . import update_banner, update_prefs
from .channel_controls import ChannelControls
from .figures_tab import FiguresTab
from .home_tab import HomeTab
from .projects_tab import ProjectsTab
from .info_tabs import AboutTab, PreferencesTab
from .library_panel import LibraryPanel
from .update_worker import UpdateCheckWorker
from .workers import HashQueue
from .zoomable_graphics_view import ZoomableGraphicsView

IDLE_COMMIT_MS = 700          # same as PysternBlot gesture_commit
SECTION_STYLE = """
    QFrame#section {
        background: #f4f4f4;
        border: 1px solid #d2d2d2;
        border-radius: 8px;
    }
"""


def _format_time(seconds: float) -> str:
    if abs(seconds) >= 120:
        return f"{seconds / 60:.1f} min"
    return f"{seconds:.1f} s"


class MainWindow(QMainWindow):
    def __init__(self, workspace: Workspace, auto_open: bool = True):
        super().__init__()
        self.ws = workspace
        self.ws.ensure()
        self.project: Optional[Project] = None
        self.ref: Optional[ImageRef] = None
        self.source: Optional[ImageSource] = None
        self._planes: dict[int, np.ndarray] = {}
        self._saturation: dict[int, SaturationStats] = {}
        self._controls: dict[int, ChannelControls] = {}
        self._status: dict[str, str] = {}
        # Pending gesture: field path -> (image_id, old_value, new_value)
        self._pending: dict[str, tuple[str, Any, Any]] = {}
        # Read-only mode (another window holds the edit lock): its holder for
        # the banner, and whether the "changes are not saved" notice was shown.
        self._read_only_holder = None
        self._read_only_notice_shown = False

        self.setWindowTitle("Pycrograph")
        self.setMinimumSize(1000, 640)
        self.resize(1400, 860)

        self.hashq = HashQueue(self)
        self.hashq.progress.connect(self._on_hash_progress)
        self.hashq.finished.connect(self._on_hash_finished)
        self.hashq.failed.connect(self._on_hash_failed)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(IDLE_COMMIT_MS)
        self._idle_timer.timeout.connect(self.flush_pending)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(15)
        self._render_timer.timeout.connect(self._render)

        self.renderer = PanelRenderer(lambda ref: self.ws.resolve_image_path(self.project, ref))
        # Live link (--preview-to, --link): set by start_live_link() only.
        self.live_link = None
        self.canvas_request_error: Optional[str] = None
        self.keep_status_label: Optional[QLabel] = None
        self.live_link_label: Optional[QLabel] = None
        self.prefs = load_preferences(self.ws.root)
        # Update check: own pool (one thread), the running worker kept
        # referenced until it reports, whether it was "Check now", and
        # closeEvent's flag (a late result is ignored).
        self._update_pool = QThreadPool(self)
        self._update_pool.setMaxThreadCount(1)
        self._update_workers: set[UpdateCheckWorker] = set()
        self._update_manual = False
        self._closed = False
        self._build_ui()
        self._build_toolbar()
        self.statusBar().showMessage(f"Pycrograph {__version__} — workspace {self.ws.root}")

        if auto_open:
            projects = [m for m in self.ws.list_projects() if not needs_newer_app(m)]
            if projects:
                self.open_project_by_id(projects[0].id)
        self._update_enabled()

    # ================================================================== UI
    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)

        self.home = HomeTab()
        self.home.new_project_requested.connect(self.new_project)
        self.home.open_project_requested.connect(lambda: self.tabs.setCurrentWidget(self.projects))
        self.home.import_images_requested.connect(self._import_from_home)
        self.home.figures_requested.connect(lambda: self.tabs.setCurrentWidget(self.figures_tab))
        self.home.import_archive_requested.connect(self.import_archive_dialog)
        self.home.about_requested.connect(self.show_about)
        self.tabs.addTab(self.home, "Home")

        self.projects = ProjectsTab()
        self.projects.set_lister(lambda archived: self.ws.list_projects(include_archived=archived))
        self.projects.new_project_requested.connect(self.new_project)
        self.projects.open_project_requested.connect(self._open_from_projects)
        self.projects.archive_requested.connect(self._archive_from_projects)
        self.projects.export_archive_requested.connect(self.export_archive_dialog)
        self.projects.import_archive_requested.connect(self.import_archive_dialog)
        self.projects.figure_requested.connect(self.show_figure)
        self.projects.new_figure_requested.connect(self._new_figure_from_projects)
        self.tabs.addTab(self.projects, "Projects")

        self.library_tab = self._build_library_tab()
        self.tabs.addTab(self.library_tab, "Library")

        self.figures_tab = FiguresTab(self.renderer, save=self.save,
                                      before_gesture=self.flush_pending, prefs=self.prefs,
                                      save_prefs=self.save_prefs, workspace=self.ws)
        self.figures_tab.status_message.connect(lambda m: self.statusBar().showMessage(m, 4000))
        # Level counts of the live consistency check (permanent, right side).
        self.checks_label = QLabel("")
        self.checks_label.setToolTip("Consistency of the current figure (Figures › Checks)")
        self.statusBar().addPermanentWidget(self.checks_label)
        self.figures_tab.checks_changed.connect(self.checks_label.setText)
        self.figures_tab.image_defaults_changed.connect(self._on_image_defaults_changed)
        # The Add Images picker shows the Library's thumbnails / statuses and
        # imports through the one import flow below.
        self.figures_tab.library_state = lambda: (dict(self.library._thumbs), dict(self._status))
        self.figures_tab.import_handler = lambda dataset_id: self.import_images(dataset_id or None)
        self.figures_tab.is_read_only = lambda: self._is_read_only()
        self.figures_tab.edit_lock_lost = self.edit_lock_lost
        # Keep this version on the live link: no save dialog; the figure and
        # the window come to the front for the consistency dialog.
        self.figures_tab.save_quiet = lambda: self.save(quiet=True)
        self.figures_tab.reveal_figure = self.show_figure
        self.figures_tab.raise_window = self._raise_window
        self.figures_tab.kept.connect(self._show_kept)
        self.tabs.addTab(self.figures_tab, "Figures")

        self.preferences_tab = PreferencesTab(self.prefs, save=self.save_prefs)
        self.preferences_tab.set_update_check(update_prefs.update_check_enabled())
        self.preferences_tab.update_check_toggled.connect(self._on_update_check_toggled)
        self.preferences_tab.check_now_requested.connect(
            lambda: self.start_update_check(manual=True))
        self.tabs.addTab(self.preferences_tab, "Preferences")
        self.about_tab = AboutTab()
        self.tabs.addTab(self.about_tab, "About")

        self.tabs.currentChanged.connect(self._on_tab_changed)
        # Read-only banner above the tabs (_update_read_only_indicator).
        self.read_only_banner = QLabel()
        self.read_only_banner.setWordWrap(True)
        self.read_only_banner.setStyleSheet(
            "background: #fff4d6; color: #5c4400; border-bottom: 1px solid #e0c060; padding: 6px 10px;")
        self.read_only_banner.setVisible(False)
        central = QWidget()
        central_l = QVBoxLayout(central)
        central_l.setContentsMargins(0, 0, 0, 0)
        central_l.setSpacing(0)
        central_l.addWidget(self.read_only_banner)
        central_l.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.projects.refresh_requested()
        self.projects.set_open_project(None)
        self.tabs.setCurrentWidget(self.home)

    def _on_tab_changed(self, _index: int) -> None:
        self.flush_pending()                    # a gesture never spans two tabs
        self.figures_tab.flush()
        w = self.tabs.currentWidget()
        if w is self.projects:
            self.projects.refresh_requested()
            self.projects.set_open_project(self.project)

    def _build_library_tab(self) -> QWidget:
        split = QSplitter(Qt.Horizontal)

        self.library = LibraryPanel()
        self.library.setMinimumWidth(280)
        self.library.image_selected.connect(self._on_image_selected)
        self.library.annotation_committed.connect(self._on_annotation)
        self.library.context_action.connect(self._on_context_action)
        split.addWidget(self.library)

        centre = QWidget()
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(4, 4, 4, 4)
        self.view = ZoomableGraphicsView()
        self.view.setBackgroundBrush(QBrush(QColor("#2b2b2b")))
        self.scene = QGraphicsScene(self)
        self.pixmap_item = QGraphicsPixmapItem()
        self.pixmap_item.setTransformationMode(Qt.FastTransformation)   # show pixels as pixels
        self.scene.addItem(self.pixmap_item)
        self.placeholder = self.scene.addText("")
        self.placeholder.setDefaultTextColor(QColor("#d1d5db"))
        f = QFont()
        f.setPointSize(14)
        self.placeholder.setFont(f)
        self.view.setScene(self.scene)
        cl.addWidget(self.view, 1)

        nav = QHBoxLayout()
        # Only for files whose planes lie along one generic axis (tifffile
        # "I"): is it time or Z? (storage.set_plane_axis, logged)
        self.plane_axis_label = QLabel("Planes are:")
        self.plane_axis_combo = QComboBox()
        self.plane_axis_combo.addItem("Time", "T")
        self.plane_axis_combo.addItem("Z", "Z")
        self.plane_axis_combo.activated.connect(self._on_plane_axis_chosen)
        for w in (self.plane_axis_label, self.plane_axis_combo):
            w.setVisible(False)
            nav.addWidget(w)
        self.t_label = QLabel("T")
        self.t_slider = QSlider(Qt.Horizontal)
        self.z_label = QLabel("Z")
        self.z_slider = QSlider(Qt.Horizontal)
        for s in (self.t_slider, self.z_slider):
            s.setMinimum(0)
            s.valueChanged.connect(self._on_tz_moved)
            s.sliderReleased.connect(self.flush_pending)
        nav.addWidget(self.t_label)
        nav.addWidget(self.t_slider, 1)
        nav.addWidget(self.z_label)
        nav.addWidget(self.z_slider, 1)
        fit = QPushButton("Fit")
        fit.clicked.connect(self.view.fit_scene)
        nav.addWidget(fit)
        cl.addLayout(nav)
        self.info_label = QLabel("")
        self.info_label.setStyleSheet("color: #6b7280; font-size: 11px;")
        cl.addWidget(self.info_label)
        split.addWidget(centre)

        self.inspector_scroll = QScrollArea()
        self.inspector_scroll.setWidgetResizable(True)
        self.inspector_scroll.setMinimumWidth(380)
        self.inspector = QWidget()
        self.inspector_layout = QVBoxLayout(self.inspector)
        self.inspector_layout.setContentsMargins(6, 6, 6, 6)
        self.inspector_layout.setSpacing(8)
        self.inspector_scroll.setWidget(self.inspector)
        split.addWidget(self.inspector_scroll)

        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([320, 700, 400])
        self._show_placeholder("Create a project (New Project…) and import microscopy images (TIFF / STK).")
        self._rebuild_inspector()
        return split

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setIconSize(QSize(16, 16))
        tb.setMovable(False)
        self.addToolBar(tb)

        def act(text, slot, tip=""):
            a = QAction(text, self)
            a.triggered.connect(slot)
            if tip:
                a.setToolTip(tip)
            tb.addAction(a)
            return a

        act("New Project…", self.new_project)
        act("Open Project…", self.open_project)
        self.a_archive = act("Archive Project", self.archive_project,
                             "Soft-hide this project (restorable from Open Project…)")
        tb.addSeparator()
        self.a_dataset = act("New Dataset…", self.new_dataset)
        self.a_import = act("Import Images…", lambda: self.import_images(),
                            "Register files by reference (no copy). SHA-256 computed in background.")
        self.a_add_to_figure = act("Add to Figure", self.add_selected_to_figure,
                                   "Add the selected library image to the current figure "
                                   "(copies its display settings)")
        tb.addSeparator()
        self.a_verify = act("Check Sources", self.check_all_sources,
                            "Check every image file (exists, size, date); re-hash the changed ones")
        self.a_integrity = act("Integrity Report…", self.export_integrity)
        tb.addSeparator()
        act("About", self.show_about)
        # Shown only when launched with --export-to / --figure (enable_keep).
        # The Figures tab's own action: one enabled state and tooltip for the
        # toolbar and the tab's button.
        self._keep_separator = tb.addSeparator()
        self._keep_separator.setVisible(False)
        tb.addAction(self.figures_tab.a_keep)
        from .figures_tab import KEPT_NOTE_STYLE
        self.kept_note = QLabel("")
        self.kept_note.setStyleSheet(KEPT_NOTE_STYLE)
        self._kept_note_action = tb.addWidget(self.kept_note)
        self._kept_note_action.setVisible(False)
        self._kept_note_timer = QTimer(self)
        self._kept_note_timer.setSingleShot(True)
        self._kept_note_timer.timeout.connect(self._hide_kept_note)

    # ============================================ Keep this version
    def enable_keep(self, project_id: str, figure_id: str, path) -> None:
        """Show "Keep this version" (toolbar and Figures tab), writing figure
        figure_id of project project_id as a PDF to path (--export-to). It is
        enabled only while that project is open (whichever figure is
        displayed); the figure is selected and the Figures tab shown."""
        self.figures_tab.set_keep_target(project_id, figure_id, path)
        self._keep_separator.setVisible(True)
        if self.keep_status_label is None:
            # The last Keep (until the next one) and the live preview's
            # state, permanent in the status bar; hidden until used.
            self.keep_status_label = QLabel()
            self.keep_status_label.setVisible(False)
            self.statusBar().addPermanentWidget(self.keep_status_label)
            self.live_link_label = QLabel()
            self.live_link_label.setVisible(False)
            self.statusBar().addPermanentWidget(self.live_link_label)
        if self.project is not None and self.project.project.id == project_id \
                and self.project.figure(figure_id) is not None:
            self.show_figure(figure_id)

    def _show_kept(self, kept: dict) -> None:
        """After a Keep (from the button or from Pyblication): "✓ Kept
        HH:MM:SS" next to the button, in the toolbar and the Figures tab, for
        KEPT_NOTE_MS; "Kept HH:MM:SS · name · sha…" in the status bar until
        the next one; and the live preview is told (it writes only if the
        figure changed)."""
        from datetime import datetime

        from .figures_tab import KEPT_NOTE_MS
        when = datetime.fromisoformat(kept["timestamp_utc"]).astimezone()
        note = f"✓ Kept {when:%H:%M:%S}"
        tip = f"Kept as a new version of {kept['path']}\nSHA-256 {kept['sha256']}"
        for widget in (self.kept_note, self.figures_tab.kept_note):
            widget.setText(note)
            widget.setToolTip(tip)
        self._kept_note_action.setVisible(True)
        self.figures_tab.kept_note.setVisible(True)
        self._kept_note_timer.start(KEPT_NOTE_MS)
        label = self.keep_status_label
        if label is not None:
            name = Path(kept["path"]).name
            label.setText(f"Kept {when:%H:%M:%S} · {name} · {kept['sha256'][:8]}…")
            label.setToolTip(f"Last kept version: {kept['path']}\nSHA-256 {kept['sha256']}")
            label.setVisible(True)
        if self.live_link is not None:
            self.live_link.schedule()

    def _hide_kept_note(self) -> None:
        self._kept_note_action.setVisible(False)
        self.figures_tab.kept_note.setVisible(False)

    def _raise_window(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    # ============================================ live link
    def start_live_link(self, preview_to: str, link: str) -> None:
        """--preview-to and --link: the socket server named link, and the live
        preview of the --figure figure written to preview_to (the first one
        now). Needs enable_keep first."""
        from .live_link import LiveLink
        if self.live_link is not None:
            self.live_link.close()
        self.live_link = LiveLink(self, Path(preview_to), link)
        self.live_link.start()

    def note_canvas_request_error(self, error: str) -> None:
        """A --canvas that was not applied: the status bar says why, and the
        live link's replies carry canvas_request {ok: false, detail}."""
        self.canvas_request_error = error
        self.statusBar().showMessage(error, 30000)

    def offer_requested_canvas(self, request, ask=None) -> bool:
        """A valid --canvas: if the --figure figure is not laid out as
        requested (preset name, page size, panel size), ask once whether to
        use it. "Use it and scale the content" is offered only when the new
        panel would cut what is drawn. Yes: one logged gesture (one undo
        step) with the note "Requested by Pyblication at launch". Not asked
        in read-only mode, nor when the project or figure Pyblication named
        is not open; a figure of several pages cannot take it (noted as a
        canvas_request error). `ask(text, scale_k) -> "scale" | "use" |
        "keep"` replaces the question (tests). Returns True if applied."""
        from .. import canvas as CV
        from ..live_link import page_matches, requested_page
        tab = self.figures_tab
        fig = tab.keep_figure()
        if fig is None or self._is_read_only():
            return False
        if fig.page.n_pages > 1:
            self.note_canvas_request_error(
                "Canvas requested by Pyblication not applied: figure "
                f"“{fig.name}” has {fig.page.n_pages} pages (a canvas is one page).")
            return False
        if page_matches(fig.page, request):
            return False
        page = requested_page(fig.page, request)
        w, h = page.size_mm
        k = None
        cuts = bool(fig.panels) and CV.cuts_content(fig, tab.measure(fig), w,
                                                     None if page.fits else h)
        if cuts:
            k = CV.fit_scale(fig, tab.measure, w, None if page.fits else h)
        text = self._canvas_question(fig, request, cuts, k)
        choice = (ask or self._ask_canvas)(text, k if cuts else None)
        if choice not in ("scale", "use"):
            return False
        self.show_figure(fig.id)
        ed = tab.editor_for(fig)
        tab.flush()
        ed.set_page(page, scale=k if choice == "scale" else None,
                    label="Canvas requested by Pyblication",
                    note="Requested by Pyblication at launch")
        tab.refresh()
        if choice == "scale" and k is not None:
            tab._report_scaled(k)
        return True

    @staticmethod
    def _describe_page(fig) -> str:
        from ..canvas import record_preset_name
        page = fig.page
        pw, ph = page.page_mm
        w, h = page.size_mm
        name = record_preset_name(page.preset) or f"custom page {pw:g} × {ph:g} mm"
        height = "fit to the content" if page.fits else f"{h:g} mm high"
        return f"{name}; panel {w:g} mm wide, {height}"

    def _canvas_question(self, fig, request, cuts: bool, k) -> str:
        text = (f"Pyblication asks for this page and panel for figure “{fig.name}”:\n"
                f"    {request.describe()}\n\n"
                f"The figure is now:\n    {self._describe_page(fig)}\n")
        size = request.preset.font_size_pt if request.preset is not None else None
        if size is not None and abs(size - fig.page.preset.font_size_pt) > 1e-9:
            text += (f"\nLabels without their own size change from "
                     f"{fig.page.preset.font_size_pt:g} pt to {size:g} pt (the journal's size).\n")
        if cuts:
            text += ("\nAt this size, part of the figure would be cut off. "
                     + (f"Scaling the content (panel positions and sizes ×{k:.3g}; crops, text "
                        "and lines unchanged) makes it fit.\n" if k is not None else
                        "No scale makes it fit (labels alone need more room).\n"))
        text += ("\nThe change is recorded in the project's log; “Keep the current size” "
                 "leaves the figure as it is.")
        return text

    def _ask_canvas(self, text: str, k) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Canvas requested by Pyblication")
        box.setText(text)
        scale = box.addButton("Use it and scale the content", QMessageBox.AcceptRole) \
            if k is not None else None
        use = box.addButton("Use it", QMessageBox.AcceptRole)
        keep = box.addButton("Keep the current size", QMessageBox.RejectRole)
        box.setDefaultButton(scale or use)
        box.exec()
        clicked = box.clickedButton()
        if scale is not None and clicked is scale:
            return "scale"
        return "use" if clicked is use else ("keep" if clicked is keep else "keep")

    def _update_enabled(self) -> None:
        has = self.project is not None
        self.home.set_project_open(has)
        for a in (self.a_archive, self.a_dataset, self.a_import, self.a_verify, self.a_integrity):
            a.setEnabled(has)
        self.a_add_to_figure.setEnabled(has and self.ref is not None)
        title = f"Pycrograph — {self.project.project.name}" if has else "Pycrograph"
        self.setWindowTitle(title + (" — read-only" if self._is_read_only() else ""))

    def _section(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("section")
        frame.setStyleSheet(SECTION_STYLE)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(10, 8, 10, 10)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-weight: 600; font-size: 12px;")
        lay.addWidget(lbl)
        return frame, lay

    def _rebuild_inspector(self) -> None:
        while self.inspector_layout.count():
            item = self.inspector_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._controls.clear()
        ref = self.ref
        if ref is None:
            lbl = QLabel("Select an image in the library.")
            lbl.setStyleSheet("color: #6b7280;")
            self.inspector_layout.addWidget(lbl)
            self.inspector_layout.addStretch(1)
            return

        title = QLabel("Display (non-destructive)")
        title.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.inspector_layout.addWidget(title)

        frame, lay = self._section("Orientation")
        row = QHBoxLayout()
        for text, tip, slot in (("⟲", "Rotate 90° counter-clockwise", lambda: self._rotate(-90)),
                                ("⟳", "Rotate 90° clockwise", lambda: self._rotate(90)),
                                ("⇋", "Flip horizontally", lambda: self._flip("flip_horizontal")),
                                ("⇵", "Flip vertically", lambda: self._flip("flip_vertical"))):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setFixedWidth(36)
            b.clicked.connect(slot)
            row.addWidget(b)
        self.orient_label = QLabel()
        row.addWidget(self.orient_label, 1)
        lay.addLayout(row)
        self.inspector_layout.addWidget(frame)
        self._update_orient_label()

        full_scale = ref.metadata.full_scale
        for info in ref.metadata.channels:
            cs = self._channel_settings(info.index)
            w = ChannelControls(info, cs, full_scale)
            w.set_stain(ref.channel_stains.get(info.index, ""))
            w.changed.connect(self._on_channel_changed)
            w.stain_committed.connect(self._on_stain)
            w.auto_requested.connect(self._on_auto)
            self._controls[info.index] = w
            self.inspector_layout.addWidget(w)
        self.inspector_layout.addStretch(1)

    def _show_placeholder(self, text: str) -> None:
        self.pixmap_item.setPixmap(QPixmap())
        self.placeholder.setPlainText(text)
        self.placeholder.setVisible(True)
        self.scene.setSceneRect(self.placeholder.boundingRect())
        self.view.fit_scene()

    # ============================================================ projects
    def new_project(self) -> None:
        name, ok = QInputDialog.getText(self, "New project", "Project name:")
        if not ok or not name.strip():
            return
        self._close_project()
        project = self.ws.create_project(name)
        self.ws.acquire_lock(project.project.id)          # a new id: always free
        self.project = project
        self._set_read_only(project.project.id, False)
        create_dataset(self.project, "Unsorted")
        self.save()
        self._after_project_opened()

    def open_project(self) -> None:
        metas = self.ws.list_projects(include_archived=True)
        if not metas:
            QMessageBox.information(self, "Open project", "No project in this workspace yet.")
            return
        labels = [f"{m.name}{'  (archived)' if m.is_archived else ''}"
                  f"{'  (needs a newer Pycrograph)' if needs_newer_app(m) else ''}"
                  f"  —  {m.modified_utc or m.created_utc}" for m in metas]
        choice, ok = QInputDialog.getItem(self, "Open project", "Project:", labels, 0, False)
        if not ok:
            return
        meta = metas[labels.index(choice)]
        self.open_project_by_id(meta.id)
        if meta.is_archived and self.project is not None and self.project.project.id == meta.id:
            if QMessageBox.question(self, "Archived project",
                                    "This project is archived. Restore it?") == QMessageBox.Yes:
                if not self._refuse_if_read_only("restore it"):
                    self.ws.set_project_archived(self.project, False)

    def open_project_by_id(self, project_id: str) -> None:
        """Load, take the edit lock (or ask: read-only / anyway / cancel),
        then switch. A project written by a newer Pycrograph is refused."""
        try:
            project = self.ws.load_project(project_id)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Open project", f"Cannot open project:\n{exc}")
            return
        read_only = self._begin_editing(project_id)
        if read_only is None:                                   # cancelled
            return
        holder = self._read_only_holder
        self._close_project(keep_lock=project_id)
        self.project = project
        self._read_only_holder = holder
        self._set_read_only(project_id, read_only)
        self._after_project_opened()

    # ============================================= edit lock / read-only
    def _begin_editing(self, project_id: str) -> Optional[bool]:
        """Take project_id's edit lock. If another window or installation
        holds it, ask. Returns read-only (True / False), or None on cancel
        (nothing changed: the current project stays open)."""
        self._read_only_holder = None
        result = self.ws.acquire_lock(project_id)
        if result.acquired:
            return False
        choice = self._ask_lock_choice(result.holder)
        if choice == "cancel":
            return None
        if choice == "anyway":
            self.ws.force_lock(project_id)
            return False
        self._read_only_holder = result.holder
        return True

    def _ask_lock_choice(self, holder) -> str:
        """"read_only" (default), "anyway" or "cancel"."""
        who = holder.describe() if holder is not None else "an unknown Pycrograph (unreadable lock)"
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("Project already open")
        msg.setText(f"This project is being edited in another Pycrograph:\n{who}\n\n"
                    "Editing it in both could lose changes.")
        read_only = msg.addButton("Open read-only", QMessageBox.AcceptRole)
        anyway = msg.addButton("Open anyway", QMessageBox.DestructiveRole)
        msg.addButton(QMessageBox.Cancel)
        msg.setDefaultButton(read_only)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked is read_only:
            return "read_only"
        if clicked is anyway:
            return "anyway"
        return "cancel"

    def _is_read_only(self) -> bool:
        return self.project is not None and self.project.project.id in self.ws.read_only_ids

    def _set_read_only(self, project_id: str, read_only: bool) -> None:
        if read_only:
            self.ws.read_only_ids.add(project_id)
        else:
            self.ws.read_only_ids.discard(project_id)
            self._read_only_holder = None
        self._read_only_notice_shown = False
        self._update_read_only_indicator()
        if self.live_link is not None:
            self.live_link.read_only_changed(project_id, read_only)

    def _update_read_only_indicator(self) -> None:
        read_only = self._is_read_only()
        if read_only:
            holder = self._read_only_holder
            who = f" ({holder.describe()})" if holder is not None else ""
            self.read_only_banner.setText(
                f"Read-only: this project is being edited in another Pycrograph{who}. "
                "Changes are not saved; nothing can be imported or exported. "
                "Reopen the project to edit it once the other window has closed it.")
        self.read_only_banner.setVisible(read_only)
        self._update_enabled()

    def _notify_change_not_saved(self) -> None:
        """Once per read-only opening: say that changes are not saved."""
        if self._read_only_notice_shown:
            return
        self._read_only_notice_shown = True
        text = "This project is open read-only: changes are not saved."
        self.statusBar().showMessage(text, 10000)
        QMessageBox.information(self, "Read-only", text)

    def _refuse_if_read_only(self, action: str) -> bool:
        """For actions that write (imports, exports, relinks…): True, after
        saying so, if the current project is open read-only."""
        if not self._is_read_only():
            return False
        QMessageBox.information(self, "Read-only",
                                f"This project is open read-only, so you cannot {action}. "
                                "Imports and exports are recorded in the project's log.")
        return True

    def _may_write(self, quiet: bool = False) -> bool:
        """False (with the matching notice, unless quiet) when a save must be
        skipped: the project is open read-only, or our edit lock was taken
        over by another window ("Open anyway"), which switches this one to
        read-only."""
        if self._is_read_only():
            if not quiet:
                self._notify_change_not_saved()
            return False
        if self.edit_lock_lost(action="save", quiet=quiet):
            return False
        return True

    def edit_lock_lost(self, action: str = "save", quiet: bool = False) -> bool:
        """True when another window took this project's edit lock over: this
        window then turns read-only and (unless quiet) says so once. Checked
        before every save, and before an export starts and again right
        before its files are replaced, so no file is written that the log
        could not record."""
        if self.project is None:
            return False
        pid = self.project.project.id
        if pid not in self.ws.held_locks or self.ws.still_holds_lock(pid):
            return False
        self.ws.held_locks.pop(pid, None)
        self._read_only_holder = self.ws.locked_by_other(pid)
        self._set_read_only(pid, True)
        self._read_only_notice_shown = True                # this message says it
        self._update_enabled()
        if not quiet:
            what = ("your last change was not saved" if action == "save"
                    else "nothing was exported")
            QMessageBox.warning(
                self, "Project opened elsewhere",
                f"Another Pycrograph took over editing this project; {what}.\n\n"
                "This window is now read-only. Reopen the project to edit it again.")
        return True

    def archive_project(self) -> None:
        if self.project is None:
            return
        if QMessageBox.question(self, "Archive project",
                                f"Archive “{self.project.project.name}”? It is hidden, not deleted, "
                                "and can be restored from Open Project….") != QMessageBox.Yes:
            return
        if self._refuse_if_read_only("archive it"):
            return
        self.flush_pending()
        self.ws.set_project_archived(self.project, True)
        self._close_project()
        self._update_enabled()
        self.projects.refresh_requested()

    def _close_project(self, keep_lock: Optional[str] = None) -> None:
        """Close the current project (pending gestures saved first) and
        release its edit lock, unless it is keep_lock (being reopened)."""
        old = self.project
        self.flush_pending()
        if old is not None:
            pid = old.project.id
            self.ws.read_only_ids.discard(pid)
            if pid != keep_lock:
                self.ws.release_lock(pid)
        self._read_only_holder = None
        self.hashq.cancel_all()
        self._close_source()
        self.project = None
        self.ref = None
        self._status.clear()
        self.figures_tab.set_project(None)
        self.projects.set_open_project(None)
        self.home.set_project_open(False)
        self.library.set_project(None)
        self._rebuild_inspector()
        self._show_placeholder("No project open.")
        self._update_read_only_indicator()

    def _after_project_opened(self) -> None:
        p = self.project
        self.library.set_project(p)
        self.figures_tab.set_project(p)
        self.projects.set_open_project(p)
        self.projects.refresh_requested()
        self._update_enabled()
        for ref in p.images.values():
            thumb = self.ws.thumbnail_path(ref.id)
            if thumb.is_file():
                self.library.set_thumbnail(ref.id, thumb)
        self.check_all_sources(quiet=True)
        if not p.images:
            self._show_placeholder("Import images (Import Images…) into a dataset.")

    def save(self, quiet: bool = False) -> bool:
        """The single save gate (every gesture, import, export…): skipped in
        read-only mode, or when the edit lock was lost (see _may_write).
        quiet: no dialog (a Keep requested on the live link replies instead).
        Returns whether the project was saved; a save is followed by the live
        preview (500 ms later, if the figure changed)."""
        if self.project is None or not self._may_write(quiet):
            return False
        try:
            self.ws.save_project(self.project)
        except (ProjectReadOnlyError, ProjectFormatError) as exc:
            if quiet:
                self.statusBar().showMessage(f"Project not saved: {exc}", 15000)
            else:
                QMessageBox.warning(self, "Project not saved", str(exc))
            return False
        if self.live_link is not None:
            self.live_link.schedule()
        return True

    def save_prefs(self) -> None:
        save_preferences(self.ws.root, self.prefs)

    def _import_from_home(self) -> None:
        """Home → Import Images: the toolbar's import flow, then the Library
        tab to see what was registered."""
        if self.import_images():
            self.tabs.setCurrentWidget(self.library_tab)

    def _open_from_projects(self, project_id: str) -> None:
        if self.project is None or self.project.project.id != project_id:
            self.open_project_by_id(project_id)
        if self.project is not None:
            self.tabs.setCurrentWidget(self.library_tab)

    # ============================================================ .pcarchive
    def _progress(self, title: str, text: str):
        """(progress(done, total), cancelled(), dialog) for long archive I/O."""
        dlg = QProgressDialog(text, "Cancel", 0, 1000, self)
        dlg.setWindowTitle(title)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(400)

        def progress(done: int, total: int) -> None:
            dlg.setValue(int(1000 * done / total) if total else 1000)
            QApplication.processEvents()
        return progress, dlg.wasCanceled, dlg

    def export_archive(self, path, level: str = "light", include_exports: bool = False,
                       include_report: bool = False, allow_modified: bool = False):
        """Archive the open project; one log entry, then save. Returns the
        ArchiveResult, or None (refused / cancelled, nothing written)."""
        from ..archive import ArchiveCancelled, ArchiveError, export_archive
        if self.project is None or self._refuse_if_read_only("export an archive of it"):
            return None
        if self.edit_lock_lost(action="export"):
            return None
        self.flush_pending()
        self.figures_tab.flush()
        progress, cancelled, dlg = self._progress("Export archive", f"Writing {Path(path).name}…")
        try:
            result = export_archive(self.ws, self.project, path, level, include_exports,
                                    include_report, allow_modified, progress, cancelled)
        except ArchiveCancelled:
            self.statusBar().showMessage("Archive cancelled (nothing written)", 5000)
            return None
        except (ArchiveError, OSError) as exc:
            QMessageBox.warning(self, "Export archive", f"Archive refused:\n\n{exc}")
            return None
        finally:
            dlg.close()
        if not self.save():
            QMessageBox.warning(self, "Archive not recorded",
                                f"{result.path.name} was written, but the project could not be "
                                "saved, so the archive is not recorded in its log.")
            return result
        self.statusBar().showMessage(
            f"Archive written ({result.level}, {result.n_members} members): {result.path.name}"
            + (f" — {'; '.join(result.warnings)}" if result.warnings else ""), 8000)
        return result

    def export_archive_dialog(self) -> None:
        if self.project is None or self._refuse_if_read_only("export an archive of it"):
            return
        from .archive_dialog import ArchiveDialog
        dlg = ArchiveDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        default = str(Path.home() / f"{self.project.project.name}_{dlg.level()}.pcarchive")
        path, _ = QFileDialog.getSaveFileName(self, "Export archive", default,
                                              "Pycrograph archive (*.pcarchive)")
        if path:
            self.export_archive(path, dlg.level(), dlg.include_exports.isChecked(),
                                dlg.include_report.isChecked())

    def import_archive(self, path):
        """Verify and import a .pcarchive as a NEW project, then open it."""
        from ..archive import ArchiveCancelled, ArchiveError, import_archive
        progress, cancelled, dlg = self._progress("Import archive", f"Verifying {Path(path).name}…")
        try:
            result = import_archive(self.ws, path, progress, cancelled)
        except ArchiveCancelled:
            self.statusBar().showMessage("Import cancelled (nothing written)", 5000)
            return None
        except (ArchiveError, OSError) as exc:
            QMessageBox.warning(self, "Import archive", f"Archive refused (nothing imported):\n\n{exc}")
            return None
        finally:
            dlg.close()
        self.open_project_by_id(result.project.project.id)
        self.projects.refresh_requested()
        self.statusBar().showMessage(
            f"Imported “{result.project.project.name}” ({result.level} archive, "
            f"{result.n_members_verified} members verified)", 8000)
        return result

    def import_archive_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import archive", str(Path.home()),
                                              "Pycrograph archive (*.pcarchive)")
        if path:
            self.import_archive(path)

    def _archive_from_projects(self, project_id: str, archived: bool) -> None:
        if self.project is not None and self.project.project.id == project_id:
            if archived:
                self.archive_project()
            elif not self._refuse_if_read_only("restore it"):
                self.ws.set_project_archived(self.project, False)
            self.projects.refresh_requested()
            return
        holder = self.ws.locked_by_other(project_id)
        if holder is not None:
            QMessageBox.information(self, "Archive project",
                                    "This project is being edited in another Pycrograph "
                                    f"({holder.describe()}); it was not changed.")
            return
        try:
            other = self.ws.load_project(project_id)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Archive project", f"Cannot open project:\n{exc}")
            return
        self.ws.set_project_archived(other, archived)
        self.projects.refresh_requested()

    # ============================================================= figures
    def show_figure(self, figure_id: str) -> None:
        self.figures_tab.select_figure(figure_id)
        self.tabs.setCurrentWidget(self.figures_tab)

    def _new_figure_from_projects(self) -> None:
        fig = self.figures_tab.new_figure()
        if fig is not None:
            self.projects.set_open_project(self.project)
            self.show_figure(fig.id)

    def add_to_figure(self, image_ids: list[str]) -> list:
        """Library → figure: one panel per image with a copy of its current
        display settings (pending library edits are committed first)."""
        self.flush_pending()
        panels = self.figures_tab.add_images(image_ids)
        if panels:
            self.tabs.setCurrentWidget(self.figures_tab)
        return panels

    def _on_image_defaults_changed(self, image_id: str) -> None:
        """A panel was saved as its image's defaults: refresh the library."""
        ref = self.project.images.get(image_id) if self.project else None
        if ref is None:
            return
        thumb = write_thumbnail(self.ws, self.project, ref)
        if thumb:
            self.library.set_thumbnail(image_id, thumb)
        if self.ref is not None and self.ref.id == image_id:
            self._on_image_selected(image_id)

    def add_selected_to_figure(self) -> None:
        if self.ref is not None:
            self.add_to_figure([self.ref.id])

    # ============================================================ datasets
    def new_dataset(self) -> None:
        if self.project is None:
            return
        name, ok = QInputDialog.getText(self, "New dataset", "Dataset name (e.g. a condition):")
        if not ok or not name.strip():
            return
        ds = create_dataset(self.project, name)
        self.save()
        self.library.refresh()
        self.library.select_dataset(ds.id)

    def _target_dataset(self) -> Optional[str]:
        p = self.project
        ds_id = self.library.selected_dataset_id()
        if ds_id:
            return ds_id
        visible = [d for d in p.datasets if not d.hidden]
        if len(visible) == 1:
            return visible[0].id
        if not visible:
            ds = create_dataset(p, "Unsorted")
            return ds.id
        names = [d.name for d in visible]
        choice, ok = QInputDialog.getItem(self, "Import into", "Dataset:", names, 0, False)
        return visible[names.index(choice)].id if ok else None

    # ============================================================== import
    def import_images(self, dataset_id: Optional[str] = None, paths: Optional[list[str]] = None) -> list[str]:
        """Register files by reference. Returns registered image ids."""
        if self.project is None or self._refuse_if_read_only("import images into it"):
            return []
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(self, "Import images (by reference)", "",
                                                    IMPORT_FILE_FILTER)
            if not paths:
                return []
        dataset_id = dataset_id or self._target_dataset()
        if not dataset_id:
            return []
        ids, errors = [], []
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for path in paths:
                try:
                    ref = register_image(self.project, path, dataset_id)
                except (OSError, UnsupportedImageError, ValueError) as exc:
                    errors.append(f"{Path(path).name}: {exc}")
                    continue
                ids.append(ref.id)
                thumb = write_thumbnail(self.ws, self.project, ref)
                if thumb:
                    self.library.set_thumbnail(ref.id, thumb)
        finally:
            QApplication.restoreOverrideCursor()
        self.save()
        self.library.refresh()
        for iid in ids:
            ref = self.project.images[iid]
            if ref.sha256 is None:
                self._set_status(iid, RefStatus.PENDING_HASH.value)
                self.hashq.submit(iid, self.ws.resolve_image_path(self.project, ref))
        if ids:
            self.library.select_image(ids[-1])
        if errors:
            QMessageBox.warning(self, "Import", "Some files were not imported:\n\n" + "\n".join(errors))
        return ids

    # ============================================================= hashing
    def _set_status(self, image_id: str, status: str) -> None:
        self._status[image_id] = status
        self.library.set_status(image_id, status)

    def check_all_sources(self, quiet: bool = False) -> dict[str, str]:
        """Cheap check of every image; queue background hashes where needed."""
        if self.project is None:
            return {}
        counts: dict[str, int] = {}
        for ref in self.project.images.values():
            st = check_image(self.ws, self.project, ref)
            self._set_status(ref.id, st.value)
            counts[st.value] = counts.get(st.value, 0) + 1
            if st in (RefStatus.PENDING_HASH, RefStatus.CHANGED):
                self.hashq.submit(ref.id, self.ws.resolve_image_path(self.project, ref))
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "no images"
        self.statusBar().showMessage(f"Sources: {summary}")
        if not quiet and counts.get("missing"):
            QMessageBox.warning(self, "Missing files",
                                f"{plural(counts['missing'], 'image file')} not found (drive unplugged or "
                                "renamed?). Right-click an image → Relink….")
        return dict(self._status)

    def _on_hash_progress(self, image_id: str, done, total) -> None:
        ref = self.project.images.get(image_id) if self.project else None
        if ref is not None and total:
            self.statusBar().showMessage(f"Hashing {ref.filename}: {100 * done // total} %")

    def _on_hash_finished(self, image_id: str, path: str, digest: str, size, mtime_ns) -> None:
        p = self.project
        ref = p.images.get(image_id) if p else None
        if ref is None or str(self.ws.resolve_image_path(p, ref)) != path:
            return                                   # project switched or image relinked meanwhile
        if self._is_read_only():                     # shown, never logged or saved
            expected = expected_sha256(ref)
            modified = expected is not None and digest != expected
            self._set_status(image_id, (RefStatus.MODIFIED if modified else RefStatus.OK).value)
            return
        self.flush_pending()
        if ref.sha256 is None:
            set_image_hash(p, image_id, digest, size, mtime_ns)
            status = RefStatus.OK
        elif digest == expected_sha256(ref):           # the original, or a light-archive extract
            old = ref.mtime_ns
            ref.size_bytes, ref.mtime_ns = int(size), int(mtime_ns)
            log_operation(p, "image.verify", target_type="image", target_id=image_id,
                          asset_sha256=digest, field="mtime_ns", old_value=old, new_value=ref.mtime_ns,
                          note="file date changed, content identical (SHA-256 verified)")
            status = RefStatus.OK
        else:
            log_operation(p, "image.verify", target_type="image", target_id=image_id,
                          asset_sha256=ref.sha256, new_value=digest,
                          note="CONTENT DIFFERS from the imported file (SHA-256 mismatch)")
            status = RefStatus.MODIFIED
            self.statusBar().showMessage(f"⚠ {ref.filename} was modified since import")
        self.save()
        self._set_status(image_id, status.value)
        if not self.hashq.pending:
            self.statusBar().showMessage("All hashes up to date", 4000)

    def _on_hash_failed(self, image_id: str, message: str) -> None:
        ref = self.project.images.get(image_id) if self.project else None
        if ref is not None:
            self.statusBar().showMessage(f"Hash failed for {ref.filename}: {message}")

    def _hash_with_progress(self, path: Path, title: str) -> Optional[str]:
        dlg = QProgressDialog(f"Verifying {path.name}…", "Cancel", 0, 100, self)
        dlg.setWindowTitle(title)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(300)

        def progress(done, total):
            dlg.setValue(int(100 * done / total) if total else 100)
            QApplication.processEvents()

        try:
            return sha256_file(path, progress=progress, cancelled=dlg.wasCanceled)
        except HashCancelled:
            return None
        finally:
            dlg.close()

    # ======================================================= context menu
    def _on_context_action(self, action: str, kind: str, ident: str) -> None:
        p = self.project
        if p is None:
            return
        if action == "new_dataset":
            self.new_dataset()
        elif action == "import":
            self.import_images(ident)
        elif action == "rename_dataset":
            ds = p.dataset(ident)
            name, ok = QInputDialog.getText(self, "Rename dataset", "Name:", text=ds.name)
            if ok and name.strip():
                rename_dataset(p, ident, name)
                self.save()
                self.library.refresh()
                self._refit_dataset(ident, "re-fitted: dataset renamed")
        elif action == "hide_dataset":
            set_dataset_hidden(p, ident, True)
            self.save()
            self.library.refresh()
            self._refit_dataset(ident, "re-fitted: dataset hidden")
        elif action == "relink":
            self.relink(ident)
        elif action == "verify":
            ref = p.images[ident]
            if ref.sha256 is None:
                return
            self._set_status(ident, RefStatus.CHANGED.value)
            self.hashq.submit(ident, self.ws.resolve_image_path(p, ref))
        elif action == "copy_into":
            self.copy_into(ident)
        elif action == "add_to_figure":
            self.add_to_figure([ident])
        elif action == "add_to_dataset":
            names = [d.name for d in p.datasets if not d.hidden]
            choice, ok = QInputDialog.getItem(self, "Add to dataset", "Dataset:", names, 0, False)
            if ok:
                ds = next(d for d in p.datasets if d.name == choice and not d.hidden)
                add_image_to_dataset(p, ident, ds.id)
                self.save()
                self.library.refresh()
                self.figures_tab.refit_figures([ident], "re-fitted: image added to a dataset")
        elif action == "remove_from_dataset":
            image_id, ds_id = ident.split("|", 1)
            remove_image_from_dataset(p, image_id, ds_id)
            self.save()
            self.library.refresh()
            self.figures_tab.refit_figures([image_id], "re-fitted: image removed from a dataset")

    def _refit_dataset(self, dataset_id: str, note: str) -> None:
        """[dataset] label tokens name the datasets holding an image."""
        ds = self.project.dataset(dataset_id) if self.project is not None else None
        if ds is not None:
            self.figures_tab.refit_figures(list(ds.image_ids), note)

    def relink(self, image_id: str) -> None:
        if self._refuse_if_read_only("relink its images"):
            return
        p = self.project
        ref = p.images[image_id]
        old_path = ref.path
        start = str(Path(old_path).parent) if Path(old_path).parent.is_dir() else str(Path.home())
        new_path, _ = QFileDialog.getOpenFileName(self, f"Locate {ref.filename}", start, IMPORT_FILE_FILTER)
        if not new_path:
            return
        digest = self._hash_with_progress(Path(new_path), "Relink")
        if digest is None:
            return
        allow_unverified = False
        if ref.sha256 is None:
            if QMessageBox.question(
                    self, "Relink", "This image's hash was never recorded, so the new file cannot "
                    "be verified against the imported one. Relink anyway (recorded as unverified)?"
            ) != QMessageBox.Yes:
                return
            allow_unverified = True
        self.flush_pending()
        try:
            relink_image(p, image_id, new_path, sha256=digest, allow_unverified=allow_unverified)
        except RelinkError as exc:
            QMessageBox.warning(self, "Relink refused", str(exc))
            return
        old_prefix, new_prefix = common_prefix_change(old_path, ref.path)
        others = [r for r in p.images.values() if r.id != image_id and r.path.startswith(old_prefix + "/")
                  and check_image(self.ws, p, r) == RefStatus.MISSING]
        if others and QMessageBox.question(
                self, "Relink others",
                f"{plural(len(others), 'other missing image')} "
                f"{'was' if len(others) == 1 else 'were'} under\n{old_prefix}\n\n"
                f"Try the same change ({new_prefix}) for them? Each file is verified by SHA-256."
        ) == QMessageBox.Yes:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                done = relink_by_prefix(self.ws, p, old_prefix, new_prefix)
            finally:
                QApplication.restoreOverrideCursor()
            self.statusBar().showMessage(f"Relinked {plural(len(done) + 1, 'image')}")
        self.save()
        self.renderer.invalidate()
        if self.live_link is not None:
            self.live_link.invalidate()
        self.figures_tab.refresh()
        self.check_all_sources(quiet=True)
        if self.ref is not None and self.ref.id == image_id:
            self._on_image_selected(image_id)

    def copy_into(self, image_id: str) -> None:
        if self._refuse_if_read_only("copy images into it"):
            return
        self.flush_pending()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            copy_into_project(self.ws, self.project, image_id)
        except (OSError, RelinkError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Copy into project", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.save()
        self._set_status(image_id, check_image(self.ws, self.project, self.project.images[image_id]).value)

    # ======================================================== annotations
    def _on_annotation(self, image_id: str, field: str, value) -> None:
        if self.project is None:
            return
        self.flush_pending()
        set_image_annotation(self.project, image_id, field, value)
        self.save()
        if field in ("tags", "key_values", "channel_stains"):          # label tokens
            self.figures_tab.refit_figures([image_id], f"re-fitted: image {field} changed")

    def _on_stain(self, index: int, text: str) -> None:
        if self.ref is None:
            return
        stains = dict(self.ref.channel_stains)
        if text:
            stains[index] = text
        else:
            stains.pop(index, None)
        self._on_annotation(self.ref.id, "channel_stains", stains)

    # ============================================================== viewer
    def _close_source(self) -> None:
        if self.source is not None:
            self.source.close()
        self.source = None
        self._planes.clear()
        self._saturation.clear()

    def _on_image_selected(self, image_id: str) -> None:
        self.flush_pending()
        self._close_source()
        self.ref = self.project.images.get(image_id) if (self.project and image_id) else None
        self._update_enabled()
        self._rebuild_inspector()
        ref = self.ref
        if ref is None:
            self.t_slider.setEnabled(False)
            self.z_slider.setEnabled(False)
            self.info_label.setText("")
            self._sync_plane_axis_control()
            self._show_placeholder("Select an image." if self.project and self.project.images
                                   else "Import images (Import Images…) into a dataset.")
            return
        s = ref.metadata.shape
        for slider, n, value in ((self.t_slider, s.T, ref.display.t), (self.z_slider, s.Z, ref.display.z)):
            slider.blockSignals(True)
            slider.setMaximum(max(0, n - 1))
            slider.setValue(min(value, n - 1))
            slider.setEnabled(n > 1)
            slider.blockSignals(False)
        self._update_info_label()
        self._sync_plane_axis_control()
        path = self.ws.resolve_image_path(self.project, ref)
        try:
            self.source = open_image_ref(path, ref)
        except FileNotFoundError:
            self._show_placeholder(f"Source file not found:\n{path}\n\nRight-click the image → Relink….")
            return
        except (OSError, UnsupportedImageError, ValueError) as exc:
            self._show_placeholder(f"Cannot read source:\n{exc}")
            return
        self._load_planes()
        self._render(fit=True)

    def _channel_settings(self, index: int) -> ChannelSettings:
        d = self.ref.display
        cs = next((c for c in d.channels if c.index == index), None)
        if cs is None:
            cs = ChannelSettings(index=index, white=self.ref.metadata.full_scale)
            d.channels.append(cs)
            d.channels.sort(key=lambda c: c.index)
        return cs

    def _load_planes(self) -> None:
        self._planes.clear()
        self._saturation.clear()
        if self.source is None or self.ref is None:
            return
        d = self.ref.display
        fs = self.ref.metadata.full_scale
        for info in self.ref.metadata.channels:
            plane = self.source.get_plane(d.t, d.z, info.index)
            self._planes[info.index] = plane
            sat = compute_saturation_stats(plane, fs)
            self._saturation[info.index] = sat
            ctrl = self._controls.get(info.index)
            if ctrl is not None:
                ctrl.set_plane(plane, sat)

    def _render(self, fit: bool = False) -> None:
        if self.ref is None or not self._planes:
            return
        d = self.ref.display
        settings = [self._channel_settings(i) for i in sorted(self._planes)]
        planes = [self._planes[i] for i in sorted(self._planes)]
        rgb = render_composite(planes, settings)
        rgb = apply_orientation(rgb, d.rotation_deg, d.flip_horizontal, d.flip_vertical)
        self._last_rgb = rgb                       # keep the buffer alive for QImage
        h, w = rgb.shape[:2]
        qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
        self.pixmap_item.setPixmap(QPixmap.fromImage(qimg))
        self.placeholder.setVisible(False)
        self.scene.setSceneRect(0, 0, w, h)
        if fit or self.view.in_fit_mode:
            self.view.fit_scene()

    def _sync_plane_axis_control(self) -> None:
        """Show "Planes are: Time / Z" for an image with a generic plane
        axis (several planes, not a light-archive extract)."""
        ref = self.ref
        rec = plane_axis_record(ref) if ref is not None and ref.extract is None else None
        if rec is not None and ref.metadata.shape.T * ref.metadata.shape.Z <= 1:
            rec = None
        for w in (self.plane_axis_label, self.plane_axis_combo):
            w.setVisible(rec is not None)
        if rec is None:
            return
        self.plane_axis_combo.blockSignals(True)
        self.plane_axis_combo.setCurrentIndex(self.plane_axis_combo.findData(rec["axis"]))
        self.plane_axis_combo.blockSignals(False)
        tip = (f"How this file's planes are read: {rec['inference']}.\n"
               "Changing it is logged; refused while the image is used in a figure.")
        for w in (self.plane_axis_label, self.plane_axis_combo):
            w.setToolTip(tip)

    def _on_plane_axis_chosen(self, index: int) -> None:
        ref = self.ref
        if self.project is None or ref is None:
            return
        axis = self.plane_axis_combo.itemData(index)
        if self._refuse_if_read_only("change how its planes are read"):
            self._sync_plane_axis_control()
            return
        self.flush_pending()
        try:
            changed = set_plane_axis(self.ws, self.project, ref, axis)
        except (PlaneAxisError, OSError, UnsupportedImageError) as exc:
            QMessageBox.warning(self, "Planes are", str(exc))
            self._sync_plane_axis_control()
            return
        if not changed:
            return
        self.save()
        self.renderer.invalidate(ref.id)
        if self.live_link is not None:
            self.live_link.invalidate(ref.id)
        self.figures_tab.refit_figures([ref.id], "re-fitted: plane axis changed")
        self.library.refresh_metadata()
        s = ref.metadata.shape
        self.statusBar().showMessage(
            f"{ref.filename}: planes read as {'Z' if axis == 'Z' else 'time'} "
            f"(T {s.T} · Z {s.Z})", 6000)
        self._on_image_selected(ref.id)              # reopen with the new mapping

    def _update_info_label(self) -> None:
        ref = self.ref
        m = ref.metadata
        cal = m.calibration
        parts = [f"{m.shape.X} × {m.shape.Y} px", f"{m.dtype} ({m.bit_depth}-bit)"]
        if cal.is_calibrated:
            parts.append(f"{cal.pixel_size_x:g} {cal.unit}/px  →  "
                         f"{m.shape.X * cal.pixel_size_x:.1f} × {m.shape.Y * cal.pixel_size_y:.1f} {cal.unit}")
        else:
            parts.append("not calibrated")
        if m.objective:
            parts.append(m.objective)
        parts.append(ref.reader)
        self.info_label.setText("  ·  ".join(parts))
        t, z = ref.display.t, ref.display.z
        t_txt = f"T {t + 1}/{m.shape.T}"
        if m.time_offsets_s and t < len(m.time_offsets_s):
            t_txt += f"  (t = {_format_time(m.time_offsets_s[t])})"
        self.t_label.setText(t_txt)
        z_txt = f"Z {z + 1}/{m.shape.Z}"
        if cal.z_step and m.shape.Z > 1:
            z_txt += f"  ({z * cal.z_step:.2f} {cal.unit})"
        self.z_label.setText(z_txt)

    # ================================================= changes + gestures
    def _record(self, field_path: str, old: Any, new: Any) -> None:
        if field_path in self._pending:
            iid, first_old, _ = self._pending[field_path]
            self._pending[field_path] = (iid, first_old, new)
        else:
            self._pending[field_path] = (self.ref.id, old, new)

    def flush_pending(self) -> None:
        """Commit every pending gesture: one log entry each, then one save."""
        self._idle_timer.stop()
        if not self._pending or self.project is None:
            self._pending.clear()
            return
        pending, self._pending = self._pending, {}
        touched: dict[str, ImageRef] = {}
        for field_path, (iid, old, new) in pending.items():
            if old == new or iid not in self.project.images:
                continue
            ref = self.project.images[iid]
            log_operation(self.project, "display.set", target_type="image", target_id=iid,
                          asset_sha256=ref.sha256, field=field_path, old_value=old, new_value=new)
            touched[iid] = ref
        if touched:
            self.save()
            # Thumbnails follow the display settings (cheap: one plane per channel).
            for ref in touched.values():
                thumb = write_thumbnail(self.ws, self.project, ref)
                if thumb:
                    self.library.set_thumbnail(ref.id, thumb)

    def _on_channel_changed(self, index: int, field: str, value, final: bool) -> None:
        if self.ref is None:
            return
        cs = self._channel_settings(index)
        old = getattr(cs, field)
        if field == "black":
            value = max(0, min(int(value), cs.white - 1))
        elif field == "white":
            value = min(self.ref.metadata.full_scale, max(int(value), cs.black + 1))
        setattr(cs, field, value)
        self._record(f"display.channels[{index}].{field}", old, value)
        if field == "lut":
            ctrl = self._controls.get(index)
            if ctrl is not None:
                ctrl.set_lut_text(value)
        self._render_timer.start()
        if final:
            self.flush_pending()
        else:
            self._idle_timer.start()

    def _on_auto(self, index: int) -> None:
        plane = self._planes.get(index)
        if plane is None or self.ref is None:
            return
        lo, hi = auto_window(plane)
        fs = self.ref.metadata.full_scale
        hi = min(hi, fs)
        lo = min(lo, hi - 1)
        cs = self._channel_settings(index)
        self._record(f"display.channels[{index}].black", cs.black, lo)
        self._record(f"display.channels[{index}].white", cs.white, hi)
        cs.black, cs.white = lo, hi
        self._controls[index].set_settings(cs)
        self._render()
        self.flush_pending()

    def _on_tz_moved(self, _value: int) -> None:
        if self.ref is None:
            return
        d = self.ref.display
        for axis, slider in (("t", self.t_slider), ("z", self.z_slider)):
            new = slider.value()
            old = getattr(d, axis)
            if new != old:
                setattr(d, axis, new)
                self._record(f"display.{axis}", old, new)
        self._update_info_label()
        self._load_planes()
        self._render_timer.start()
        if not (self.t_slider.isSliderDown() or self.z_slider.isSliderDown()):
            self._idle_timer.start()

    def _rotate(self, delta: int) -> None:
        if self.ref is None:
            return
        d = self.ref.display
        old = d.rotation_deg
        d.rotation_deg = (old + delta) % 360
        self._record("display.rotation_deg", old, d.rotation_deg)
        self._update_orient_label()
        self._render(fit=True)
        self.flush_pending()

    def _flip(self, attr: str) -> None:
        if self.ref is None:
            return
        d = self.ref.display
        old = getattr(d, attr)
        setattr(d, attr, not old)
        self._record(f"display.{attr}", old, not old)
        self._update_orient_label()
        self._render()
        self.flush_pending()

    def _update_orient_label(self) -> None:
        if self.ref is None:
            return
        d = self.ref.display
        flips = [n for n, on in (("H", d.flip_horizontal), ("V", d.flip_vertical)) if on]
        self.orient_label.setText(f"Rotation {d.rotation_deg}°" + (f" · flip {'+'.join(flips)}" if flips else ""))

    # =========================================================== exports
    def export_integrity(self) -> None:
        if self.project is None or self._refuse_if_read_only("export an integrity report"):
            return
        self.flush_pending()
        default = str(Path.home() / f"{self.project.project.name}_integrity.json")
        path, _ = QFileDialog.getSaveFileName(self, "Integrity report", default, "JSON (*.json)")
        if not path:
            return
        verify = QMessageBox.question(
            self, "Integrity report", "Re-hash every source file now? (slow for large files; "
            "otherwise the size/date check is used)") == QMessageBox.Yes
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            report = build_integrity_report(self.ws, self.project, verify_hashes=verify)
            write_integrity_json(report, path)
            html_path = write_integrity_html(report, Path(path).with_suffix(".html"))
            log_operation(self.project, "export.integrity_report", target_type="export",
                          target_id=self.project.project.id,
                          new_value={"json": path, "html": str(html_path)},
                          note=f"log chain: {report['log_chain']['status']}; hashes re-verified: {verify}")
            self.save()
        finally:
            QApplication.restoreOverrideCursor()
        self.statusBar().showMessage(f"Integrity report written: {path} (+ .html)", 6000)

    def show_about(self) -> None:
        self.tabs.setCurrentWidget(self.about_tab)

    # ============================================================ update check
    # macOS ignores a message box's window title: the question is its text.
    UPDATE_QUESTION_TITLE = "Check for updates?"
    UPDATE_QUESTION = "Check GitHub for a new version of Pycrograph when it starts?"
    UPDATE_QUESTION_INFO = ("This is Pycrograph's only network access: one request to GitHub "
                            "at startup. Nothing about you or your images is sent. You can "
                            "change this later in Preferences.")

    def maybe_prompt_and_check_updates(self) -> None:
        """At startup (app.run): ask once, default No (closing the box or
        Esc is No, and counts as answered); then check if enabled."""
        if not update_prefs.has_been_prompted():
            update_prefs.set_update_check_enabled(self._ask_update_check())
            update_prefs.set_prompted(True)
        enabled = update_prefs.update_check_enabled()
        self.preferences_tab.set_update_check(enabled)
        if enabled:
            self.start_update_check(manual=False)

    def _ask_update_check(self) -> bool:
        box = QMessageBox(QMessageBox.Question, self.UPDATE_QUESTION_TITLE, self.UPDATE_QUESTION,
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setInformativeText(self.UPDATE_QUESTION_INFO)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def _on_update_check_toggled(self, enabled: bool) -> None:
        update_prefs.set_update_check_enabled(enabled)
        update_prefs.set_prompted(True)

    def update_check_running(self) -> bool:
        return bool(self._update_workers)

    def start_update_check(self, manual: bool) -> bool:
        """Start a check in the background (False, ignored, if one is
        already running). "Check now" runs even with the startup check off."""
        if self._update_workers or self._closed:
            return False
        worker = UpdateCheckWorker(enabled=True)
        worker.signals.finished.connect(self._on_update_result)
        self._update_workers.add(worker)
        self._update_manual = manual
        self.preferences_tab.set_update_checking(True)
        self._update_pool.start(worker)
        return True

    def _on_update_result(self, result) -> None:
        # Startup check: silent when up to date, offline or rate-limited;
        # other failures get a small banner. Check now: a dialog, or the
        # update banner on Home.
        self._update_workers.clear()                  # one check at a time
        self.preferences_tab.set_update_checking(False)
        if self._closed or result is None:
            return
        manual = self._update_manual
        if result.outcome == OUTCOME_UPDATE_AVAILABLE:
            self.home.set_banner(update_banner.update_banner(result, self.dismiss_update_banner))
            if manual:
                self.tabs.setCurrentWidget(self.home)
        elif manual and result.outcome == OUTCOME_UP_TO_DATE:
            QMessageBox.information(self, "Up to date",
                                    f"Pycrograph {result.current} is the newest version.")
        elif manual:
            update_banner.show_failure_dialog(self, result)
        elif should_show_auto_failure(result):
            self.home.set_banner(update_banner.failure_banner(result, self.dismiss_update_banner))

    def dismiss_update_banner(self) -> None:
        self.home.set_banner(None)

    # ============================================================ closing
    def closeEvent(self, event) -> None:
        self._closed = True                 # a late update-check result is ignored
        self.flush_pending()
        self.figures_tab.flush()
        if self.live_link is not None:
            self.live_link.close()          # the closing event, then the server stops
            self.live_link = None
        self.hashq.cancel_all()
        self._close_source()
        self.renderer.close()
        self.ws.release_all_locks()
        super().closeEvent(event)
