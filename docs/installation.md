# Installation

Pycrograph runs on macOS and Windows (and anywhere Python and PySide6 run).

Pycrograph is in **beta**: every 0.x version is a beta, and features and
project files may still change between betas (a project saved by a newer beta
may not open in an older one). Each beta is a normal GitHub release with signed
apps, archived on Zenodo with a DOI (cite the version you used) and, from
0.3.0, published on PyPI. Version **1.0.0** will be the first stable release.

| Method | Best for | Python needed? |
|---|---|---|
| **GitHub release assets** | Most users | No |
| **From source** | Contributors, a specific commit | Yes (≥ 3.11) |
| **PyPI (`pip install`)** | Python users, Intel Macs (from 0.3.0, beta) | Yes (≥ 3.11) |

## Option 1 — GitHub release assets (recommended)

Download the build for your platform from the
[Releases page](https://github.com/TheBrickalista/Pycrograph/releases): take
the one marked *Latest* (a beta while the version is 0.x). Releases marked
*Pre-release* are a/b/rc test builds (such as `0.4.0rc1`), for testing only.

**macOS** — download `Pycrograph-vX.Y.Z-macOS.zip`, unzip it and move
`Pycrograph.app` to Applications. The app is **signed and notarized** by
Apple, so it opens without a security warning. It needs **macOS 15 or later
on Apple Silicon** (PySide6 6.11's binding modules require macOS 15). On an
Intel Mac with macOS 15 or later, install from PyPI or from source (Option 2).

**Windows** — download `Pycrograph-vX.Y.Z-Windows.exe` and run it. The
executable is **not code-signed** yet, so Windows SmartScreen warns on first
run ("Windows protected your PC"): click **More info → Run anyway**.

### Checking a download

Every release build runs `--selfcheck` on the exact file you download
(rendering and export of a synthetic image, and the certificate bundle the
update check uses, loaded without connecting). You can run it too:

```bash
/Applications/Pycrograph.app/Contents/MacOS/Pycrograph --selfcheck
```

## Option 2 — From source

```bash
git clone https://github.com/TheBrickalista/Pycrograph.git
cd Pycrograph
git checkout v0.3.0        # or stay on main for the latest code
uv sync --extra dev        # or: pip install -e ".[dev]"
uv run python -m pycrograph
```

Python 3.11 or later. A virtual environment is recommended (uv creates one).

## PyPI (from 0.3.0)

Every release from 0.3.0 on is on PyPI. While the version is 0.x it is a
beta: features and project files may change between betas. The a/b/rc test
builds are not uploaded.

```bash
python -m pip install pycrograph
pycrograph
```

Python 3.11 or later, preferably in a virtual environment. If you turn on the
update check (see *Updates* below), it tells a pip installation the command to
upgrade when a new version is out.

## Updates

At first launch Pycrograph asks whether it may check GitHub for a new version
when it starts. The answer is **No** unless you click **Yes** (closing the box
is also No), and it is asked only once. Change it at any time in
{doc}`guide/preferences` › *Software updates*, which also has **Check for
updates now**.

This is Pycrograph's only network access: one HTTPS request to GitHub's
releases API for this repository, verified with the certifi certificate
bundle. Nothing about you, your projects or your images is sent.

Only normal releases count as new versions (0.x betas are normal releases).
Releases marked *Pre-release* on GitHub (the a/b/rc test builds) are offered
only if you installed a test build yourself; it is then also told about the
final release.

When a new version exists, a banner at the top of {doc}`guide/home` says which
one and how to get it:

| Installed as | The banner says |
|---|---|
| App from a GitHub release asset | Download the new version from the Releases page. |
| Git clone (Option 2) | `git fetch --tags && git checkout <tag>`, in your clone |
| pip (PyPI) | `pip install -U pycrograph`, with `--pre` only when the new version is itself an a/b/rc version (such as `1.1.0rc1`); a release GitHub merely marks *Pre-release* gets no `--pre` |

**Release notes** opens the
[Releases page](https://github.com/TheBrickalista/Pycrograph/releases). At
startup the check stays silent when you are up to date, offline, or GitHub is
limiting requests; other problems show a small banner with **Details**. A check
that failed never says you are up to date.

## Where your data lives

Projects, the operation log and caches live in `~/.pycrograph` (override with
the `PYCROGRAPH_WORKSPACE` environment variable). Raw images are **not copied**:
they are registered by reference and read where they are (see
{doc}`concepts/provenance`).
