# Home

Pycrograph opens on the Home tab. It shows the version, the licence and big
buttons to the usual starting points:

| Button | Does |
|---|---|
| **New Project** | Asks for a name and creates a project with an *Unsorted* dataset. |
| **Open Project** | Goes to the {doc}`projects` tab to pick a project of the workspace. |
| **Import Images** | Registers image files in the open project (by reference, never copied), as **Import Images…** in the toolbar, then shows them in the {doc}`library`. |
| **Figures** | Goes to the {doc}`figures` editor. |
| **Import Archive…** | Verifies a `.pcarchive` and imports it as a new project (see {doc}`projects`). |
| **About / License** | Goes to the {doc}`about` tab (version, licence, citation). |

**Import Images** and **Figures** need an open project. They are greyed out
until you create or open one; their tooltip says so.

When the opt-in update check (see {doc}`preferences`) finds a new version, a
banner at the top of Home gives the version you have, the new one and how to
install it. **Release notes** opens the Releases page; **Dismiss** hides the
banner until the next check. If the startup check fails for a reason that will
not fix itself (for example a certificate problem), a grey banner says so;
**Details** shows the error. It never claims you are up to date.
