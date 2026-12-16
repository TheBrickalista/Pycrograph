# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only

"""The update check's Qt side: choice in QSettings (ui/update_prefs.py), the
background worker (ui/update_worker.py). Never touches the network: the
check itself is replaced."""

# SHARED-CORE candidate (from PysternBlot: tests/test_update_ui.py)

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QSettings, QThreadPool

from pycrograph import update_check as uc
from pycrograph.ui import update_prefs, update_worker
from pycrograph.ui.update_worker import UpdateCheckWorker


def fresh_install():
    """As before the first launch: nothing stored."""
    QSettings().remove("updates")


# ------------------------------------------------------------------ prefs
def test_settings_are_isolated_and_prompted_by_default(tmp_path):
    s = QSettings()
    assert s.format() == QSettings.IniFormat
    assert s.fileName().startswith(str(tmp_path))
    assert update_prefs.has_been_prompted() is True          # conftest default
    assert update_prefs.update_check_enabled() is False


def test_prefs_round_trip():
    fresh_install()
    assert update_prefs.has_been_prompted() is False
    assert update_prefs.update_check_enabled() is False
    update_prefs.set_prompted(True)
    update_prefs.set_update_check_enabled(True)
    s = QSettings()
    s.sync()
    assert s.value(update_prefs.KEY_PROMPTED, type=bool) is True
    assert s.value(update_prefs.KEY_ENABLED, type=bool) is True
    assert update_prefs.has_been_prompted() and update_prefs.update_check_enabled()
    update_prefs.set_update_check_enabled(False)
    assert update_prefs.update_check_enabled() is False


# ------------------------------------------------------------------ worker
def _run_worker(qtbot, worker):
    got = []
    worker.signals.finished.connect(got.append)
    pool = QThreadPool()
    pool.setMaxThreadCount(1)
    pool.start(worker)

    def arrived():
        # Late in the offscreen suite processEvents alone can leave the
        # queued signal pending: post it explicitly.
        QCoreApplication.sendPostedEvents()
        return bool(got)
    qtbot.waitUntil(arrived, timeout=5000)
    pool.waitForDone(5000)
    return got[0]


def test_worker_end_to_end(qtbot, monkeypatch):
    calls = []

    def fake_check(enabled, timeout):
        calls.append((enabled, timeout))
        return uc.CheckResult(uc.OUTCOME_UP_TO_DATE, current="0.2.2", latest="0.2.2")
    monkeypatch.setattr(update_worker, "check_for_update", fake_check)
    worker = UpdateCheckWorker(enabled=True)
    assert worker.autoDelete() is False
    result = _run_worker(qtbot, worker)
    assert result.outcome == uc.OUTCOME_UP_TO_DATE
    assert calls == [(True, 3.0)]


def test_worker_disabled_reports_none(qtbot, monkeypatch):
    # The real check: disabled returns None before any network access.
    def refuse(*args, **kwargs):
        raise AssertionError("a disabled check must not fetch")
    monkeypatch.setattr(uc, "fetch_releases", refuse)
    assert _run_worker(qtbot, UpdateCheckWorker(enabled=False)) is None


def test_worker_crash_is_a_failure(qtbot, monkeypatch):
    def boom(enabled, timeout):
        raise RuntimeError("bug in the check")
    monkeypatch.setattr(update_worker, "check_for_update", boom)
    result = _run_worker(qtbot, UpdateCheckWorker(enabled=True))
    assert result.failed and result.outcome != uc.OUTCOME_UP_TO_DATE
    assert result.category == uc.CATEGORY_UNEXPECTED
    assert "RuntimeError: bug in the check" in result.detail


# ------------------------------------------------------------------ window
import threading  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import QTimer, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QDesktopServices, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox  # noqa: E402

from pycrograph.ui import update_banner  # noqa: E402


@pytest.fixture
def window(qtbot, workspace):
    from pycrograph.ui.main_window import MainWindow
    w = MainWindow(workspace, auto_open=False)
    w.show()
    yield w
    w.close()
    w._update_pool.waitForDone(5000)


def result(outcome=uc.OUTCOME_UPDATE_AVAILABLE, **kw):
    base = dict(current="0.2.1", latest="0.2.2", latest_tag="v0.2.2", install_type="pip",
                instruction="Run: pip install -U --pre pycrograph")
    if outcome == uc.OUTCOME_CHECK_FAILED:
        base = dict(current="0.2.1", category=uc.CATEGORY_TLS, detail="SSLError: x")
    base.update(kw)
    return uc.CheckResult(outcome, **base)


def failed(category, **kw):
    return result(uc.OUTCOME_CHECK_FAILED, category=category, **kw)


class FakeCheck:
    """Replaces check_for_update in the worker: returns `value` (raises it
    if it is an exception), after `gate` is set when one is given."""

    def __init__(self, monkeypatch, value, gate: threading.Event | None = None):
        self.value, self.gate, self.calls = value, gate, 0
        monkeypatch.setattr(update_worker, "check_for_update", self)

    def __call__(self, enabled, timeout):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(5)
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


def wait_done(qtbot, win):
    def done():
        QCoreApplication.sendPostedEvents()
        return not win.update_check_running()
    qtbot.waitUntil(done, timeout=5000)


def run_check(qtbot, win, monkeypatch, value, manual):
    FakeCheck(monkeypatch, value)
    assert win.start_update_check(manual=manual)
    wait_done(qtbot, win)


@pytest.fixture
def dialogs(monkeypatch):
    """Records the manual check's dialogs instead of showing them."""
    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: seen.append(("info", a[2]))))
    monkeypatch.setattr(update_banner, "show_failure_dialog",
                        lambda parent, r, *a: seen.append(("failure", r.category)))
    return seen


def banner_text(win) -> str:
    return win.home.banner.findChild(QLabel, "updateMessage").text()


# -- first launch
def _answer(monkeypatch, answer):
    boxes = []

    def exec_(box):
        boxes.append(box)
        return answer
    monkeypatch.setattr(QMessageBox, "exec", exec_)
    return boxes


def test_first_launch_yes_enables_and_checks(qtbot, window, monkeypatch):
    fresh_install()
    boxes = _answer(monkeypatch, QMessageBox.Yes)
    fake = FakeCheck(monkeypatch, result(uc.OUTCOME_UP_TO_DATE))
    window.maybe_prompt_and_check_updates()
    (box,) = boxes
    assert box.text() == window.UPDATE_QUESTION                             # macOS: no title
    assert "only network access" in box.informativeText()
    assert box.defaultButton() is box.button(QMessageBox.No)               # default No
    assert update_prefs.has_been_prompted() and update_prefs.update_check_enabled()
    assert window.preferences_tab.update_check_cb.isChecked()
    wait_done(qtbot, window)
    assert fake.calls == 1


def test_first_launch_no_disables_and_does_not_check(window, monkeypatch):
    fresh_install()
    _answer(monkeypatch, QMessageBox.No)
    fake = FakeCheck(monkeypatch, result())
    window.maybe_prompt_and_check_updates()
    assert update_prefs.has_been_prompted() and not update_prefs.update_check_enabled()
    assert not window.preferences_tab.update_check_cb.isChecked()
    assert not window.update_check_running() and fake.calls == 0


@pytest.mark.parametrize("how", ["escape", "close"])
def test_first_launch_closing_the_box_is_no(qtbot, window, monkeypatch, how):
    """The real box: Esc or closing it answers No, for good (asked once)."""
    fresh_install()
    fake = FakeCheck(monkeypatch, result())
    acted = []

    def act():
        box = QApplication.activeModalWidget()
        if not isinstance(box, QMessageBox):
            QTimer.singleShot(20, act)
            return
        acted.append(box.informativeText())
        if how == "escape":
            qtbot.keyClick(box, Qt.Key_Escape)
        else:
            box.close()
    QTimer.singleShot(0, act)
    window.maybe_prompt_and_check_updates()
    assert acted and "only network access" in acted[0]
    assert update_prefs.has_been_prompted() is True
    assert update_prefs.update_check_enabled() is False
    assert fake.calls == 0


def test_first_launch_asked_once(window, monkeypatch):
    fresh_install()
    boxes = _answer(monkeypatch, QMessageBox.No)
    window.maybe_prompt_and_check_updates()
    window.maybe_prompt_and_check_updates()
    assert len(boxes) == 1


def test_answered_and_enabled_checks_without_asking(qtbot, window, monkeypatch):
    update_prefs.set_update_check_enabled(True)                  # prompted (conftest)
    boxes = _answer(monkeypatch, QMessageBox.Yes)
    fake = FakeCheck(monkeypatch, result(uc.OUTCOME_UP_TO_DATE))
    window.maybe_prompt_and_check_updates()
    wait_done(qtbot, window)
    assert boxes == [] and fake.calls == 1


# -- app.run
def test_app_run_schedules_the_question_for_a_visible_window_only(qtbot, workspace,
                                                                  monkeypatch):
    from pycrograph import app as app_module, paths
    monkeypatch.setenv(paths.WORKSPACE_ENV, str(workspace.root))
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    asked, built = [], []
    monkeypatch.setattr(app_module.MainWindow, "maybe_prompt_and_check_updates",
                        lambda self: asked.append(self))
    real_show = app_module.MainWindow.show
    monkeypatch.setattr(app_module.MainWindow, "show",
                        lambda self: (built.append(self), real_show(self)))
    app_module.run([])
    app_module.run([])
    first, second = built
    second.close()                                  # closed before the event loop
    try:
        qtbot.waitUntil(lambda: asked == [first], timeout=2000)
        qtbot.wait(50)
        assert asked == [first]
    finally:
        first.close()


# -- Preferences
def test_preferences_checkbox_and_check_now(qtbot, window, monkeypatch, dialogs):
    tab = window.preferences_tab
    assert not tab.update_check_cb.isChecked()
    tab.update_check_cb.setChecked(True)
    assert update_prefs.update_check_enabled() is True
    tab.update_check_cb.setChecked(False)
    assert update_prefs.update_check_enabled() is False
    fresh_install()
    tab.update_check_cb.setChecked(True)                    # counts as answered
    assert update_prefs.has_been_prompted()
    fake = FakeCheck(monkeypatch, result(uc.OUTCOME_UP_TO_DATE))
    tab.update_check_now_btn.click()
    wait_done(qtbot, window)
    assert fake.calls == 1 and dialogs == [("info", "Pycrograph 0.2.1 is the newest version.")]


def test_one_check_at_a_time(qtbot, window, monkeypatch, dialogs):
    gate = threading.Event()
    fake = FakeCheck(monkeypatch, result(uc.OUTCOME_UP_TO_DATE), gate)
    btn = window.preferences_tab.update_check_now_btn
    btn.click()
    assert window.update_check_running() and not btn.isEnabled()
    assert window.preferences_tab.update_status.text() == "Checking…"
    assert window.start_update_check(manual=True) is False           # ignored
    assert window.start_update_check(manual=False) is False
    gate.set()
    wait_done(qtbot, window)
    assert btn.isEnabled() and window.preferences_tab.update_status.text() == ""
    assert fake.calls == 1 and len(dialogs) == 1


@pytest.mark.parametrize("value", [RuntimeError("bug"), None], ids=["crash", "failure"])
def test_check_now_reenabled_after_failure(qtbot, window, monkeypatch, dialogs, value):
    value = value or failed(uc.CATEGORY_NETWORK)
    gate = threading.Event()
    FakeCheck(monkeypatch, value, gate)
    btn = window.preferences_tab.update_check_now_btn
    btn.click()
    assert not btn.isEnabled()
    gate.set()
    wait_done(qtbot, window)
    assert btn.isEnabled()
    expected = uc.CATEGORY_UNEXPECTED if isinstance(value, Exception) else uc.CATEGORY_NETWORK
    assert dialogs == [("failure", expected)]


def test_result_after_the_window_closed_is_ignored(qtbot, workspace, monkeypatch, dialogs):
    from pycrograph.ui.main_window import MainWindow
    win = MainWindow(workspace, auto_open=False)
    win.show()
    gate = threading.Event()
    fake = FakeCheck(monkeypatch, result(), gate)
    shown = []
    monkeypatch.setattr(win.home, "set_banner", lambda w: shown.append(w))
    assert win.start_update_check(manual=True)
    win.close()
    gate.set()
    wait_done(qtbot, win)
    win._update_pool.waitForDone(5000)
    assert fake.calls == 1 and shown == [] and dialogs == []
    assert win.start_update_check(manual=True) is False              # none after close


# -- banner
def test_update_banner_shown_replaced_dismissed(qtbot, window, monkeypatch):
    run_check(qtbot, window, monkeypatch, result(), manual=False)
    first = window.home.banner
    assert first is not None
    assert banner_text(window) == ("Update available: Pycrograph 0.2.2 (you have 0.2.1). "
                                   "Run: pip install -U --pre pycrograph")
    layout = window.home._root
    assert layout.indexOf(first) == 0                                   # at the very top
    run_check(qtbot, window, monkeypatch,
              result(latest="0.3.0", latest_tag="v0.3.0",
                     instruction="In your clone: git fetch --tags && git checkout v0.3.0"),
              manual=False)
    assert window.home.banner is not first and layout.indexOf(window.home.banner) == 0
    assert "0.3.0" in banner_text(window) and "git checkout v0.3.0" in banner_text(window)
    assert sum(1 for i in range(layout.count())
               if layout.itemAt(i).widget() is not None
               and layout.itemAt(i).widget().objectName() == "updateBanner") == 1
    window.home.banner.dismiss_btn.click()
    assert window.home.banner is None


def test_release_notes_opens_the_constant_only(qtbot, window, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url)))
    evil = "https://evil.example/releases"
    run_check(qtbot, window, monkeypatch,
              result(url=evil, latest_tag="v0.2.2", detail=evil), manual=False)
    window.home.banner.release_notes_btn.click()
    assert opened == [QUrl("https://github.com/TheBrickalista/Pycrograph/releases")]
    assert opened == [QUrl(uc.RELEASES_PAGE_URL)]


def test_banner_text_dark_with_a_dark_palette(qtbot):
    app = QApplication.instance()
    old = app.palette()
    dark = QPalette(old)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        dark.setColor(role, QColor("#f0f0f0"))
    app.setPalette(dark)
    try:
        for banner in (update_banner.update_banner(result(), lambda: None),
                       update_banner.failure_banner(failed(uc.CATEGORY_TLS), lambda: None)):
            qtbot.addWidget(banner)
            banner.show()
            label = banner.findChild(QLabel, "updateMessage")
            label.ensurePolished()
            assert label.palette().color(label.foregroundRole()).name() == update_banner.TEXT_COLOUR
            assert label.textFormat() == Qt.PlainText
    finally:
        app.setPalette(old)


# -- auto vs manual
@pytest.mark.parametrize("value", [
    result(uc.OUTCOME_UP_TO_DATE),
    failed(uc.CATEGORY_NETWORK),
    failed(uc.CATEGORY_HTTP, status_code=403, rate_limited=True),
    failed(uc.CATEGORY_HTTP, status_code=429, rate_limited=True),
    None,
], ids=["up-to-date", "offline", "403", "429", "disabled"])
def test_startup_check_is_silent(qtbot, window, monkeypatch, dialogs, value):
    run_check(qtbot, window, monkeypatch, value, manual=False)
    assert window.home.banner is None and dialogs == []


@pytest.mark.parametrize("value", [
    failed(uc.CATEGORY_TLS), failed(uc.CATEGORY_BAD_RESPONSE),
    failed(uc.CATEGORY_HTTP, status_code=404), RuntimeError("bug"),
], ids=["tls", "bad-response", "404", "crash"])
def test_startup_failure_banner_with_details(qtbot, window, monkeypatch, dialogs, value):
    run_check(qtbot, window, monkeypatch, value, manual=False)
    banner = window.home.banner
    assert banner is not None and dialogs == []
    assert "NOT mean you are up to date" in banner_text(window) or \
        "did not complete" in banner_text(window) or "failed" in banner_text(window)
    banner.details_btn.click()
    assert len(dialogs) == 1 and dialogs[0][0] == "failure"
    banner.dismiss_btn.click()
    assert window.home.banner is None


def test_manual_update_switches_to_home(qtbot, window, monkeypatch, dialogs):
    window.tabs.setCurrentWidget(window.preferences_tab)
    run_check(qtbot, window, monkeypatch, result(), manual=True)
    assert window.tabs.currentWidget() is window.home and window.home.banner is not None
    assert dialogs == []


def test_startup_update_does_not_switch_tabs(qtbot, window, monkeypatch):
    window.tabs.setCurrentWidget(window.preferences_tab)
    run_check(qtbot, window, monkeypatch, result(), manual=False)
    assert window.tabs.currentWidget() is window.preferences_tab
    assert window.home.banner is not None


@pytest.mark.parametrize("category", [uc.CATEGORY_NETWORK, uc.CATEGORY_TLS])
def test_manual_failure_is_a_dialog_never_up_to_date(qtbot, window, monkeypatch, dialogs,
                                                     category):
    run_check(qtbot, window, monkeypatch, failed(category), manual=True)
    assert dialogs == [("failure", category)] and window.home.banner is None


def test_failure_dialog_has_details(qtbot, monkeypatch):
    boxes = _answer(monkeypatch, QMessageBox.Ok)
    update_banner.show_failure_dialog(None, failed(uc.CATEGORY_HTTP, status_code=404,
                                                   detail="HTTP 404: Not Found"))
    (box,) = boxes
    assert "HTTP 404" in box.text() and "up to date" not in box.text().replace("NOT mean you are up to date", "")
    assert box.detailedText() == "Category: http\nHTTP status: 404\nError: HTTP 404: Not Found"
