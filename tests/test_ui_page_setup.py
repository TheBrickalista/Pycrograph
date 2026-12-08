# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
"""Page setup and Preferences: the two-level journal preset choice
(Publisher ▾ then Size ▾, plus Custom) and the preset description (offscreen)."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urlparse

import pytest

pytest.importorskip("PySide6.QtWidgets")

from pycrograph.journal_presets import load_catalog  # noqa: E402
from pycrograph.models import PagePreset, PageSetup  # noqa: E402
from pycrograph.preferences import Preferences  # noqa: E402
from pycrograph.ui.info_tabs import PreferencesTab  # noqa: E402
from pycrograph.ui.page_setup import CUSTOM_KEY, FIGURE_KEY, PageSetupDialog  # noqa: E402
from pycrograph.ui.preset_picker import CUSTOM  # noqa: E402

CELL = "Cell Press 2-column journals: 1 column (85 mm)"


def link_hrefs(html_text: str) -> list[str]:
    """The href of every <a> in a rich-text string (html.parser)."""
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.hrefs: list[str] = []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.hrefs += [v for k, v in attrs if k == "href" and v]
    parser = Links()
    parser.feed(html_text)
    return parser.hrefs


def items(combo):
    return [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]


@pytest.fixture
def dialog(qtbot):
    def make(page: PageSetup, prefs: Preferences | None = None) -> PageSetupDialog:
        dlg = PageSetupDialog(page, prefs or Preferences())
        qtbot.addWidget(dlg)
        return dlg
    return make


def test_two_level_choice(dialog):
    prefs = Preferences()
    dlg = dialog(prefs.new_page(), prefs)
    pk = dlg.picker
    pubs = [d for _t, d in items(pk.publisher_combo)]
    assert pubs == load_catalog().publishers() + [CUSTOM]
    assert pk.publisher() == "Nature Portfolio" and pk.current_key() == "Nature double column"
    assert ("single column — 89 mm", "Nature single column") in items(pk.size_combo)
    assert "Official" in dlg.info.text()
    [source] = link_hrefs(dlg.info.text())                    # the preset's source link
    parsed = urlparse(source)
    assert parsed.scheme == "https" and parsed.hostname == "research-figure-guide.nature.com"
    assert "Nature Communications" in pk.publisher_combo.itemData(0, 3)   # tooltip: journals

    pk.choose("Cell Press")                                   # publisher: its first size
    assert pk.current_key() == CELL and dlg.width_spin.value() == 85.0
    text = dlg.info.text()
    assert "Secondary — verify" in text
    assert "225 mm max height (default, not stated by the journal)" in text
    assert "85 mm wide (default" not in text                  # stated by the journal
    pk.choose("PNAS", "PNAS: 2 columns (178 mm)")
    out = dlg.result_page()
    assert (out.preset.name, out.width_mm, out.height_mm) == ("PNAS: 2 columns (178 mm)", 178.0, 225.0)
    assert "journal range 6–12 pt" in dlg.info.text()
    assert "PNAS Digital Art Guidelines" in dlg.info.text()   # not a URL: plain text
    assert link_hrefs(dlg.info.text()) == []                  # ... and not made a link


def test_custom_page(dialog):
    dlg = dialog(Preferences().new_page())
    dlg.picker.choose(CUSTOM, CUSTOM_KEY)
    dlg.page_width_spin.setValue(150.0)
    dlg.page_height_spin.setValue(120.0)
    out = dlg.result_page()
    assert (out.preset.name, out.preset.width_mm, out.preset.max_height_mm) == ("Custom", 150.0, 120.0)
    assert out.size_mm[0] == 150.0                            # "Full page width" follows the page
    assert out.preset.font_size_pt == 7.0                     # kept from the previous preset
    assert "User preset" in dlg.info.text() and "150 mm wide" in dlg.info.text()
    again = dialog(out)                                       # reopened: Custom selected
    assert again.picker.current_key() == CUSTOM_KEY and again.result_page().preset == out.preset


def test_existing_snapshot_kept_until_a_size_is_picked(dialog):
    old = PagePreset(name="Nature double column", font_size_pt=8.0, min_line_pt=0.5)
    dlg = dialog(PageSetup.from_preset(old))
    assert dlg.picker.current_key() == "Nature double column"
    assert "keeps its own copy" in dlg.info.text()
    assert dlg.result_page().preset == old                    # accepted unchanged
    dlg.picker.choose("Nature Portfolio", "Nature double column")
    assert dlg.result_page().preset.font_size_pt == 7.0       # now the catalog's


def test_figure_preset_in_no_list(dialog):
    gone = PagePreset(name="Deleted lab preset", width_mm=120, max_height_mm=100)
    dlg = dialog(PageSetup.from_preset(gone))
    pk = dlg.picker
    assert pk.publisher() == CUSTOM and pk.current_key() == FIGURE_KEY
    pk.choose("PLOS", "PLOS: full page (190.5 mm)")
    pk.choose(CUSTOM, FIGURE_KEY)                             # back to the figure's own
    assert dlg.result_page().preset == gone and dlg.width_spin.value() == 120.0


def test_preferences_default_uses_the_same_choice(qtbot):
    prefs = Preferences()
    saved = []
    tab = PreferencesTab(prefs, save=lambda: saved.append(prefs.default_preset))
    qtbot.addWidget(tab)
    pk = tab.default_picker
    assert pk.current_key() == "Nature double column"
    assert CUSTOM not in [d for _t, d in items(pk.publisher_combo)]       # no user preset yet
    pk.choose("PLOS", "PLOS: full page (190.5 mm)")
    assert prefs.default_preset == "PLOS: full page (190.5 mm)" and saved[-1] == prefs.default_preset
    assert prefs.new_page().width_mm == 190.5
    # Built-in rows are read-only; a duplicate is the user's and appears under Custom.
    row = [p.name for p in prefs.presets].index("Nature single column")
    tab.table.item(row, 1).setText("95")
    assert prefs.preset("Nature single column").width_mm == 89.0
    tab.table.selectRow(row)
    tab.delete_preset()
    assert "cannot be deleted" in tab.message.text() and prefs.preset("Nature single column")
    tab.duplicate_preset()
    assert [p.name for p in prefs.user_presets()] == ["Nature single column (2)"]
    pk.choose(CUSTOM, "Nature single column (2)")
    assert prefs.default_preset == "Nature single column (2)"
    status = tab.table.item(row, tab.table.columnCount() - 1).text()
    assert status == "Official"


def test_slide_preset_opens_wide_and_orientation_turns_it(dialog):
    slide = "Google Slides 16:9 (10 x 5.625 in)"
    dlg = dialog(Preferences().new_page())
    assert dlg.orientation.currentText() == "portrait"
    dlg.picker.choose("Presentation slides", slide)
    assert dlg.orientation.currentText() == "landscape"
    out = dlg.result_page()
    assert out.size_mm == (254.0, 142.875)                    # exact, not the spin's 142.9
    assert (out.width_mm, out.height_mm) == (142.875, 254.0)
    assert "dpi minimum (default, not stated by the journal)" in dlg.info.text()
    dlg.orientation.setCurrentText("portrait")
    assert dlg.result_page().size_mm == (142.875, 254.0)      # same paper, turned
    dlg.picker.choose("Nature Portfolio", "Nature single column")
    assert dlg.orientation.currentText() == "portrait"        # a journal preset: portrait again
    assert dlg.result_page().size_mm == (89.0, 170.0)
    reopened = dialog(out)                                     # a slide figure reopens wide
    assert reopened.orientation.currentText() == "landscape"
    assert reopened.result_page() == out


def test_custom_page_no_longer_ties_the_panel(dialog):
    dlg = dialog(Preferences().new_page())
    dlg.picker.choose(CUSTOM, CUSTOM_KEY)
    dlg.page_width_spin.setValue(250.0)
    dlg.page_height_spin.setValue(100.0)
    dlg.width_combo.setCurrentIndex(dlg.width_combo.findData("__typed__"))
    dlg.width_spin.setValue(120.0)
    dlg.fixed_radio.setChecked(True)
    dlg.height_spin.setValue(80.0)
    out = dlg.result_page()
    assert (out.preset.width_mm, out.preset.max_height_mm) == (250.0, 100.0)    # the page
    assert out.size_mm == (120.0, 80.0) and out.height_mode == "fixed"          # the panel
    assert "250 mm wide" in dlg.info.text()
    dlg.orientation.setCurrentText("landscape")               # turns the panel only
    out = dlg.result_page()
    assert out.size_mm == (80.0, 120.0) and out.page_mm == (250.0, 100.0)


# ------------------------------------------------------------------ unchanged round trips
def _custom(w, h, **kw) -> PageSetup:
    """A Custom page as a project stores it (fonts from the previous preset)."""
    preset = PagePreset(name="Custom", width_mm=w, max_height_mm=h, font_size_pt=7.0,
                        min_line_pt=0.25)
    return PageSetup(preset=preset, **kw)


@pytest.mark.parametrize("page", [
    # migrated from format 5: page = panel, fixed (values that a 1-decimal
    # spin box would round)
    _custom(152.425, 101.6, width_mm=152.425, height_mm=101.6, height_mode="fixed"),
    # a Custom page with a different, fixed panel
    _custom(250.0, 100.0, width_mm=120.125, height_mm=80.375, height_mode="fixed"),
    # ... a fit panel narrower than the page (its stored height is the fit)
    _custom(250.0, 100.0, width_mm=133.333, height_mm=47.219, height_mode="fit"),
    # ... the panel turned
    _custom(250.0, 100.0, width_mm=120.0, height_mm=80.0, height_mode="fixed",
            orientation="landscape"),
    # a non-Custom figure migrated with a typed panel width
    PageSetup(width_mm=101.27, height_mm=88.888, height_mode="fixed"),
], ids=["migrated-custom", "custom-fixed-panel", "custom-fit-panel", "custom-turned",
        "nature-typed-width"])
def test_reopened_and_accepted_unchanged_is_the_same_page(dialog, page):
    dlg = dialog(page)
    out = dlg.result_page()
    assert out == page
    assert dialog(out).result_page() == page                  # and again


def test_custom_page_with_a_different_panel_shows_both(dialog):
    page = _custom(250.0, 100.0, width_mm=120.125, height_mm=80.375, height_mode="fixed")
    dlg = dialog(page)
    assert dlg.picker.current_key() == CUSTOM_KEY
    assert (dlg.page_width_spin.value(), dlg.page_height_spin.value()) == (250.0, 100.0)
    assert dlg.page_width_spin.isEnabled() and dlg.page_height_spin.isEnabled()
    assert dlg.fixed_radio.isChecked() and dlg.panel_mm() == pytest.approx((120.125, 80.375))
    dlg.page_width_spin.setValue(260.0)                       # the page only
    out = dlg.result_page()
    assert out.page_mm == (260.0, 100.0) and out.size_mm == (120.125, 80.375)
