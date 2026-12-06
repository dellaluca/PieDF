"""Interface language check (#65).

    set QT_QPA_PLATFORM=offscreen
    python tests/check_i18n.py

Static part: the texts passed to `tr` / `ntr` / `N_` in `piedf/` that are translated in
`piedf/locales/*.json` have the same placeholders (a missing one is only a warning: it stays
English), the dictionaries have no unused entries, and no
Italian text is left in the source outside the dictionaries. Runtime part: language choice
(environment, `settings.ini`, system), English fallback, plurals, and the main window started in
English and in Italian (one process each: the language is fixed per process), View › Language.
"""
import ast
import json
import os
import re
import shutil
import string
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

S = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else Path(__file__).parent / "out"
LOCALES = ROOT / "piedf" / "locales"
# Italian that is data, not interface: names in certificates, files and folders of the user data.
NOT_UI = {"PieDF – sigillo personale"}
ITALIAN = re.compile(r"[àèéìòù«»]|\b(il|della|delle|degli|non|questo|questa|sono|per|che|una|nessun[ao]?)\b",
                     re.IGNORECASE)

results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(("OK  " if ok else "FAIL"), name, info, flush=True)


def placeholders(text: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(text) if f is not None}


def source_texts():
    """(file, line, function, texts) of every tr/ntr/N_ call, and the other string constants."""
    calls, others = [], []
    for path in sorted((ROOT / "piedf").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and node.body \
                    and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                skip.add(id(node.body[0].value))  # docstring
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("tr", "ntr", "N_"):
                n = 2 if node.func.id == "ntr" else 1
                args = node.args[:n]
                for a in node.args:
                    for c in ast.walk(a):
                        skip.add(id(c))
                if all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in args):
                    calls.append((path.name, node.lineno, node.func.id, [a.value for a in args]))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                others.append((path.name, node.lineno, node.value))
    return calls, others


def static_checks():
    calls, others = source_texts()
    check("tr/ntr calls found", len(calls) > 400, f"{len(calls)}")
    keys = {}
    for file, line, func, texts in calls:
        keys.setdefault(texts[0], (file, line, func, texts))

    for path in sorted(LOCALES.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        check(f"{path.name}: language name", isinstance(data.get("_language"), str))
        missing, wrong = [], []
        for key, (file, line, func, texts) in keys.items():
            if key not in data:
                missing.append(f"{file}:{line} {key!r}")
                continue
            value = data[key]
            if func == "ntr":
                if not (isinstance(value, list) and value and all(isinstance(v, str) for v in value)):
                    wrong.append(f"{key!r}: plural entry must be a list")
                    continue
                expected = placeholders(texts[0]) | placeholders(texts[1])
                forms = value
            else:
                if not isinstance(value, str):
                    wrong.append(f"{key!r}: must be a string")
                    continue
                expected = placeholders(key)
                forms = [value]
            for form in forms:
                if placeholders(form) != expected:
                    wrong.append(f"{key!r} → {form!r}: placeholders {sorted(placeholders(form))} ≠ {sorted(expected)}")
        unused = sorted(k for k in data if k != "_language" and k not in keys)
        # A missing text is only a warning: the interface shows the English text (Della, 2026-12-06:
        # languages don't have to be 100% complete). Wrong placeholders and unused entries stay errors.
        if missing:
            print("WARN", f"{path.name}: {len(missing)} texts not translated (shown in English)",
                  "; ".join(missing[:10]), flush=True)
        check(f"{path.name}: placeholders and plurals", not wrong, "; ".join(wrong[:10]))
        check(f"{path.name}: no unused entries", not unused, "; ".join(map(repr, unused[:10])))

    leftovers = [f"{file}:{line} {text[:60]!r}" for file, line, text in others
                 if text not in NOT_UI and ITALIAN.search(text)]
    check("no Italian text in the source outside the dictionaries", not leftovers, "; ".join(leftovers[:10]))
    italian_keys = [k for k in keys if ITALIAN.search(k)]
    check("source texts are English", not italian_keys, "; ".join(map(repr, italian_keys[:10])))


def runtime_checks():
    from piedf import i18n

    saved = os.environ.pop(i18n.ENV, None)
    try:
        check("available languages", i18n.available().get("en") == "English" and i18n.available().get("it") == "Italiano",
              str(i18n.available()))
        os.environ["LANG"] = "it_IT.UTF-8"
        if sys.platform != "win32":
            check("system language from the environment", i18n.system_language() == "it", i18n.system_language())
            check("auto: Italian system → Italian", i18n.resolve(i18n.AUTO) == "it")
            os.environ["LANG"] = "de_DE.UTF-8"
            check("auto: other systems → English", i18n.resolve(i18n.AUTO) == "en")
        check("explicit choice wins over the system", i18n.resolve("it") == "it" and i18n.resolve("en") == "en")
        check("unknown choice → system/English", i18n.resolve("xx") in ("en", i18n.system_language()))
        os.environ[i18n.ENV] = "en"
        check("environment wins over the choice", i18n.resolve("it") == "en")
    finally:
        if saved is None:
            os.environ.pop(i18n.ENV, None)
        else:
            os.environ[i18n.ENV] = saved

    i18n.set_language("it")
    check("tr: Italian", i18n.tr("Save") == "Salva")
    check("tr: placeholders", i18n.tr("Saved in {name}", name="a.pdf") == "Salvato in a.pdf")
    check("tr: missing text stays English", i18n.tr("Not a real text {x}", x=1) == "Not a real text 1")
    check("ntr: Italian plurals",
          (i18n.ntr("{n} page", "{n} pages", 1), i18n.ntr("{n} page", "{n} pages", 3)) == ("1 pagina", "3 pagine"))
    check("language exported to child processes", os.environ.get(i18n.ENV) == "it")
    i18n.set_language("en")
    check("tr: English", i18n.tr("Save") == "Save" and i18n.ntr("{n} page", "{n} pages", 2) == "2 pages")
    i18n.set_language("it")


def window_texts(lang: str, data: Path) -> dict:
    env = dict(os.environ, PIEDF_LANG=lang, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    out = subprocess.run([sys.executable, __file__, "--window", str(data)], env=env, cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    if out.returncode:
        print(out.stdout, out.stderr)
        return {}
    return json.loads(out.stdout.strip().splitlines()[-1])


def window_main(data: Path) -> int:
    """Child process: opens the main window and prints its texts as JSON."""
    import piedf.paths as paths
    paths.data_dir = lambda: data
    os.environ["PIEDF_NO_DATA_IMPORT"] = "1"
    from PySide6.QtWidgets import QApplication

    from piedf.main_window import MainWindow
    app = QApplication(["t"])
    w = MainWindow()
    w.show()
    app.processEvents()
    menus = [a.text() for a in w.menuBar().actions()]
    languages = [(a.text(), a.data(), a.isChecked()) for a in w.language_menu.actions() if not a.isSeparator()]
    chosen = next(a for a in w.language_menu.actions() if a.data() == "it" and not a.isSeparator())
    chosen.trigger()
    app.processEvents()
    print(json.dumps({"menus": menus, "languages": languages, "status": w.statusBar().currentMessage(),
                      "title": w.windowTitle(), "save": w.act_save.text()}))
    w._settings.sync()
    w.close()
    return 0


def window_checks():
    base = S / "data_i18n"
    shutil.rmtree(base, ignore_errors=True)
    en_data, it_data = base / "en", base / "it"
    en_data.mkdir(parents=True)
    it_data.mkdir(parents=True)

    en = window_texts("en", en_data)
    check("English window: menus", en.get("menus") == ["&File", "&Edit", "&View", "&Pages", "&Tools", "&Help"],
          str(en.get("menus")))
    check("English window: Save", en.get("save") == "&Save", en.get("save", ""))
    languages = en.get("languages", [])
    check("View › Language: automatic + languages", [code for _, code, _ in languages] == ["auto", "en", "it"],
          str(languages))
    check("View › Language: automatic checked by default", bool(languages) and languages[0][2])
    check("View › Language: language names", [name for name, _, _ in languages[1:]] == ["English", "Italiano"])
    check("language change applies at the next start", "next time" in en.get("status", ""), en.get("status", ""))
    ini = (en_data / "settings.ini").read_text(encoding="utf-8") if (en_data / "settings.ini").exists() else ""
    check("choice saved in settings.ini", re.search(r"^\[ui\]\s*\nlanguage=it", ini, re.M) is not None, ini)

    it = window_texts("it", it_data)
    check("Italian window: menus",
          it.get("menus") == ["&File", "&Modifica", "&Visualizza", "&Pagine", "&Strumenti", "&Aiuto"], str(it.get("menus")))
    check("Italian window: Salva", it.get("save") == "&Salva", it.get("save", ""))

    # Without PIEDF_LANG the saved choice decides: the English data folder now says "it".
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8", LANG="en_US.UTF-8")
    env.pop("PIEDF_LANG", None)
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import piedf.paths as p; from pathlib import Path; "
            f"p.data_dir = lambda: Path({str(en_data)!r}); from piedf import i18n; print(i18n.language())")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    check("saved choice used at the next start", out.stdout.strip() == "it", out.stdout + out.stderr)


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "--window":
        return window_main(Path(sys.argv[2]))
    static_checks()
    runtime_checks()
    window_checks()
    ok = sum(results)
    print(f"\n{ok}/{len(results)} OK")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
