<!--
SHARED-CORE candidate (from PysternBlot: .github/RELEASE_TEMPLATE.md) — adapted.
Release-notes header for Pycrograph. Paste at the top of each GitHub release's
notes, replace every VERSION with the release number (e.g. 0.2.0 or 0.2.0b1,
without the "v"), then add the changes from CHANGELOG.md below it.
Every 0.x release (from 0.3.0) is a beta published as a NORMAL GitHub
release: "Set as a pre-release" unticked, "Set as latest" ticked. publish.yml
then uploads it to PyPI after the signed app builds. Only a/b/rc test builds
(e.g. 0.4.0rc1) are published with "Set as a pre-release" ticked: their
signed apps are attached as usual, but publish.yml skips the PyPI upload.
For an a/b/rc pre-release, delete the Python row (not on PyPI).
Zenodo archives every published release, pre-releases included: check that
the new version record appears on Zenodo.
The concept DOI (10.5281/zenodo.24404763, always the latest version) is
already in CITATION.cff, the README and the docs: nothing to change per
release.
Not read by any workflow.
-->

## ⬇ Download

| Platform | Download | Notes |
|---|---|---|
| **macOS** | [Pycrograph-vVERSION-macOS.zip](https://github.com/TheBrickalista/Pycrograph/releases/download/vVERSION/Pycrograph-vVERSION-macOS.zip) | macOS 15 or later, Apple Silicon. Signed and notarized: unzip, move to Applications, open. |
| **Windows** | [Pycrograph-vVERSION-Windows.exe](https://github.com/TheBrickalista/Pycrograph/releases/download/vVERSION/Pycrograph-vVERSION-Windows.exe) | Not yet code-signed: on first run, **More info → Run anyway**. |
| **Python (any OS)** | `pip install pycrograph==VERSION` | Python 3.11 or later; also for Intel Macs (macOS 15 or later). |

Full documentation: https://pycrograph.readthedocs.io

---
