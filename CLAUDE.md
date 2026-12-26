# PieDF

Lightweight, portable desktop PDF reader with an Acrobat-style visual signature ("Fill & Sign").

## Before changing a part, read its file

This file holds only what always applies. The decisions of each part are in `docs/design/`: **read in full the file of the part you are changing before you change it**, and only that one (more than one if the change touches more parts).

| File in `docs/design/` | When |
|---|---|
| [viewer.md](docs/design/viewer.md) | `viewer.py`, `positions.py`, `search_bar.py`, `text_selection.py`, `text_copy.py`, `sidebar.py`, `external.py`: links, search, selection and copy, side panel, view rotation, hand tool, shortcuts |
| [editing.md](docs/design/editing.md) | `writer.py`, `forms.py`, `annotations.py`, `fonts.py`, `ink.py`, `document.py`: saving, form fields, text boxes and their fonts, drawing |
| [signing.md](docs/design/signing.md) | `sealing.py`, `locking.py`, `certificates*.py`, `smartcard*.py`, `signatures_panel.py`: Save and Lock, Sign Digitally, verification, read-only |
| [pages-printing.md](docs/design/pages-printing.md) | `page_ops.py`, `page_organizer.py`, `printing.py` |
| [app.md](docs/design/app.md) | `paths.py`, `data_import.py`, `piedf.spec`, `tools/build_exe.py`, `i18n.py` and `locales/`, `about_dialog.py` |
| [structure.md](docs/design/structure.md) | To find a file: one entry for each module, test and tool |

Environment, checks, building the exe, translations and releases: `docs/development.md`.

**When you make a choice the next change needs to know**, or add files, update the file of that part (and `structure.md`), not this one. Only a rule for the whole repository goes here; a new file in `docs/design/` goes in the table. `tests/check_docs.py` checks the table and the sizes.

## Decisions

- **Stack**: Python 3.12 + PySide6 (`PySide6-Essentials`, only the base modules to keep the exe small) + PyMuPDF for rendering and writing: use `import pymupdf` (the old `fitz` name is deprecated in PyMuPDF 2.0). pyHanko (MIT, with cryptography) only for digital signatures ("Save and Lock", "Sign Digitally", verification), imported only where needed.
- **Platform**: Windows only. Distributed as a portable exe built with PyInstaller (#8): no installer, no registry.
- **Signature**: the signature is visual (drawn / typed in a handwriting font / image), inserted as an image with `page.insert_image`. The two digital signatures with a certificate don't replace the visual signature: the **seal** of "Save and Lock" (#70, `docs/design/signing.md`) protects it, **Sign Digitally** (#74, same file) uses it as the appearance of the signature field and lets others sign afterwards.
- **Never rasterize pages** when saving: the rest of the PDF must stay intact.
- **License**: PieDF is AGPL-3.0 (`LICENSE`), required by PyMuPDF; the repository is public. Releases are not code-signed yet (#77). The README ("Privacy" section) states that PieDF sends no data over the network: if a new feature uses the network, update it. **README for end users**, English only (#65): no technical details (they go in `docs/development.md`) and no names of other programs; a new visible feature goes in "What it does" and, if needed, in the Shortcuts.
- **Online services**: PieDF works on its own and offline, and will keep doing so. Any integration with an online service goes **only** through a public, documented HTTP API (no service code or secrets in the app), is optional (login only if the user chooses it), doesn't move behind a login any feature PieDF already has, and must be declared in the README "Privacy" section. The app doesn't store data of other users or companies.
- **Rendering in a separate process**: PyMuPDF holds the GIL while rendering (a heavy page blocked the GUI for 2 s even from a thread), so pages are drawn in a `multiprocessing` "spawn" process. That's why `__main__.py` has the `if __name__ == "__main__"` guard and `freeze_support()`: don't remove them (PyInstaller needs them too). The render process doesn't import Qt.
- **Image processing without numpy**: only Qt + `bytes.translate` (C speed). Don't add numpy for this.
- **Document in the GUI**: the GUI opens the PDF only to read page sizes and the password, then closes it (no locked files on Windows).
- **Coordinates of placed signatures**: `Placement.rect` is in PDF points, in the page space as displayed (after /Rotate), origin top left: the same as `page.rect` in PyMuPDF and `PdfDocument.page_sizes`. Conversions to the screen are in `PdfView` (`page_at`, `to_page_point`, `page_rect_to_viewport`). Placements live in `Placements` (model without widgets, with a `QUndoStack`: "modified" = stack not clean); they are cleared when a document is opened or closed.

## Rules that always apply

- Nothing at startup loads `cryptography`, pyHanko or `pkcs11` or reads the installed fonts; pyHanko is never loaded in the GUI process. Slow work goes in a "spawn" process without Qt that exits if the GUI dies.
- Never destroy a running `QThread`: close jobs (`close()`) on `aboutToQuit` too.
- A new file is written to `<dest>.piedf-tmp` and then `os.replace`, never half written. An encrypted PDF stays encrypted with the same passwords.
- A PDF with digital signatures is never fully rewritten: only incremental revisions that keep the earlier signatures valid. A locked PDF is read-only.
- Annotations of other programs are never touched: only those with the title `/T` = `"PieDF"`.
- One `QUndoStack` for signatures, fields, text boxes and strokes ("modified" = stack not clean).
- PINs and passwords are never saved or logged.

## Workflow

One GitHub issue = one branch (`feat/<n>-<slug>`) = one PR to `main`. Never push directly to `main`.
Nothing starts automatically from new issues or comments: the maintainer chooses which issues get worked on.
Every feature has its end-to-end check in `tests/check_<area>.py`; the PR build runs all of them on Windows and is required to merge: "Build Windows" commit status green (protection of `main`, admins included). The branch doesn't need to be up to date with `main` before merging.
Code and interface texts in English, always through `tr()` / `ntr()` (#65); the Italian translation should go in `piedf/locales/it.json` in the same commit (`check_i18n.py` warns if it is missing). README in English.
