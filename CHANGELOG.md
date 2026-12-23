# Changelog

Compiled from the git history and GitHub releases. Dates are those of the
GitHub releases.

## 0.5.3 — 2026-12-24

- The status bar counts the atoms that get another number of hydrogens than
  drawn in ReShiki, such as a metal hydride or a carbon drawn on purpose
  without hydrogens. The editor cannot store such a count, so draw these
  hydrogens as atoms or set the radical. Until 0.5.2 they changed without a
  note; ordinary organic atoms were not affected.

## 0.5.2 — 2026-12-23

- **Wrong results**: sugars drawn as Haworth projections, and Fischer
  projections, lost every stereocentre without a note, so the 3D conversion
  built an arbitrary diastereomer (0.1.0–0.5.1; re-import sugars from
  ReShiki's Carbohydrates, Nucleosides and Fischer templates and redo their
  3D structures and calculations). Their stereocentres now arrive as R/S
  labels. Drawings with ordinary wedges and hashes were not affected.
- A stereocentre whose configuration cannot be read opens a warning, and a
  perspective drawing without a stored configuration is reported in the
  status bar.

## 0.5.1 — 2026-12-19

- **Wrong results**: one aromatic ring system that RDKit could not kekulize
  made every aromatic bond in the drawing single, benzene rings included
  (0.1.0–0.5.0; re-import drawings with an unusual ring next to aromatic
  rings). Each connected aromatic system is now kekulized on its own, and
  only a failing one falls back to single bonds.
- A ring with an odd electron count, such as a neutral cyclopentadienyl, gets
  the one radical electron its count implies and keeps alternating bonds.
- Knows ReShiki document format 62 (ReShiki 0.18.0); formats 42–62 add
  nothing the importer reads.

## 0.5.0 — 2026-11-28

- Knows ReShiki document format 41 (ReShiki 0.17.1).
- Atoms with more than two radical electrons (format 37) are imported
  unchanged and counted in the status-bar note.

## 0.4.0 — 2026-10-31

- Supports ReShiki document formats 30–33.

## 0.3.0 — 2026-10-19

- PySide6, for MoleditPy 5.0.0 through 5.x.
- Licensed LGPL-3.0-or-later.

## 0.2.4 — 2026-10-03

- README screenshot and badges.

## 0.2.3 — 2026-10-03

- Supports ReShiki document version 17.

## 0.2.2 — 2026-09-27

- Registry tag is Import only.

## 0.2.1 — 2026-09-26

- Reads ReShiki's pasteboard type on macOS.

## 0.2.0 — 2026-09-26

- Paste a ReShiki drawing from the clipboard with Ctrl+Alt+V.

## 0.1.1 — 2026-09-26

- Imported drawings are placed at the centre of the 2D view.

## 0.1.0 — 2026-09-26

- Open ReShiki drawings (.rsk) in the 2D editor.
