"""Controllo end-to-end di «Firma digitalmente» (#74): più persone firmano lo stesso PDF.

    python tests/make_test_pdfs.py
    set QT_QPA_PLATFORM=offscreen
    python tests/check_multi_sign.py

Due cartelle dati temporanee, «Anna» e «Bruno», ognuna con il suo sigillo personale: la stessa
finestra cambia cartella dati tra una firma e l'altra. Le firme si controllano con
`sealing.verify` (pyHanko, analisi delle differenze tra le revisioni) senza radici di fiducia.
"""
import glob
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# The checks look for the Italian interface texts (#65): fixed language, inherited by the
# child processes and by the exe.
os.environ.setdefault("PIEDF_LANG", "it")

S = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "out"
PDFS = S / "pdfs"
MAX_GAP = 0.15  # s, criterio di #47: la GUI non resta mai ferma di più


def main():
    import pymupdf
    from PySide6.QtCore import QRectF, Qt, QTimer
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

    import piedf.paths as paths
    root = S / "firma_multipla"
    shutil.rmtree(root, ignore_errors=True)
    anna_data, bruno_data, work = root / "dati_anna", root / "dati_bruno", root / "lavoro"
    for d in (anna_data, bruno_data, work):
        d.mkdir(parents=True)
    current = [anna_data]
    paths.data_dir = lambda: current[0]

    import piedf.main_window as main_window
    from piedf import sealing
    from piedf.locking import SealNameDialog, SignDialog
    from piedf.main_window import MainWindow
    from piedf.placements import Placement
    from piedf.signatures import Kind
    from piedf.writer import save_with_signatures

    app = QApplication(["t"])
    results = []

    def check(name, ok, info=""):
        results.append(bool(ok))
        print(("OK  " if ok else "FAIL"), name, info, flush=True)

    def pump(sec=0.05):
        t = time.perf_counter()
        while time.perf_counter() - t < sec:
            app.processEvents(); time.sleep(0.01)

    # --- Dialog finti ---
    save_answers, save_asked = [], []

    def fake_save(parent, title, proposed, *a, **k):
        save_asked.append(proposed)
        return (save_answers.pop(0) if save_answers else ""), ""
    QFileDialog.getSaveFileName = staticmethod(fake_save)
    Button = QMessageBox.StandardButton
    box_answers, boxes = [], []

    def fake_exec(box):
        boxes.append((box.text(), sorted(b.text() for b in box.buttons())))
        return box_answers.pop(0) if box_answers else Button.Cancel
    QMessageBox.exec = fake_exec
    errors, warnings, infos = [], [], []
    QMessageBox.critical = staticmethod(lambda parent, title, text, *a: errors.append(text))
    QMessageBox.warning = staticmethod(lambda parent, title, text, *a: warnings.append(text))
    QMessageBox.information = staticmethod(lambda parent, title, text, *a: infos.append(text))

    sign_answers, sign_shown = [], []  # risposte: (accetta, certificazione)

    def fake_sign_exec(dlg):
        sign_shown.append({
            "title": dlg.windowTitle(), "certify": dlg.certify_box.isVisibleTo(dlg),
            "certify_on": dlg.certify_box.isChecked(), "timestamp": dlg.timestamp(),
            "texts": [label.text() for label in dlg.findChildren(main_window.QLabel)],
        })
        accept, certify = sign_answers.pop(0) if sign_answers else (False, False)
        dlg.certify_box.setChecked(certify)
        dlg.timestamp_box.setChecked(False)
        return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected
    SignDialog.exec = fake_sign_exec
    name_answers = []

    def fake_name_exec(dlg):
        answer = name_answers.pop(0) if name_answers else None
        if answer is None:
            return QDialog.DialogCode.Rejected
        dlg.edit.setText(answer)
        return QDialog.DialogCode.Accepted
    SealNameDialog.exec = fake_name_exec

    w = MainWindow(); w.resize(1000, 800); w.show()
    pump(0.2)
    v = w.view

    img = QImage(600, 200, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img); p.setPen(QPen(QColor("#1a237e"), 14)); p.drawLine(10, 180, 590, 20); p.drawLine(10, 20, 120, 190); p.end()
    sig = w.signatures.add(img, Kind.SIGNATURE)

    gaps = []

    def wait_job(timeout=60):
        """Aspetta la fine della firma misurando le pause della GUI."""
        last = [time.perf_counter()]
        worst = [0.0]

        def tick():
            now = time.perf_counter()
            worst[0] = max(worst[0], now - last[0])
            last[0] = now
        timer = QTimer(); timer.setInterval(10); timer.timeout.connect(tick); timer.start()
        t = time.perf_counter()
        while w._seal_job is not None and time.perf_counter() - t < timeout:
            app.processEvents(); time.sleep(0.005)
        timer.stop()
        pump(0.1)
        gaps.append(worst[0])
        return w._seal_job is None

    def wait_check(timeout=60):
        t = time.perf_counter()
        while w._seal_check is not None and time.perf_counter() - t < timeout:
            app.processEvents(); time.sleep(0.005)
        pump(0.05)

    def sign(dest, accept=(True, False), names=(), boxes_=()):
        save_answers[:] = [str(dest)] if dest else []
        sign_answers[:] = [accept]
        name_answers[:] = list(names)
        box_answers[:] = list(boxes_)
        started = w.sign_digitally()
        done = wait_job() if started else True
        while w._seal_job is not None:
            done = wait_job()
        return started, done

    def place(page, rect):
        x0, y0, x1, y1 = rect
        placement = Placement(page, QRectF(x0, y0, x1 - x0, y1 - y0), sig.path, Kind.SIGNATURE)
        w.placements.add(placement)
        return placement

    def field(name):
        return [f for f in w.forms.fields if f.name == name][0]

    def states(path, password=None):
        return [(i.field, i.state, i.docmdp) for i in sealing.verify(str(path), password, roots=[])[1] or []]

    def infos_of(path):
        return sealing.verify(str(path), None, roots=[])[1] or []

    def values(path):
        doc = pymupdf.open(path)
        out = {wd.field_name: wd.field_value for page in doc for wd in page.widgets()}
        doc.close()
        return out

    def dark_pixels(path, page, rect):
        doc = pymupdf.open(path)
        pix = doc[page].get_pixmap(dpi=72, clip=pymupdf.Rect(rect))
        doc.close()
        samples = pix.samples
        return sum(1 for i in range(0, len(samples), pix.n) if samples[i] < 100)

    def no_leftovers(directory):
        return not list(Path(directory).glob(f"*{sealing.TMP_SUFFIX}"))

    temps_before = set(glob.glob(os.path.join(tempfile.gettempdir(), "piedf-firma-*")))
    temps_before |= set(glob.glob(os.path.join(tempfile.gettempdir(), "piedf-aspetto-*")))

    menu = [a.text() for a in w.menuBar().actions()[0].menu().actions()]
    check("0. menu File: «Firma digitalmente…» subito dopo «Salva e blocca…»",
          menu.index("&Firma digitalmente…") == menu.index("Salva e &blocca…") + 1, str(menu))
    check("0. disattivo senza documento", not w.act_sign_digital.isEnabled())

    # === 1. Anna firma un PDF con un campo compilato e una firma visiva ===
    src = work / "modulo.pdf"
    shutil.copy(PDFS / "modulo.pdf", src)
    w.open_file(str(src))
    pump(0.3)
    check("1. attivo con un documento senza firme", w.act_sign_digital.isEnabled() and not w._signing)
    doc = pymupdf.open(src)
    images_before = len(doc[0].get_images())
    doc.close()
    w.forms.set_value(field("Nome"), "Anna Rossi")
    anna_rect = (300, 600, 450, 650)
    place(0, anna_rect)
    pump(0.1)
    anna = work / "modulo_firmato.pdf"
    started, done = sign(anna, names=["Anna"])
    check("1. la firma parte e finisce", started and done and not errors, str(errors))
    check("1. dialog «Firma digitalmente» con la casella della certificazione spenta",
          sign_shown and sign_shown[-1]["title"] == "Firma digitalmente" and sign_shown[-1]["certify"]
          and not sign_shown[-1]["certify_on"], str(sign_shown[-1:]))
    check("1. testo del dialog", sign_shown and any(t.startswith("Il PDF verrà salvato con la tua firma digitale. "
                                                                  "Altre persone potranno aggiungere") for t in sign_shown[-1]["texts"]))
    check("1. proposta <nome>_firmato.pdf", save_asked and Path(save_asked[-1]).name == "modulo_firmato.pdf", str(save_asked))
    check("1. la GUI non resta ferma più di 150 ms", gaps and gaps[-1] < MAX_GAP, f"{gaps[-1] * 1000:.0f} ms")
    check("1. riaperto il file firmato, senza modifiche, in modalità firma",
          w._path == str(anna) and not w.modified and w._signing, w._path)
    check("1. barra di stato «Firmato digitalmente in …»",
          w.statusBar().currentMessage() == "Firmato digitalmente in modulo_firmato.pdf", w.statusBar().currentMessage())
    check("1. nessun temporaneo accanto alla destinazione", no_leftovers(work))
    found = infos_of(anna)
    check("1. pyHanko: una firma di approvazione integra",
          [(i.state, i.docmdp) for i in found] == [(sealing.INTACT, None)], str(states(anna)))
    check("1. firmata con il sigillo di Anna", found and found[0].signer == "Anna", found[0].signer if found else "")
    check("1. il campo firma ha il rettangolo della firma piazzata",
          found and found[0].page == 0 and found[0].rect is not None
          and all(abs(a - b) < 0.5 for a, b in zip(found[0].rect, anna_rect)), str(found[0].rect if found else None))
    check("1. l'aspetto del campo contiene la firma (pixel scuri nel render)",
          dark_pixels(anna, 0, anna_rect) > 200, str(dark_pixels(anna, 0, anna_rect)))
    doc = pymupdf.open(anna)
    check("1. nessuna immagine aggiunta alla pagina", len(doc[0].get_images()) == images_before,
          f"{images_before} → {len(doc[0].get_images())}")
    check("1. la pagina resta testo", "Modulo di prova" in doc[0].get_text())
    doc.close()
    check("1. il campo compilato è nel file", values(anna).get("Nome") == "Anna Rossi", str(values(anna).get("Nome")))
    check("1. la barra dice che il documento ha già una firma digitale",
          w.seal_label.text() == main_window.SIGNING_TEXT.format("1 firma digitale") and w.seal_bar.isVisible(),
          w.seal_label.text())

    # === 2. Bruno apre il file di Anna, compila un altro campo e firma ===
    current[0] = bruno_data
    w.open_file(str(anna))
    pump(0.2)
    wait_check()
    blocked = [w.act_save, w.act_lock, w.act_text, w.act_date, w.act_draw, w.act_organize, w.act_rotate_left,
               w.act_rotate_right, w.act_merge]
    check("2. modalità firma: Salva, Salva e blocca, Testo/Data, Disegna, Organizza, Ruota pagina disattivati",
          w._signing and not any(a.isEnabled() for a in blocked), str([a.text() for a in blocked if a.isEnabled()]))
    check("2. tooltip «Il documento ha firme digitali: questa modifica le renderebbe non valide»",
          all(a.toolTip() == main_window.SIGNED_TIP for a in blocked), w.act_text.toolTip())
    check("2. attivi: Firma digitalmente, Inserisci firma, Salva con nome, Stampa",
          w.act_sign_digital.isEnabled() and w._insert_sign_menu.menuAction().isEnabled()
          and w.act_save_as.isEnabled() and w.act_print.isEnabled())
    v.start_text_tool()
    v.start_draw_tool("pen")
    check("2. Testo e Disegna non partono", not v.text_tool and v.draw_tool is None)
    check("2. non in sola lettura: i campi si compilano", not v.read_only and not w._locked)
    w.forms.set_value(field("CAP"), "20100")
    bruno_rect = (300, 680, 450, 730)
    place(0, bruno_rect)
    pump(0.1)
    check("2. con modifiche Salva resta disattivato", w.modified and not w.act_save.isEnabled())
    sign_shown.clear()
    bruno = work / "modulo_firmato_bruno.pdf"
    started, done = sign(bruno, names=["Bruno"])
    check("2. la firma di Bruno parte e finisce", started and done and not errors, str(errors))
    check("2. su un PDF già firmato niente casella della certificazione",
          sign_shown and not sign_shown[-1]["certify"], str(sign_shown[-1:]))
    check("2. due firme: Anna «integra, con modifiche ammesse dopo», Bruno integra",
          [(i.state, i.signer) for i in infos_of(bruno)] == [(sealing.ALLOWED, "Anna"), (sealing.INTACT, "Bruno")],
          str(states(bruno)))
    check("2. i due campi compilati sono nel file",
          values(bruno).get("Nome") == "Anna Rossi" and values(bruno).get("CAP") == "20100", str(values(bruno)))
    check("2. la firma visibile di Bruno è nel suo rettangolo",
          dark_pixels(bruno, 0, bruno_rect) > 200 and dark_pixels(bruno, 0, anna_rect) > 200)
    with open(anna, "rb") as f_a, open(bruno, "rb") as f_b:
        a_bytes, b_bytes = f_a.read(), f_b.read()
    check("2. il file di Anna resta all'inizio del file di Bruno (solo revisioni incrementali)",
          b_bytes.startswith(a_bytes))
    wait_check()
    check("2. scheda Firme: due firme, la prima «Integra, con modifiche ammesse dopo»",
          [s.state for s in w._signatures] == [sealing.ALLOWED, sealing.INTACT], str([s.state for s in w._signatures]))
    check("2. la barra dice «Questo documento ha già 2 firme digitali…»",
          w.seal_label.text() == main_window.SIGNING_TEXT.format("2 firme digitali"), w.seal_label.text())

    # Domanda Salva/Scarta in modalità firma: «Salva» porta a Firma digitalmente.
    w.open_file(str(anna))
    pump(0.2)
    w.forms.set_value(field("CAP"), "00100")
    place(0, bruno_rect)
    from_discard = work / "da_salva_scarta.pdf"
    save_answers[:] = [str(from_discard)]
    sign_answers[:] = [(True, False)]
    box_answers[:] = [Button.Save]
    boxes.clear()
    closed = w.close_document()
    pump(0.1)
    check("2. chiudendo con modifiche, «Salva» firma digitalmente e poi chiude",
          closed and w._path is None and from_discard.exists() and boxes and "Salva" in boxes[0][1], str(boxes[:1]))
    check("2. il file è firmato da Anna e Bruno",
          [(i.state, i.signer) for i in infos_of(from_discard)] == [(sealing.ALLOWED, "Anna"), (sealing.INTACT, "Bruno")]
          if from_discard.exists() else False, str(states(from_discard)) if from_discard.exists() else "")

    # Salva con nome nella modalità firma: copia identica.
    w.open_file(str(bruno))
    pump(0.2)
    copy = work / "copia.pdf"
    save_answers[:] = [str(copy)]
    w.save_as()
    check("2. Salva con nome in modalità firma: copia identica, proposta <nome>_copia.pdf",
          copy.exists() and copy.read_bytes() == bruno.read_bytes() and Path(save_asked[-1]).name == "modulo_firmato_bruno_copia.pdf",
          str(save_asked[-1:]))

    # === 3. Certificazione con permesso 2: Bruno firma dopo e restano integre ===
    current[0] = anna_data
    src3 = work / "modulo3.pdf"
    shutil.copy(PDFS / "modulo.pdf", src3)
    w.open_file(str(src3))
    pump(0.2)
    place(0, anna_rect)
    cert3 = work / "modulo3_certificato.pdf"
    started, done = sign(cert3, accept=(True, True))
    found = infos_of(cert3)
    check("3. con «Permetti dopo di me solo altre firme…» è una certificazione con permesso 2",
          started and done and [(i.state, i.docmdp) for i in found] == [(sealing.INTACT, 2)], str(states(cert3)))
    check("3. non è bloccato: modalità firma", w._path == str(cert3) and not w._locked and w._signing)
    current[0] = bruno_data
    w.open_file(str(cert3))
    pump(0.2)
    w.forms.set_value(field("Nome"), "Bruno Verdi")
    place(0, bruno_rect)
    cert3b = work / "modulo3_bruno.pdf"
    started, done = sign(cert3b)
    check("3. Bruno firma dopo: entrambe integre (Anna con modifiche ammesse)",
          started and done and [(i.state, i.docmdp) for i in infos_of(cert3b)] == [(sealing.ALLOWED, 2), (sealing.INTACT, None)],
          str(states(cert3b)))

    # === 4. Una modifica del contenuto dopo la firma di Anna ===
    changed = work / "modificato.pdf"
    shutil.copy(anna, changed)
    doc = pymupdf.open(changed)
    doc[0].insert_text((72, 780), "Testo aggiunto dopo la firma")
    doc.save(changed, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    doc.close()
    check("4. testo aggiunto alla pagina: la firma di Anna risulta «modificata dopo»",
          [i.state for i in infos_of(changed)] == [sealing.MODIFIED], str(states(changed)))
    w.open_file(str(changed))
    wait_check()
    panel = w.sidebar.signatures
    texts = [label.text() for label in panel.findChildren(main_window.QLabel)]
    check("4. scheda Firme: «Modificato dopo la firma»",
          [s.state for s in w._signatures] == [sealing.MODIFIED] and any("Modificato dopo la firma" in t for t in texts),
          str([s.state for s in w._signatures]))

    # === 5. Pagine ruotate: la firma appare dove e come era piazzata ===
    ruotate = PDFS / "ruotate.pdf"
    doc = pymupdf.open(ruotate)
    rotations = [page.rotation for page in doc]
    doc.close()
    rect = (50, 80, 230, 140)
    for index, rotation in enumerate(rotations):
        out = work / f"ruotata_{rotation}.pdf"
        reference = work / f"ruotata_{rotation}_riferimento.pdf"
        save_with_signatures(str(ruotate), None, [Placement(index, QRectF(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]),
                                                            sig.path, Kind.SIGNATURE)], str(reference))
        sealing.sign(str(ruotate), None, str(out), anna_data / sealing.SEAL_DIR,
                     appearance=sealing.Appearance(sig.path.read_bytes(), index, rect))
        a = pymupdf.open(out)[index].get_pixmap(dpi=72, clip=pymupdf.Rect(rect))
        b = pymupdf.open(reference)[index].get_pixmap(dpi=72, clip=pymupdf.Rect(rect))
        diff = sum(abs(x - y) for x, y in zip(a.samples, b.samples)) / max(1, len(a.samples))
        found = infos_of(out)
        check(f"5. pagina a {rotation}°: firma nel punto e con l'orientamento della firma piazzata",
              diff < 2 and dark_pixels(out, index, rect) > 200 and found and found[0].page == index
              and all(abs(x - y) < 0.5 for x, y in zip(found[0].rect, rect)),
              f"differenza media {diff:.2f}, rettangolo {found[0].rect if found else None}")

    # === 6. Rifiuto: una modifica non ammessa ===
    errors.clear()
    os.environ[sealing.TEST_FORBIDDEN_ENV] = "1"
    w.open_file(str(anna))
    pump(0.2)
    place(0, bruno_rect)
    refused = work / "rifiutato.pdf"
    started, done = sign(refused)
    del os.environ[sealing.TEST_FORBIDDEN_ENV]
    check("6. messaggio «Questa modifica renderebbe non valide le firme già presenti»",
          errors == [sealing.BREAKS_SIGNATURES], str(errors))
    check("6. nessun file scritto, documento aperto invariato",
          not refused.exists() and no_leftovers(work) and w._path == str(anna) and w.modified)
    errors.clear()

    # === 7. Un PDF bloccato (DocMDP 1) resta in sola lettura ===
    locked = work / "bloccato.pdf"
    sealing.seal(str(PDFS / "semplice.pdf"), None, str(locked), anna_data / sealing.SEAL_DIR)
    box_answers[:] = [Button.Discard]
    w.open_file(str(locked))
    pump(0.2)
    sign_shown.clear()
    check("7. PDF bloccato: Firma digitalmente disattivato con «Il documento è bloccato»",
          w._locked and not w.act_sign_digital.isEnabled() and w.act_sign_digital.toolTip() == sealing.LOCKED_TIP
          and not w.sign_digitally() and not sign_shown)
    try:
        sealing.sign(str(locked), None, str(work / "mai.pdf"), anna_data / sealing.SEAL_DIR)
        refused_locked = False
    except sealing.SealError as e:
        refused_locked = str(e) == sealing.LOCKED_DOCUMENT
    check("7. sealing.sign rifiuta un PDF bloccato", refused_locked and not (work / "mai.pdf").exists())

    # === Firma visibile: domanda senza firme piazzate, scelta con più firme ===
    current[0] = anna_data
    plain = work / "semplice.pdf"
    shutil.copy(PDFS / "semplice.pdf", plain)
    w.open_file(str(plain))
    pump(0.2)
    boxes.clear(); sign_shown.clear()
    started, _ = sign(work / "mai2.pdf", boxes_=[Button.Cancel])
    check("senza firme piazzate: domanda con [Piazza la firma] [Firma senza firma visibile] [Annulla]",
          not started and boxes and boxes[0][0] == main_window.ASK_VISIBLE
          and boxes[0][1] == ["Annulla", "Firma senza firma visibile", "Piazza la firma"] and not sign_shown, str(boxes[:1]))
    boxes.clear()
    started, _ = sign(work / "mai2.pdf", boxes_=[Button.Yes])
    check("«Piazza la firma» avvia il posizionamento della firma", not started and v.placing and not sign_shown)
    v.cancel_placing()
    invisible = work / "invisibile.pdf"
    started, done = sign(invisible, boxes_=[Button.No])
    found = infos_of(invisible)
    check("«Firma senza firma visibile»: firma integra e invisibile",
          started and done and [(i.state, i.page, i.rect) for i in found] == [(sealing.INTACT, -1, None)], str(states(invisible)))
    w.open_file(str(plain))
    pump(0.2)
    place(0, (100, 100, 250, 150))
    place(0, (100, 300, 250, 350))
    w.placements.select(None)
    infos.clear(); sign_shown.clear()
    started, _ = sign(work / "mai3.pdf")
    check("più firme piazzate e nessuna selezionata: «Seleziona la firma visiva…»",
          not started and infos == [main_window.CHOOSE_VISIBLE] and not sign_shown, str(infos))
    chosen = w.placements.items[1]
    w.placements.select(chosen)
    several = work / "due_firme_visive.pdf"
    started, done = sign(several)
    found = infos_of(several)
    doc = pymupdf.open(several)
    page_images = len(doc[0].get_images())
    doc.close()
    check("con più firme su un PDF non firmato: la selezionata nel campo, le altre nella pagina",
          started and done and found and found[0].rect is not None and abs(found[0].rect[1] - 300) < 0.5
          and page_images == 1 and dark_pixels(several, 0, (100, 100, 250, 150)) > 200, f"{found[0].rect if found else None} {page_images}")
    w.open_file(str(several))
    pump(0.2)
    place(0, (100, 500, 250, 550))
    place(0, (300, 500, 450, 550))
    sign_shown.clear()
    sign(work / "mai4.pdf", accept=(False, False))
    check("su un PDF firmato con più firme piazzate il dialog avvisa che le altre non si salvano",
          sign_shown and any(t == "Le altre firme visive piazzate non verranno salvate." for t in sign_shown[-1]["texts"]),
          str(sign_shown[-1:]))
    box_answers[:] = [Button.Discard]
    w.close_document()

    # === PDF cifrato: la cifratura resta, la seconda firma si aggiunge ===
    enc = work / "cifrato_firmato.pdf"
    sealing.sign(str(PDFS / "modulo_cifrato.pdf"), "pie", str(enc), anna_data / sealing.SEAL_DIR,
                 appearance=sealing.Appearance(sig.path.read_bytes(), 0, anna_rect))
    doc = pymupdf.open(enc)
    xref = next(wd.xref for wd in doc[0].widgets() if wd.field_name == "CAP") if doc.authenticate("pie") else 0
    doc.close()
    enc2 = work / "cifrato_firmato_bruno.pdf"
    sealing.sign(str(enc), "pie", str(enc2), bruno_data / sealing.SEAL_DIR, fields=[(0, xref, "20100")],
                 appearance=sealing.Appearance(sig.path.read_bytes(), 0, bruno_rect))
    doc = pymupdf.open(enc2)
    still = bool(doc.needs_pass) and doc.authenticate("pie") and \
        next(wd.field_value for wd in doc[0].widgets() if wd.field_name == "CAP") == "20100"
    doc.close()
    check("PDF cifrato: resta cifrato, due firme integre, campo compilato",
          still and [i.state for i in sealing.verify(str(enc2), "pie", roots=[])[1] or []] == [sealing.ALLOWED, sealing.INTACT],
          str(states(enc2, "pie")))

    temps_after = set(glob.glob(os.path.join(tempfile.gettempdir(), "piedf-firma-*")))
    temps_after |= set(glob.glob(os.path.join(tempfile.gettempdir(), "piedf-aspetto-*")))
    check("temporanei cancellati", temps_after <= temps_before, str(temps_after - temps_before))
    check("nessun errore inatteso", not errors and not warnings, str(errors + warnings))

    w.close()
    pump(0.2)
    print(f"\n{sum(results)}/{len(results)} ok", flush=True)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
