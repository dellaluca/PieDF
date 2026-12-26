# Development

Technical notes for whoever works on PieDF's code. The design decisions are in [CLAUDE.md](../CLAUDE.md) (what always applies) and [docs/design/](design/) (one file for each part).

## Environment

You need Python 3.12, on Windows.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m piedf            # empty window
python -m piedf file.pdf   # opens a file directly
```

## Automated checks

The end-to-end checks are in `tests/check_<area>.py` and run on generated test PDFs (simple, 350 pages, encrypted, scanned, damaged…):

```bash
python tests/run_all.py                # generates the PDFs and runs all of them
python tests/run_all.py pages forms    # only check_pages.py and check_forms.py
```

Every PR runs them on Windows in the "Build" workflow.

`check_lock.py` ("Save and Lock", #70) never uses the real timestamping service: it starts a fake one on `127.0.0.1` with pyHanko's test TSAs. Outside Windows `piedf/sealing.py` has no DPAPI and protects the seal key with a local key (same behaviour, no real protection): it is only for development and checks.

`check_multi_sign.py` ("Sign Digitally", #74) uses two temporary data folders, "Anna" and "Bruno", each with its own personal seal. To test the refusal of a change that isn't allowed it sets the environment variable `PIEDF_TEST_MODIFICA_VIETATA` (`piedf.sealing.TEST_FORBIDDEN_ENV`), which the signing process inherits. How the signatures look in other PDF readers is tested by hand.

`check_smartcard.py` (smart cards and tokens, #76) simulates the card with **SoftHSM 2**, a software PKCS#11 token: on Windows install [SoftHSM2-for-Windows](https://github.com/disig/SoftHSM2-for-Windows) in `C:\SoftHSM2` (the "Build" workflow does it), elsewhere the `softhsm2` package; `PIEDF_SOFTHSM_LIB` and `PIEDF_SOFTHSM_UTIL` override the paths. Without SoftHSM the check is skipped. It creates a fresh token in `tests/out/smartcard/` with a qualified certificate (key with `CKA_ALWAYS_AUTHENTICATE`), one shaped like the CIE's and an expired one. Real cards (CIE, signature tokens) are tested by hand: see "Testing with a real smart card" below.

### Testing with a real smart card

1. Install the card's program (middleware): for the CIE the "CIE ID" software of the Ministry of the Interior, for signature tokens the vendor's driver. Connect the reader and insert the card.
2. CIE only: pair the card once in CIE ID with the full 8-digit PIN.
3. In PieDF open a PDF, place a signature, File › Sign Digitally…, choose **Smart card or USB token…** in "Sign with:", pick the certificate and type the PIN.
4. If the card isn't listed, "Add Library…" lets you choose the PKCS#11 DLL of the middleware (for the CIE `C:\Windows\System32\ciepki.dll`).
5. Check the result in the Signatures tab and in another PDF reader.

## Translations

Code and interface texts are in English. Every text shown to the user goes through `tr()` (or `ntr()` for plurals) from `piedf/i18n.py`:

```python
from piedf.i18n import ntr, tr

QMessageBox.warning(self, tr("Save Failed"), tr("Unable to write “{name}”.", name=path.name))
label.setText(ntr("{n} page", "{n} pages", count))
```

Translations live in `piedf/locales/<code>.json`, one per language: English text → translated text, with the same `{placeholders}`; plurals are a list (`["{n} pagina", "{n} pagine"]`). `"_language"` is the language's name in the language itself, shown in View › Language. To add a language, copy `it.json` under another code (`de.json`, `fr.json`…) and translate the values: a missing text stays in English.

The language is chosen in View › Language (it applies after a restart); "Automatic" uses the Windows one. To try a language without touching the settings: `set PIEDF_LANG=en` before `python -m piedf`. The checks run in Italian (`PIEDF_LANG=it`), and `tests/check_i18n.py` checks that every text has its Italian translation.

## Building the exe

Every PR builds and tests the exe in the "Build" check (without uploading the zip). By hand:

```bash
pip install -r requirements.txt -r requirements-build.txt
python tools/build_exe.py             # dist\PieDF\PieDF.exe and dist\PieDF-<version>-win64.zip
python tools/build_exe.py --onefile   # dist\PieDF.exe, a single file (only for comparison)
python tests/run_all.py exe           # starts the exe and checks processes, portable data, shutdown, seal
```

`check_exe.py` tests the seal inside the exe with a hidden option, without a window: `PieDF.exe --piedf-sigilla <pdf> <destination> <seal folder> <name>` (exit code 0 on success, otherwise the error in `<destination>.errore.txt`). In the same way `PieDF.exe --piedf-verifica <pdf> <seal folder> <output.txt>` writes the text of the seal bar (#71) to `<output.txt>`. In `check_lock.py` the seal verification is slowed down on purpose with `piedf.locking.CHECK_DELAY` (seconds).

The folder version (onedir) is distributed inside the zip: onefile unpacks itself into a temporary folder at every start, so it starts more slowly. The build options (excluded Qt modules, icon, version information) are in `piedf.spec`.

## README screenshots

The images in `docs/img/` are generated by `python tools/screenshots.py`, on the test PDFs of `tests/make_test_pdfs.py`. Regenerate them when the interface changes visibly.

## Logo and icon

The logo is `piedf/assets/piedf.svg`. The window and exe icon (`piedf/assets/piedf.ico`, 10 sizes from 16 to 256 px) is regenerated with `python tools/make_icon.py` every time the logo changes.

## Publishing a version

1. Update `__version__` in `piedf/__init__.py` with a PR and merge it.
2. Create and push the matching tag:
   ```bash
   git tag v0.1.0
   git push origin v0.1.0
   ```
3. The "Release" workflow builds the exe on Windows, tests it and creates the Release with the notes and the source code. The built zip is **not** attached to the public Release: it goes to a **draft** release `v<version>-zip`, which only the repository's collaborators can see (don't publish it). No artifacts: anyone can download them in a public repository. If the tag doesn't match `__version__` it stops with an error.
