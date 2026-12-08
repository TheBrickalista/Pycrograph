# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

"""Page setup dialog, in two parts (docs/guide/page-setup.md):

- **Page** (a reference, never exported): the journal preset (Publisher ▾
  then Size ▾, from the catalog and the user's presets, or Custom), what
  that preset says (sizes, dpi, font, line, journals, source, status), and
  the page size: the preset's width × maximum height, or typed for Custom.
- **Panel** (what is exported): its width (the full page width, one of the
  publisher's widths, or typed) and its height (fit to the content, or a
  fixed height); then orientation, number of pages, background, grid and
  snap.

Returns a new PageSetup; the Figures tab applies it as one logged gesture
(and offers to scale the content when the new size would cut it).

The figure keeps its preset snapshot until a size is picked: opening and
accepting the dialog never replaces it with the catalog's values.
*Custom page (free size)* stores a preset named "Custom" whose width and
maximum height are the page size typed here. The page no longer sets the
panel: a Custom figure made before keeps both equal, as stored.

Picking a size sets the page and the panel to it, orientation included: a
preset wider than tall (a slide) opens in landscape
(models.PageSetup.preset_layout), and the orientation toggle then turns
the panel (the same paper). A fit height needs one portrait page."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QRadioButton, QSpinBox, QVBoxLayout,
    QWidget,
)

from ..canvas import publisher_of, publisher_widths
from ..journal_presets import journal_info
from ..models import PageSetup
from ..preferences import Preferences
from .preset_picker import PresetPicker, preset_info_html

CUSTOM_KEY = "__custom__"            # "Custom page (free size)"
FIGURE_KEY = "__figure__"            # the figure's own preset when it is in no list
CUSTOM_NAME = "Custom"
FULL_WIDTH = "__full__"              # panel width = the page width
TYPED_WIDTH = "__typed__"            # panel width typed


def _mm_spin(v: float) -> QDoubleSpinBox:
    sp = QDoubleSpinBox()
    sp.setRange(10.0, 2000.0)
    sp.setDecimals(2)
    sp.setSingleStep(0.5)
    sp.setSuffix(" mm")
    sp.setValue(v)
    return sp


class PageSetupDialog(QDialog):
    def __init__(self, page: PageSetup, prefs: Preferences, min_pages: int = 1, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Page setup")
        self._prefs = prefs
        self._figure_page = page.model_copy(deep=True)
        self._figure_preset = page.preset.model_copy(deep=True)
        self._preset = page.preset.model_copy(deep=True)
        self._key = page.preset.name
        self._background = page.background
        # spin -> (exact size, the value the spin showed for it)
        self._exact: dict[QDoubleSpinBox, tuple[float, float]] = {}
        self._syncing = False
        lay = QVBoxLayout(self)

        # ---- Page (reference)
        page_box = QGroupBox("Page (reference, never exported)")
        form = QFormLayout(page_box)
        extra = [("Custom page (free size)", CUSTOM_KEY)]
        own = page.preset.name
        if own != CUSTOM_NAME and prefs.preset(own) is None:
            extra.insert(0, (f"{own} (this figure)", FIGURE_KEY))    # e.g. a deleted user preset
        self.picker = PresetPicker(prefs, extra)
        if own == CUSTOM_NAME:
            self._key = CUSTOM_KEY
        elif prefs.preset(own) is None:
            self._key = FIGURE_KEY
        self.picker.set_current(self._key)
        self.picker.chosen.connect(self._on_preset)
        form.addRow("Journal preset", self.picker)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        self.info.setOpenExternalLinks(True)            # the source page, in the user's browser
        self.info.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.info.setMinimumWidth(420)
        form.addRow("", self.info)
        pw, ph = page.page_mm
        self.page_width_spin = _mm_spin(pw)
        self.page_height_spin = _mm_spin(ph)
        self._set_exact(self.page_width_spin, pw)
        self._set_exact(self.page_height_spin, ph)
        size = QWidget()
        row = QHBoxLayout(size)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.page_width_spin)
        row.addWidget(QLabel("×"))
        row.addWidget(self.page_height_spin)
        row.addStretch(1)
        form.addRow("Page size", size)
        for sp in (self.page_width_spin, self.page_height_spin):
            sp.valueChanged.connect(self._on_page_size)
        lay.addWidget(page_box)

        # ---- Panel (exported)
        panel_box = QGroupBox("Panel (exported)")
        pform = QFormLayout(panel_box)
        w, h = page.size_mm
        self.width_combo = QComboBox()
        self.width_spin = _mm_spin(w)
        self._set_exact(self.width_spin, w)
        wrow = QWidget()
        wl = QHBoxLayout(wrow)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.width_combo, 1)
        wl.addWidget(self.width_spin)
        pform.addRow("Width", wrow)
        self.fit_radio = QRadioButton("Fit to the content")
        self.fixed_radio = QRadioButton("Fixed")
        group = QButtonGroup(self)
        group.addButton(self.fit_radio)
        group.addButton(self.fixed_radio)
        self.height_spin = _mm_spin(h)
        self._set_exact(self.height_spin, h)
        hrow = QWidget()
        hl = QHBoxLayout(hrow)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(self.fit_radio)
        hl.addWidget(self.fixed_radio)
        hl.addWidget(self.height_spin)
        hl.addStretch(1)
        pform.addRow("Height", hrow)
        self.orientation = QComboBox()
        self.orientation.addItems(["portrait", "landscape"])
        self.orientation.setCurrentText(page.orientation)
        pform.addRow("Orientation", self.orientation)
        self.pages_spin = QSpinBox()
        self.pages_spin.setRange(max(1, min_pages), 50)
        self.pages_spin.setValue(max(page.n_pages, min_pages))
        if min_pages > 1:
            self.pages_spin.setToolTip(f"Page {min_pages} holds panels")
        pform.addRow("Pages", self.pages_spin)
        self.bg_button = QPushButton()
        self.bg_button.clicked.connect(self._pick_background)
        self._show_background()
        pform.addRow("Background", self.bg_button)
        self.grid_spin = QDoubleSpinBox()
        self.grid_spin.setRange(0.1, 50.0)
        self.grid_spin.setDecimals(1)
        self.grid_spin.setSuffix(" mm")
        self.grid_spin.setValue(page.grid_mm)
        pform.addRow("Grid", self.grid_spin)
        self.snap_cb = QCheckBox("Snap to grid while dragging")
        self.snap_cb.setChecked(page.snap)
        pform.addRow("", self.snap_cb)
        lay.addWidget(panel_box)

        (self.fit_radio if page.height_mode == "fit" else self.fixed_radio).setChecked(True)
        self.width_combo.activated.connect(self._on_width_choice)
        self.width_spin.valueChanged.connect(lambda _v: self._sync_width_choice())
        self.fit_radio.toggled.connect(lambda _on: self._update_height())
        self.orientation.currentTextChanged.connect(self._on_orientation)
        self.pages_spin.valueChanged.connect(lambda _v: self._update_height())
        self._fill_widths()
        self._update_page_spins()
        self._update_height()
        self._show_info()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    # ---- exact values ----------------------------------------------------
    def _set_exact(self, spin: QDoubleSpinBox, v: float) -> None:
        self._syncing = True
        spin.setValue(v)
        self._syncing = False
        self._exact[spin] = (float(v), spin.value())

    def _mm(self, spin: QDoubleSpinBox) -> float:
        """The spin's value, or the exact size it was set to (142.875 mm
        shows as 142.88) while the user has not changed it. Compared with
        what the spin itself stored: Qt and Python round halves differently
        (Python's round(120.125, 2) is 120.12, the spin shows 120.13)."""
        exact = self._exact.get(spin)
        if exact is not None and spin.value() == exact[1]:
            return exact[0]
        return spin.value()

    # ---- page --------------------------------------------------------------
    def _on_preset(self, key: str) -> None:
        self._key = key
        if key == CUSTOM_KEY:
            self._preset = self._preset.model_copy(update={"name": CUSTOM_NAME})
        elif key == FIGURE_KEY:
            self._preset = self._figure_preset.model_copy(deep=True)
            page = self._figure_page
            self._set_page_size(*page.page_mm)
            self._set_panel(*page.size_mm, page.orientation)
        else:
            preset = self._prefs.preset(key)
            if preset is None:
                return
            self._preset = preset.model_copy(deep=True)
            self._set_page_size(preset.width_mm, preset.max_height_mm)
            w, h, orientation = PageSetup.preset_layout(preset)
            laid = (h, w) if orientation == "landscape" else (w, h)
            self._set_panel(*laid, orientation)
        self._update_page_spins()
        self._fill_widths()
        self._update_height()
        self._show_info()

    def _set_page_size(self, w: float, h: float) -> None:
        self._set_exact(self.page_width_spin, w)
        self._set_exact(self.page_height_spin, h)

    def _set_panel(self, w: float, h: float, orientation: str) -> None:
        """Laid-out panel size and orientation."""
        self._syncing = True
        self.orientation.setCurrentText(orientation)
        self._syncing = False
        self._set_exact(self.width_spin, w)
        self._set_exact(self.height_spin, h)

    def _update_page_spins(self) -> None:
        custom = self._key == CUSTOM_KEY
        for sp in (self.page_width_spin, self.page_height_spin):
            sp.setReadOnly(not custom)
            sp.setButtonSymbols(QDoubleSpinBox.UpDownArrows if custom else QDoubleSpinBox.NoButtons)

    def _on_page_size(self, _v: float) -> None:
        if self._syncing or self._key != CUSTOM_KEY:
            return
        if self.width_combo.currentData() == FULL_WIDTH:     # the panel follows the page
            self._set_exact(self.width_spin, self._mm(self.page_width_spin))
        self._fill_widths()
        self._show_info()

    def page_mm(self) -> tuple[float, float]:
        return self._mm(self.page_width_spin), self._mm(self.page_height_spin)

    # ---- panel ---------------------------------------------------------------
    def _fill_widths(self) -> None:
        """Full page width, the publisher's narrower widths, Typed."""
        pw = self.page_mm()[0]
        self.width_combo.blockSignals(True)
        self.width_combo.clear()
        self.width_combo.addItem(f"Full page width — {pw:g} mm", FULL_WIDTH)
        publisher = publisher_of(self.current_preset())
        for w, names in publisher_widths(publisher):
            if w < pw - 1e-6:
                short = " / ".join(names) if len(names) < 3 else f"{names[0]} (+{len(names) - 1})"
                self.width_combo.addItem(f"{short} — {w:g} mm", w)
                self.width_combo.setItemData(self.width_combo.count() - 1, "\n".join(names),
                                             Qt.ToolTipRole)
        self.width_combo.addItem("Typed", TYPED_WIDTH)
        self.width_combo.blockSignals(False)
        self._sync_width_choice()

    def _sync_width_choice(self) -> None:
        if self._syncing:
            return
        w = self._mm(self.width_spin)
        pw = self.page_mm()[0]
        key = FULL_WIDTH if abs(w - pw) < 1e-6 else next(
            (self.width_combo.itemData(i) for i in range(self.width_combo.count())
             if isinstance(self.width_combo.itemData(i), float)
             and abs(self.width_combo.itemData(i) - w) < 1e-6), TYPED_WIDTH)
        self.width_combo.blockSignals(True)
        self.width_combo.setCurrentIndex(self.width_combo.findData(key))
        self.width_combo.blockSignals(False)

    def _on_width_choice(self, _i: int) -> None:
        key = self.width_combo.currentData()
        if key == FULL_WIDTH:
            self._set_exact(self.width_spin, self.page_mm()[0])
        elif isinstance(key, float):
            self._set_exact(self.width_spin, key)
        self._sync_width_choice()

    def fit_possible(self) -> bool:
        return self.orientation.currentText() == "portrait" and self.pages_spin.value() == 1

    def _update_height(self) -> None:
        ok = self.fit_possible()
        self.fit_radio.setEnabled(ok)
        why = "" if ok else "Fit needs one portrait page"
        self.fit_radio.setToolTip(why)
        fit = ok and self.fit_radio.isChecked()
        self.height_spin.setEnabled(not fit)

    def _on_orientation(self, _text: str) -> None:
        if self._syncing:
            return
        w, h = self._mm(self.width_spin), self._mm(self.height_spin)     # same paper, turned
        self._set_exact(self.width_spin, h)
        self._set_exact(self.height_spin, w)
        self._sync_width_choice()
        self._update_height()

    def height_mode(self) -> str:
        return "fit" if self.fit_radio.isChecked() and self.fit_possible() else "fixed"

    def panel_mm(self) -> tuple[float, float]:
        """Laid-out panel size (a fit height: as stored, re-fitted on apply)."""
        return self._mm(self.width_spin), self._mm(self.height_spin)

    # ---- preset --------------------------------------------------------------
    def _show_info(self) -> None:
        self.info.setText(preset_info_html(self.current_preset(), journal_info(self._preset.name)))

    def current_preset(self):
        """The preset the figure will store (Custom: sized from the page)."""
        if self._key == CUSTOM_KEY:
            w, h = self.page_mm()
            return self._preset.model_copy(update={"name": CUSTOM_NAME,
                                                   "width_mm": w, "max_height_mm": h})
        return self._preset

    def _pick_background(self) -> None:
        c = QColorDialog.getColor(QColor(self._background), self, "Page background")
        if c.isValid():
            self._background = c.name().upper()
            self._show_background()

    def _show_background(self) -> None:
        self.bg_button.setText(self._background)
        self.bg_button.setStyleSheet(f"background: {self._background};")

    def result_page(self) -> PageSetup:
        w, h = self.panel_mm()
        orientation = self.orientation.currentText()
        if orientation == "landscape":
            w, h = h, w                                   # PageSetup stores the portrait size
        return PageSetup(preset=self.current_preset(), width_mm=w, height_mm=h,
                         orientation=orientation, n_pages=self.pages_spin.value(),
                         background=self._background, grid_mm=self.grid_spin.value(),
                         snap=self.snap_cb.isChecked(), height_mode=self.height_mode())
