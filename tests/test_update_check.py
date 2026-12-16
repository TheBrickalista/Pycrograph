# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only

"""The opt-in update check (pycrograph/update_check.py), without Qt and
without the network: urlopen is replaced by a function that fails the test
unless a test patches it with a fake reply."""

# SHARED-CORE candidate (from PysternBlot: tests/test_update_check.py)

from __future__ import annotations

import json
import re
import ssl
import sys
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pycrograph import update_check as uc

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network")
    monkeypatch.setattr(uc.urllib.request, "urlopen", refuse)
    monkeypatch.delenv(uc.FAKE_VERSION_ENV, raising=False)


def rel(tag, prerelease=False, draft=False):
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft}


# ------------------------------------------------------------------ versions
V = uc.parse_version


@pytest.mark.parametrize("lo, hi", [
    ("0.2.1", "0.2.2"), ("0.2.2", "0.10.0"), ("0.9", "1.0"),
    ("1.0a1", "1.0a2"), ("1.0a9", "1.0b1"), ("1.0b2", "1.0rc1"), ("1.0rc3", "1.0"),
    ("1.0", "1.0.1a1"), ("1.0.0", "1.0.1"), ("v0.2.2", "0.3"),
])
def test_version_order(lo, hi):
    assert V(lo) < V(hi) and V(hi) > V(lo) and V(lo) != V(hi)


@pytest.mark.parametrize("a, b", [("1.0", "1.0.0"), ("v1.0", "1"), ("0.2.0", "0.2"),
                                  ("1.0rc1", "1.0.0rc1")])
def test_version_equality(a, b):
    assert V(a) == V(b) and hash(V(a)) == hash(V(b))


@pytest.mark.parametrize("tag", [
    "", "v", "nightly", "1.0\n", "1.0\nrm -rf", " 1.0", "1.0 ", "V1.0", "1.0-beta",
    "1.0.dev1", "1.0rc", "1.0.0.post1", "1..0", ".1", "1.", "v1.0rc1x", "١.٠",
    "9" * 5000, None, 1, ["1.0"],
])
def test_unusable_tags(tag):
    assert V(tag) is None


def test_version_text_and_prerelease_flag():
    assert V("v0.2.2").text == "0.2.2" and not V("v0.2.2").is_prerelease
    assert V("1.0rc1").is_prerelease and V("1.0b2").is_prerelease and V("1.0a1").is_prerelease


@pytest.mark.parametrize("current, latest, expected", [
    ("0.2.1", "v0.2.2", True), ("0.2.2", "v0.2.2", False), ("0.3", "0.2.2", False),
    ("garbage", "1.0", False), ("1.0", "", False), ("", "", False),
])
def test_is_update_available(current, latest, expected):
    assert uc.is_update_available(current, latest) is expected


# ------------------------------------------------------------------ pick_latest
@pytest.mark.parametrize("current", ["0.2.2", "0.3.0", "1.0.0"])
def test_stable_install_ignores_flagged_and_abrc_releases(current):
    """A stable install, 0.x betas included, never sees pre-releases."""
    flagged = [rel("v0.2.2", True), rel("v0.4.0", True), rel("v1.1.0", True)]
    abrc = [rel("v0.4.0rc1"), rel("v0.4.0b1"), rel("v1.1.0a1")]
    assert uc.pick_latest(flagged, V(current)) is None
    assert uc.pick_latest(abrc, V(current)) is None
    assert uc.pick_latest(flagged + abrc + [rel("v0.3.5")], V(current)) == (V("0.3.5"), "v0.3.5")


def test_stable_install_ignores_prereleases():
    releases = [rel("v1.2.0rc1"), rel("v1.1.5", prerelease=True), rel("v1.1.0")]
    assert uc.pick_latest(releases, V("1.0.0")) == (V("1.1.0"), "v1.1.0")
    assert uc.pick_latest([rel("v0.2.2", True)], V("1.0.0")) is None


@pytest.mark.parametrize("current", ["0.4.0rc1", "1.1.0rc2"])
def test_prerelease_install_sees_newer_prereleases_and_the_final(current):
    cur = V(current)
    newer_pre = f"v{current[:-1]}{int(current[-1]) + 1}"            # rc1 -> rc2
    final = f"v{current.split('rc')[0]}"
    assert uc.pick_latest([rel(newer_pre, True)], cur)[1] == newer_pre
    assert uc.pick_latest([rel(newer_pre, True), rel(final)], cur)[1] == final
    assert uc.pick_latest([rel("v9.0.0", True)], cur)[1] == "v9.0.0"  # flag only


def test_drafts_and_bad_entries_skipped():
    releases = [rel("v9.0.0", draft=True), "v8.0.0", None, {"tag_name": None},
                {"name": "no tag"}, rel("nightly"), rel("v0.3.0")]
    assert uc.pick_latest(releases, V("0.1.0"))[1] == "v0.3.0"


@pytest.mark.parametrize("entry", [{"tag_name": "v1.5.0"},
                                   {"tag_name": "v1.5.0", "prerelease": None},
                                   {"tag_name": "v1.5.0", "prerelease": "false"}])
def test_missing_prerelease_flag_counts_as_prerelease(entry):
    assert uc.pick_latest([entry], V("1.0.0")) is None
    assert uc.pick_latest([entry], V("0.9.0")) is None
    assert uc.pick_latest([entry], V("1.5.0rc1"))[1] == "v1.5.0"


def test_highest_wins_whatever_the_order():
    releases = [rel("v0.2.0"), rel("v0.10.0"), rel("v0.9.0")]
    assert uc.pick_latest(releases, V("0.1"))[1] == "v0.10.0"


def test_empty_list_has_no_candidate():
    assert uc.pick_latest([], V("0.1.0")) is None


# ------------------------------------------------------------------ install types
def test_install_type_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert uc.detect_install_type() == uc.INSTALL_FROZEN


def test_install_type_git_and_pip(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    pkg = tmp_path / "clone" / "pycrograph"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(uc, "_package_dir", lambda: pkg)
    assert uc.detect_install_type() == uc.INSTALL_PIP
    (tmp_path / "clone" / ".git").write_text("gitdir: elsewhere\n")      # worktree file
    assert uc.detect_install_type() == uc.INSTALL_GIT


@pytest.mark.parametrize("install, tag, expected", [
    (uc.INSTALL_FROZEN, "v0.3.0", "Download the new version from the Releases page."),
    (uc.INSTALL_PIP, "v1.1.0", "Run: pip install -U pycrograph"),
    (uc.INSTALL_PIP, "v1.1.0rc1", "Run: pip install -U --pre pycrograph"),
    (uc.INSTALL_GIT, "v0.3.0", "In your clone: git fetch --tags && git checkout v0.3.0"),
])
def test_instructions(install, tag, expected):
    assert uc.update_instruction(install, tag) == expected


# ------------------------------------------------------------------ fetch
class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amt=None):
        return self._body if amt is None else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class _ExplodingResponse(_FakeResponse):
    def __init__(self, exc):
        self._exc = exc

    def read(self, amt=None):
        raise self._exc


def _urlopen(**kw):
    return patch.object(uc.urllib.request, "urlopen", **kw)


def _reply(releases) -> _FakeResponse:
    return _FakeResponse(json.dumps(releases).encode())


def _fetch_error(**kw) -> uc.UpdateCheckError:
    with _urlopen(**kw):
        with pytest.raises(uc.UpdateCheckError) as info:
            uc.fetch_releases()
    return info.value


def test_request_url_headers_timeout_and_certifi_context():
    import certifi
    with _urlopen(return_value=_reply([rel("v0.2.2", True)])) as mock_open, \
         patch.object(uc.ssl, "create_default_context",
                      wraps=uc.ssl.create_default_context) as mock_ctx:
        assert uc.fetch_releases() == [rel("v0.2.2", True)]
    req = mock_open.call_args.args[0]
    assert req.full_url == "https://api.github.com/repos/TheBrickalista/Pycrograph/releases?per_page=10"
    assert req.get_header("User-agent") == "Pycrograph-update-check"
    assert mock_open.call_args.kwargs["timeout"] == 3.0
    mock_ctx.assert_called_once_with(cafile=certifi.where())
    assert isinstance(mock_open.call_args.kwargs["context"], ssl.SSLContext)


def test_without_certifi_the_system_trust_store_is_used(monkeypatch):
    monkeypatch.setitem(sys.modules, "certifi", None)          # import certifi -> ImportError
    with patch.object(uc.ssl, "create_default_context",
                      wraps=uc.ssl.create_default_context) as mock_ctx:
        assert isinstance(uc.build_ssl_context(), ssl.SSLContext)
    mock_ctx.assert_called_once_with()


def test_tls_failure_wrapped_in_urlerror():
    err = urllib.error.URLError(ssl.SSLCertVerificationError(
        "certificate verify failed: unable to get local issuer certificate"))
    e = _fetch_error(side_effect=err)
    assert e.category == uc.CATEGORY_TLS and "certificate verify failed" in e.detail


def test_bare_ssl_error_during_read():
    assert _fetch_error(return_value=_ExplodingResponse(ssl.SSLError("bad record mac"))
                        ).category == uc.CATEGORY_TLS


def test_missing_ca_bundle(monkeypatch):
    import certifi
    monkeypatch.setattr(certifi, "where", lambda: "/nonexistent/cacert.pem")
    e = _fetch_error(side_effect=AssertionError("must not connect"))
    assert e.category == uc.CATEGORY_TLS and "CA bundle unavailable" in e.detail


@pytest.mark.parametrize("exc", [
    urllib.error.URLError("offline"),
    urllib.error.URLError(OSError(8, "nodename nor servname provided")),     # DNS
    TimeoutError("timed out"),
    ConnectionResetError("reset"),
])
def test_network_failures(exc):
    assert _fetch_error(side_effect=exc).category == uc.CATEGORY_NETWORK


def _http_error(code):
    return urllib.error.HTTPError(uc.GITHUB_RELEASES_URL, code, "err", {}, None)


@pytest.mark.parametrize("code, rate_limited", [
    (403, True), (429, True), (404, False), (500, False), (503, False),
])
def test_http_errors(code, rate_limited):
    e = _fetch_error(side_effect=_http_error(code))
    assert (e.category, e.status_code, e.rate_limited) == (uc.CATEGORY_HTTP, code, rate_limited)


@pytest.mark.parametrize("body", [
    pytest.param(b"this is not json {{{", id="not-json"),
    pytest.param(b"\xff\xfe not utf-8", id="not-utf8"),
    pytest.param(json.dumps({"tag_name": "v9.9.9"}).encode(), id="object"),
    pytest.param(b"null", id="null"),
    pytest.param(b"[" * 100_000 + b"]" * 100_000, id="deeply-nested"),
    # Explicit id: a ~1 MB bytes value as a node id once hung a CI run (PysternBlot).
    pytest.param(b"x" * (uc.MAX_RESPONSE_BYTES + 10), id="oversize"),
])
def test_bad_response(body):
    assert _fetch_error(return_value=_FakeResponse(body)).category == uc.CATEGORY_BAD_RESPONSE


def test_oversized_valid_json_is_refused():
    body = b"[" + b" " * uc.MAX_RESPONSE_BYTES + b"]"
    assert _fetch_error(return_value=_FakeResponse(body)).category == uc.CATEGORY_BAD_RESPONSE


def test_unexpected_exception_is_not_swallowed():
    with _urlopen(side_effect=RuntimeError("bug")):
        with pytest.raises(RuntimeError):
            uc.fetch_releases()


# ------------------------------------------------------------------ check_for_update
def _installed(monkeypatch, v="0.2.1", install=uc.INSTALL_PIP):
    monkeypatch.setattr(uc, "get_installed_version_with_source", lambda: (v, "metadata"))
    monkeypatch.setattr(uc, "detect_install_type", lambda: install)


def test_disabled_returns_none_without_network():
    with patch.object(uc, "fetch_releases", Mock()) as fetch:
        assert uc.check_for_update(enabled=False) is None
    fetch.assert_not_called()


def test_update_available(monkeypatch):
    _installed(monkeypatch, "0.2.1", uc.INSTALL_GIT)
    with _urlopen(return_value=_reply([rel("v0.2.2"), rel("v0.2.1")])):
        r = uc.check_for_update(True)
    assert r.outcome == uc.OUTCOME_UPDATE_AVAILABLE and not r.failed
    assert (r.current, r.latest, r.latest_tag) == ("0.2.1", "0.2.2", "v0.2.2")
    assert r.instruction == "In your clone: git fetch --tags && git checkout v0.2.2"
    assert r.url == uc.RELEASES_PAGE_URL == "https://github.com/TheBrickalista/Pycrograph/releases"


@pytest.mark.parametrize("entry, instruction", [
    (rel("v0.3.0", prerelease=True), "Run: pip install -U pycrograph"),       # GitHub flag only
    ({"tag_name": "v0.3.0"}, "Run: pip install -U pycrograph"),               # flag missing
    (rel("v0.3.0rc1", prerelease=True), "Run: pip install -U --pre pycrograph"),
    (rel("v0.3.0b2", prerelease=False), "Run: pip install -U --pre pycrograph"),
])
def test_pre_flag_follows_the_version_not_githubs_flag(monkeypatch, entry, instruction):
    """--pre only when the new version itself is a/b/rc (PEP 440): GitHub's
    prerelease flag decides which releases count, never the pip command."""
    _installed(monkeypatch, "0.3.0b1", uc.INSTALL_PIP)        # sees every kind of release
    with _urlopen(return_value=_reply([entry])):
        r = uc.check_for_update(True)
    assert r.outcome == uc.OUTCOME_UPDATE_AVAILABLE and r.instruction == instruction


def test_url_never_comes_from_the_reply(monkeypatch):
    _installed(monkeypatch)
    entry = dict(rel("v0.3.0"), html_url="https://evil.example/", url="https://evil.example/")
    with _urlopen(return_value=_reply([entry])):
        assert uc.check_for_update(True).url == uc.RELEASES_PAGE_URL


@pytest.mark.parametrize("releases", [[], [rel("v0.2.1", True)], [rel("v0.2.0", True)],
                                      [rel("nightly"), rel("v9.0", draft=True)]])
def test_up_to_date(monkeypatch, releases):
    _installed(monkeypatch, "0.2.1")
    with _urlopen(return_value=_reply(releases)):
        r = uc.check_for_update(True)
    assert r.outcome == uc.OUTCOME_UP_TO_DATE and not r.failed


@pytest.mark.parametrize("v", ["0.3.0", "1.0.0"])
def test_stable_install_up_to_date_despite_newer_prerelease(monkeypatch, v):
    _installed(monkeypatch, v)
    with _urlopen(return_value=_reply([rel("v1.1.0rc1", True), rel("v1.1.0", True), rel(f"v{v}")])):
        assert uc.check_for_update(True).outcome == uc.OUTCOME_UP_TO_DATE


@pytest.mark.parametrize("kw, category", [
    (dict(side_effect=urllib.error.URLError("offline")), uc.CATEGORY_NETWORK),
    (dict(side_effect=_http_error(404)), uc.CATEGORY_HTTP),
    (dict(side_effect=urllib.error.URLError(ssl.SSLError("x"))), uc.CATEGORY_TLS),
    (dict(return_value=_FakeResponse(b"{}")), uc.CATEGORY_BAD_RESPONSE),
])
def test_failure_is_never_up_to_date(monkeypatch, kw, category):
    _installed(monkeypatch)
    with _urlopen(**kw):
        r = uc.check_for_update(True)
    assert r.outcome == uc.OUTCOME_CHECK_FAILED and r.failed and r.category == category


def test_rate_limited_result(monkeypatch):
    _installed(monkeypatch)
    with _urlopen(side_effect=_http_error(429)):
        r = uc.check_for_update(True)
    assert r.failed and r.rate_limited and r.status_code == 429
    assert not uc.should_show_auto_failure(r)


@pytest.mark.parametrize("v", ["", "dev", "0.2.2+local"])
def test_unreadable_installed_version_is_a_failure(monkeypatch, v):
    _installed(monkeypatch, v)
    with patch.object(uc, "fetch_releases", Mock()) as fetch:
        r = uc.check_for_update(True)
    assert r.failed and r.category == uc.CATEGORY_BAD_RESPONSE
    fetch.assert_not_called()


def test_failure_messages_never_claim_up_to_date():
    for cat in (uc.CATEGORY_TLS, uc.CATEGORY_NETWORK, uc.CATEGORY_HTTP,
                uc.CATEGORY_BAD_RESPONSE, uc.CATEGORY_UNEXPECTED):
        for limited in (False, True):
            msg = uc.describe_failure(uc.CheckResult(uc.OUTCOME_CHECK_FAILED, category=cat,
                                                     status_code=403, rate_limited=limited))
            assert "did not complete" in msg or "NOT mean" in msg or "failed" in msg
            assert "you are up to date" not in msg.replace("NOT mean you are up to date", "")


@pytest.mark.parametrize("category, limited, shown", [
    (uc.CATEGORY_NETWORK, False, False), (uc.CATEGORY_HTTP, True, False),
    (uc.CATEGORY_HTTP, False, True), (uc.CATEGORY_TLS, False, True),
    (uc.CATEGORY_BAD_RESPONSE, False, True), (uc.CATEGORY_UNEXPECTED, False, True),
])
def test_should_show_auto_failure(category, limited, shown):
    r = uc.CheckResult(uc.OUTCOME_CHECK_FAILED, category=category, rate_limited=limited)
    assert uc.should_show_auto_failure(r) is shown
    assert not uc.should_show_auto_failure(uc.CheckResult(uc.OUTCOME_UP_TO_DATE))


# ------------------------------------------------------------------ fake version
def test_fake_version_overrides_the_update_check_only(monkeypatch, caplog, workspace):
    monkeypatch.setenv(uc.FAKE_VERSION_ENV, "0.1.0")
    with caplog.at_level("WARNING", logger="pycrograph.update"):
        assert uc.get_update_check_version() == ("0.1.0", "fake")
    assert "PYCROGRAPH_FAKE_VERSION=0.1.0" in caplog.text
    real, source = uc.get_installed_version_with_source()
    assert real != "0.1.0" and source in ("metadata", "fallback")
    import pycrograph
    assert pycrograph.__version__ != "0.1.0"
    assert workspace.create_project("p").project.app_version == pycrograph.__version__
    monkeypatch.setattr(uc, "detect_install_type", lambda: uc.INSTALL_PIP)
    with _urlopen(return_value=_reply([rel("v0.3.0")])):
        r = uc.check_for_update(True)
    assert r.outcome == uc.OUTCOME_UPDATE_AVAILABLE
    assert (r.current, r.version_source) == ("0.1.0", "fake")


def _sources():
    files = sorted((ROOT / "pycrograph").rglob("*.py")) + [ROOT / "launcher.py"]
    return {p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8") for p in files}


def test_only_update_check_reads_the_fake_version():
    hits = [p for p, text in _sources().items() if "PYCROGRAPH_FAKE_VERSION" in text]
    assert hits == ["pycrograph/update_check.py"]


def test_update_check_is_the_only_module_that_opens_a_url():
    net = re.compile(r"urlopen|urllib\.request|http\.client|import requests|httpx|aiohttp"
                     r"|QNetworkAccessManager|QTcpSocket|QSslSocket|create_connection")
    hits = [p for p, text in _sources().items() if net.search(text)]
    assert hits == ["pycrograph/update_check.py"]
