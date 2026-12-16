# Pycrograph
# SPDX-License-Identifier: GPL-3.0-only
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.

# SHARED-CORE candidate (from PysternBlot: pysternblot/update_check.py)

"""
Opt-in update check: Pycrograph's only network access (no Qt here; the
worker is ui/update_worker.py, the choice ui/update_prefs.py).

One HTTPS GET to GitHub's releases API, verified against certifi's CA bundle
(the system trust store if certifi is missing), 3 s timeout, reply capped at
1 MB. Nothing about the user is sent.

Differences from PysternBlot:

- ``/releases?per_page=10`` instead of ``/releases/latest``, which ignores
  GitHub pre-releases. Drafts and unusable tags are skipped and the highest
  version wins. Pre-releases (GitHub's ``prerelease`` flag, a missing flag,
  or an a/b/rc version) are offered only to an installed pre-release, for
  every install type; a stable install (0.x betas included: they are normal
  releases) only sees stable releases. No candidate = up to date.
- A small version parser (no ``packaging`` dependency): tags matching
  ``v?N(.N)*((a|b|rc)N)?`` exactly; 1.0 == 1.0.0; a < b < rc < final.
- Three install types (frozen app, pip, git clone), each with its own
  instruction.

A failure is never reported as up to date. The link shown to the user is
RELEASES_PAGE_URL, never a URL taken from GitHub's reply.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Optional

GITHUB_RELEASES_URL = "https://api.github.com/repos/TheBrickalista/Pycrograph/releases?per_page=10"
RELEASES_PAGE_URL = "https://github.com/TheBrickalista/Pycrograph/releases"
_USER_AGENT = "Pycrograph-update-check"
DEFAULT_TIMEOUT = 3.0

# Ten releases are a few tens of KB; 1 MB is generous headroom while still
# stopping a misbehaving endpoint from streaming an unbounded body into memory.
MAX_RESPONSE_BYTES = 1 * 1024 * 1024

# Overrides the installed version for the update check ONLY (see
# get_update_check_version). Never read anywhere else: About, provenance and
# project files always report the real version.
FAKE_VERSION_ENV = "PYCROGRAPH_FAKE_VERSION"

OUTCOME_UP_TO_DATE = "up_to_date"
OUTCOME_UPDATE_AVAILABLE = "update_available"
OUTCOME_CHECK_FAILED = "check_failed"

CATEGORY_TLS = "tls_certificate"
CATEGORY_NETWORK = "network"
CATEGORY_HTTP = "http"
CATEGORY_BAD_RESPONSE = "bad_response"
# A programming error inside the check itself: not an expected failure, but
# still never allowed to look like "up to date".
CATEGORY_UNEXPECTED = "unexpected"

INSTALL_FROZEN = "frozen"
INSTALL_PIP = "pip"
INSTALL_GIT = "git"

_log = logging.getLogger("pycrograph.update")


# ------------------------------------------------------------------ versions
_TAG_RE = re.compile(r"v?(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?", re.ASCII)
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}
_FINAL = (3, 0)                     # sorts after every a / b / rc


@functools.total_ordering
@dataclass(frozen=True, eq=False)
class Version:
    release: tuple[int, ...]        # trailing zeros dropped: 1.0 == 1.0.0
    pre: Optional[tuple[int, int]]  # (rank of a / b / rc, number); None = final
    text: str                       # as tagged, without the leading "v"

    def _key(self) -> tuple:
        return (self.release, self.pre or _FINAL)

    @property
    def is_prerelease(self) -> bool:
        return self.pre is not None

    def __eq__(self, other) -> bool:
        return isinstance(other, Version) and self._key() == other._key()

    def __lt__(self, other: "Version") -> bool:
        return self._key() < other._key()

    def __hash__(self) -> int:
        return hash(self._key())


def parse_version(tag) -> Optional[Version]:
    """The version of a tag such as "v0.2.2", "1.0" or "1.0rc1"; None for
    anything else (fullmatch: no spaces, newlines or suffixes)."""
    if not isinstance(tag, str):
        return None
    m = _TAG_RE.fullmatch(tag)
    if not m:
        return None
    try:
        release = tuple(int(x) for x in m.group(1).split("."))
        pre = (_PRE_RANK[m.group(2)], int(m.group(3))) if m.group(2) else None
    except ValueError:               # absurdly long digit strings
        return None
    while release and release[-1] == 0:
        release = release[:-1]
    return Version(release, pre, tag[1:] if tag.startswith("v") else tag)


def allows_prereleases(current: Version) -> bool:
    """Pre-releases are offered only to an installed pre-release (a/b/rc).
    Every 0.x beta from 0.3.0 on is a normal release; a/b/rc test builds are
    GitHub pre-releases, never on PyPI, so a stable install never sees them."""
    return current.is_prerelease


def pick_latest(releases: list, current: Version) -> Optional[tuple[Version, str]]:
    """(version, tag) of the highest usable release, or None. Drafts, entries
    that are not objects and unusable tags are skipped; a missing or non-bool
    ``prerelease`` flag counts as a pre-release."""
    allow_pre = allows_prereleases(current)
    best: Optional[tuple[Version, str]] = None
    for entry in releases:
        if not isinstance(entry, dict) or entry.get("draft"):
            continue
        tag = entry.get("tag_name")
        v = parse_version(tag)
        if v is None:
            continue
        prerelease = entry.get("prerelease") is not False or v.is_prerelease
        if prerelease and not allow_pre:
            continue
        if best is None or v > best[0]:
            best = (v, tag)
    return best


def is_update_available(current: str, latest: str) -> bool:
    """True when both parse and latest is higher; never raises."""
    cur, lat = parse_version(current), parse_version(latest)
    return bool(cur and lat and lat > cur)


# ------------------------------------------------------------------ results
class UpdateCheckError(Exception):
    """A classified update-check failure."""

    def __init__(self, category: str, detail: str,
                 status_code: Optional[int] = None, rate_limited: bool = False):
        super().__init__(detail)
        self.category = category
        self.detail = detail
        self.status_code = status_code
        self.rate_limited = rate_limited


@dataclass
class CheckResult:
    outcome: str
    current: str = ""
    latest: str = ""                # version text, no "v"
    latest_tag: str = ""            # the tag as published (git checkout)
    version_source: str = ""
    install_type: str = ""
    instruction: str = ""
    url: str = RELEASES_PAGE_URL
    category: Optional[str] = None
    status_code: Optional[int] = None
    rate_limited: bool = False
    detail: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome == OUTCOME_CHECK_FAILED


# ------------------------------------------------------------------ install
def get_installed_version_with_source() -> tuple[str, str]:
    """(version, source) where source is "metadata", "fallback" or "none"."""
    try:
        return version("pycrograph"), "metadata"
    except PackageNotFoundError:
        pass
    try:
        from pycrograph import __version__
        return __version__, "fallback"
    except ImportError:              # pragma: no cover
        return "", "none"


def get_update_check_version() -> tuple[str, str]:
    """The version the UPDATE CHECK compares against. Honours
    PYCROGRAPH_FAKE_VERSION (source "fake"); nothing else reads it."""
    fake = os.environ.get(FAKE_VERSION_ENV, "").strip()
    if fake:
        _log.warning("%s=%s is set: the update check is comparing against this fake "
                     "version, not the installed one.", FAKE_VERSION_ENV, fake)
        return fake, "fake"
    return get_installed_version_with_source()


def _package_dir() -> Path:
    return Path(__file__).resolve().parent


def detect_install_type() -> str:
    """frozen (PyInstaller app), git (the package folder's parent is a git
    clone: .git folder or worktree file) or pip."""
    if getattr(sys, "frozen", False):
        return INSTALL_FROZEN
    try:
        if (_package_dir().parent / ".git").exists():
            return INSTALL_GIT
    except OSError:
        pass
    return INSTALL_PIP


def update_instruction(install_type: str, tag: str) -> str:
    """What to do to get `tag` (a tag parse_version accepted). pip gets
    ``--pre`` only when the version itself is a/b/rc (PEP 440), never
    because of GitHub's prerelease flag (pip only reads the version)."""
    if install_type == INSTALL_FROZEN:
        return "Download the new version from the Releases page."
    if install_type == INSTALL_GIT:
        return f"In your clone: git fetch --tags && git checkout {tag}"
    v = parse_version(tag)
    pre = " --pre" if v is not None and v.is_prerelease else ""
    return f"Run: pip install -U{pre} pycrograph"


# ------------------------------------------------------------------ fetch
def build_ssl_context() -> ssl.SSLContext:
    """Verify against certifi's CA bundle explicitly: a frozen app cannot rely
    on the OS trust store being visible to its embedded OpenSSL. Without
    certifi (installed without its dependencies) the system trust store is
    used; a failure there is still a TLS failure."""
    try:
        import certifi
    except ImportError:
        _log.info("certifi is not installed; the update check uses the system trust store.")
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _classify(exc: BaseException) -> UpdateCheckError:
    # Order matters. HTTPError is a URLError subclass, so it goes first.
    # ssl.SSLCertVerificationError is also a ValueError and an OSError, so
    # TLS is tested before bad_response and network.
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        return UpdateCheckError(CATEGORY_HTTP, f"HTTP {code}: {exc.reason}",
                                status_code=code, rate_limited=code in (403, 429))
    if isinstance(exc, urllib.error.URLError):
        # Connection-time TLS failures arrive as URLError(reason=SSLError).
        reason = exc.reason
        if isinstance(reason, ssl.SSLError):
            return UpdateCheckError(CATEGORY_TLS, f"{type(reason).__name__}: {reason}")
        return UpdateCheckError(CATEGORY_NETWORK, f"{type(exc).__name__}: {reason}")
    if isinstance(exc, ssl.SSLError):            # bare, e.g. while reading the body
        return UpdateCheckError(CATEGORY_TLS, f"{type(exc).__name__}: {exc}")
    if isinstance(exc, OSError):                 # TimeoutError, ConnectionError, ...
        return UpdateCheckError(CATEGORY_NETWORK, f"{type(exc).__name__}: {exc}")
    if isinstance(exc, (ValueError, KeyError, TypeError, RecursionError)):  # JSON
        return UpdateCheckError(CATEGORY_BAD_RESPONSE, f"{type(exc).__name__}: {exc}")
    raise exc


def fetch_releases(timeout: float = DEFAULT_TIMEOUT) -> list:
    """GitHub's list of recent releases (raw JSON objects), or raise
    UpdateCheckError."""
    try:
        context = build_ssl_context()
    except (OSError, ssl.SSLError) as exc:
        raise UpdateCheckError(
            CATEGORY_TLS, f"CA bundle unavailable: {type(exc).__name__}: {exc}") from exc
    try:
        req = urllib.request.Request(GITHUB_RELEASES_URL, headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            body = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise UpdateCheckError(CATEGORY_BAD_RESPONSE, "Response exceeded the size limit.")
        data = json.loads(body)
    except UpdateCheckError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise _classify(exc) from exc
    if not isinstance(data, list):
        raise UpdateCheckError(CATEGORY_BAD_RESPONSE,
                               f"Expected a list of releases, got {type(data).__name__}.")
    return data


# ------------------------------------------------------------------ messages
def describe_failure(result: CheckResult) -> str:
    """Plain-language message for a failed check (the exception text is
    separate, in result.detail)."""
    cat = result.category
    if cat == CATEGORY_TLS:
        return ("Pycrograph could not verify GitHub's security certificate, so the update "
                "check did not complete. This does NOT mean you are up to date.")
    if cat == CATEGORY_NETWORK:
        return ("Pycrograph could not reach GitHub. Check your internet connection and try "
                "again. This does NOT mean you are up to date.")
    if cat == CATEGORY_HTTP:
        if result.rate_limited:
            return (f"GitHub is limiting update checks from this network "
                    f"(HTTP {result.status_code}). Try again later. This does NOT mean "
                    f"you are up to date.")
        return (f"GitHub returned an error (HTTP {result.status_code}), so the update check "
                f"did not complete.")
    if cat == CATEGORY_BAD_RESPONSE:
        return "GitHub's reply could not be understood, so the update check did not complete."
    return "The update check failed unexpectedly."


def should_show_auto_failure(result: CheckResult) -> bool:
    """Startup checks stay quiet when offline or rate-limited (logged only),
    but show problems that will not fix themselves."""
    if not result.failed:
        return False
    if result.category == CATEGORY_NETWORK:
        return False
    if result.category == CATEGORY_HTTP and result.rate_limited:
        return False
    return True


# ------------------------------------------------------------------ check
def _failure(error: UpdateCheckError, current: str, source: str) -> CheckResult:
    return CheckResult(outcome=OUTCOME_CHECK_FAILED, current=current, version_source=source,
                       category=error.category, status_code=error.status_code,
                       rate_limited=error.rate_limited, detail=error.detail)


def check_for_update(enabled: bool, timeout: float = DEFAULT_TIMEOUT) -> Optional[CheckResult]:
    """None only when the check is disabled; otherwise a CheckResult with one
    of three outcomes. A failure is never reported as up to date."""
    if not enabled:
        return None
    current, source = get_update_check_version()
    current_v = parse_version(current)
    if current_v is None:
        return _failure(UpdateCheckError(
            CATEGORY_BAD_RESPONSE, f"Could not read the installed version ({current!r})."),
            current, source)
    try:
        releases = fetch_releases(timeout)
    except UpdateCheckError as exc:
        _log.warning("Update check failed (%s): %s", exc.category, exc.detail)
        return _failure(exc, current, source)

    install_type = detect_install_type()
    best = pick_latest(releases, current_v)
    if best is not None and best[0] > current_v:
        latest, tag = best
        return CheckResult(outcome=OUTCOME_UPDATE_AVAILABLE, current=current,
                           latest=latest.text, latest_tag=tag, version_source=source,
                           install_type=install_type,
                           instruction=update_instruction(install_type, tag))
    return CheckResult(outcome=OUTCOME_UP_TO_DATE, current=current,
                       latest=best[0].text if best else "", latest_tag=best[1] if best else "",
                       version_source=source, install_type=install_type)
