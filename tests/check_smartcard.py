"""End-to-end check of signing with a smart card or token over PKCS#11 (#76).

    python tests/make_test_pdfs.py
    set QT_QPA_PLATFORM=offscreen
    python tests/check_smartcard.py

The card is simulated with SoftHSM 2 (a software PKCS#11 token): on Windows the
SoftHSM2-for-Windows build in C:\\SoftHSM2 (the Build workflow installs it), elsewhere the
system package (`softhsm2`). `PIEDF_SOFTHSM_LIB` and `PIEDF_SOFTHSM_UTIL` override the paths.
Without SoftHSM the check is skipped.

The token holds three certificates: a qualified one (QcCompliance + QcSSCD, nonRepudiation,
key with CKA_ALWAYS_AUTHENTICATE like the signature keys of qualified tokens), one shaped like
the CIE's (issued by the Ministry of the Interior, digitalSignature only) and an expired one.
"""
import datetime
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PIEDF_LANG", "it")

S = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "out"
PDFS = S / "pdfs"
PIN, SO_PIN, LABEL = "12345678", "87654321", "PieDF Test"
QC = bytes.fromhex("3014" "3008" "060604008e460101" "3008" "060604008e460104")  # QcCompliance, QcSSCD


def softhsm() -> tuple[str, str] | None:
    """(library, softhsm2-util) or None."""
    lib, util = os.environ.get("PIEDF_SOFTHSM_LIB"), os.environ.get("PIEDF_SOFTHSM_UTIL")
    if lib and util:
        return lib, util
    if sys.platform == "win32":
        pairs = [(r"C:\SoftHSM2\lib\softhsm2-x64.dll", r"C:\SoftHSM2\bin\softhsm2-util.exe")]
    else:
        util = shutil.which("softhsm2-util") or "/usr/bin/softhsm2-util"
        pairs = [(p, util) for p in ("/usr/lib/softhsm/libsofthsm2.so", "/usr/lib/x86_64-linux-gnu/softhsm/libsofthsm2.so",
                                     "/usr/local/lib/softhsm/libsofthsm2.so", "/opt/homebrew/lib/softhsm/libsofthsm2.so")]
    for lib, util in pairs:
        if os.path.isfile(lib) and os.path.isfile(util):
            return lib, util
    return None


def make_cert(name, issuer_name, issuer_key, usage, qc=False, days=(-1, 365), ca_org=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ObjectIdentifier

    key = rsa.generate_private_key(65537, 2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    names = ["digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
             "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only"]
    builder = (x509.CertificateBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
               .issuer_name(issuer_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now + datetime.timedelta(days=days[0]))
               .not_valid_after(now + datetime.timedelta(days=days[1]))
               .add_extension(x509.KeyUsage(**{n: n in usage for n in names}), critical=True))
    if qc:
        builder = builder.add_extension(x509.UnrecognizedExtension(ObjectIdentifier("1.3.6.1.5.5.7.1.3"), QC), False)
    return builder.sign(issuer_key, hashes.SHA256()), key


def make_ca(org):
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(65537, 2048)
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, org),
                      x509.NameAttribute(NameOID.COMMON_NAME, org + " CA")]), key


def setup_token(lib: str, util: str, base: Path) -> None:
    """Fresh SoftHSM token with the three certificates."""
    import pkcs11
    from cryptography.hazmat.primitives import serialization
    from pkcs11 import Attribute, CertificateType, ObjectClass
    from pkcs11.util.rsa import decode_rsa_private_key

    base = base.resolve()
    tokens = base / "tokens"
    shutil.rmtree(base, ignore_errors=True)
    tokens.mkdir(parents=True)
    conf = base / "softhsm2.conf"
    # Native path with a final separator: SoftHSM for Windows joins the token folder name to it.
    conf.write_text(f"directories.tokendir = {tokens}{os.sep}\nobjectstore.backend = file\nlog.level = ERROR\n")
    os.environ["SOFTHSM2_CONF"] = str(conf)  # inherited by the "spawn" processes
    # softhsm2-util for Windows is 32-bit: it needs the 32-bit library next to the x64 one
    # (same token files).
    module = Path(lib).with_name("softhsm2.dll")
    module = str(module) if sys.platform == "win32" and module.is_file() else lib
    done = subprocess.run([util, "--module", module, "--init-token", "--free", "--label", LABEL,
                           "--so-pin", SO_PIN, "--pin", PIN], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"softhsm2-util failed ({done.returncode}): {done.stdout} {done.stderr}\nconf: {conf.read_text()}")

    qualified_ca = make_ca("Test Qualified Trust Service")
    cie_ca = make_ca("Ministero dell'Interno")
    entries = [
        ("01", make_cert("Ada Qualificata", *qualified_ca, {"content_commitment"}, qc=True), True),
        ("02", make_cert("ADA LOVELACE", *cie_ca, {"digital_signature"}), False),
        ("03", make_cert("Ada Scaduta", *qualified_ca, {"content_commitment"}, days=(-30, -1)), False),
    ]
    token = pkcs11.lib(lib).get_token(token_label=LABEL)
    with token.open(rw=True, user_pin=PIN) as session:
        for hex_id, (cert, key), always in entries:
            ident = bytes.fromhex(hex_id)
            der_key = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.TraditionalOpenSSL,
                                        serialization.NoEncryption())
            attrs = decode_rsa_private_key(der_key)
            attrs.update({Attribute.ID: ident, Attribute.LABEL: f"key{hex_id}", Attribute.TOKEN: True,
                          Attribute.PRIVATE: True, Attribute.SENSITIVE: True, Attribute.SIGN: True})
            if always:
                attrs[Attribute.ALWAYS_AUTHENTICATE] = True
            session.create_object(attrs)
            session.create_object({
                Attribute.CLASS: ObjectClass.CERTIFICATE, Attribute.CERTIFICATE_TYPE: CertificateType.X_509,
                Attribute.VALUE: cert.public_bytes(serialization.Encoding.DER), Attribute.ID: ident,
                Attribute.LABEL: f"cert{hex_id}", Attribute.TOKEN: True,
                Attribute.SUBJECT: cert.subject.public_bytes(),
            })


def main():
    found = softhsm()
    if found is None:
        print("SKIP SoftHSM 2 not found: smart card checks skipped", flush=True)
        return 0
    lib, util = found

    import pymupdf
    from PySide6.QtCore import QRectF, QSettings, Qt, QTimer
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

    import piedf.paths as paths
    root = S / "smartcard"
    setup_token(lib, util, root / "hsm")
    data, work = root / "dati", root / "lavoro"
    for d in (data, work):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
    paths.data_dir = lambda: data

    import piedf.main_window as main_window
    from piedf import sealing, smartcard
    from piedf.locking import LockDialog, SealNameDialog, SignDialog
    from piedf.main_window import MainWindow
    from piedf.placements import Placement
    from piedf.signatures import Kind
    from piedf.smartcard_dialog import CardDialog, LIBRARIES_KEY

    results = []

    def check(name, ok, info=""):
        results.append(bool(ok))
        print(("OK  " if ok else "FAIL"), name, info, flush=True)

    def signers_of(path, password=None):
        return [(i.signer, i.state, i.docmdp) for i in sealing.verify(str(path), password, roots=[])[1] or []]

    folder = data / sealing.SEAL_DIR

    # === 1. Library and scan, without the PIN ===
    check("1. the library chosen by the user is found", lib in smartcard.find_libraries([lib]))
    check("1. a missing library is ignored", smartcard.find_libraries([str(root / "missing.dll")]) == smartcard.find_libraries())
    cards, errors = smartcard.scan([lib])
    card = cards[0] if len(cards) == 1 else None
    check("1. one card, no errors", card is not None and not errors, f"{cards} {errors}")
    ids = [c.id for c in card.certs] if card else []
    check("1. certificates readable without PIN, best first", ids == ["01", "02", "03"], str(ids))
    q, cie, old = (card.certs + [None] * 3)[:3] if card else (None, None, None)
    check("1. qualified certificate recognized", q and q.qualified and q.signing and not q.cie and q.name == "Ada Qualificata", str(q))
    check("1. CIE-like certificate: not qualified, CIE", cie and cie.cie and not cie.qualified and not cie.signing, str(cie))
    check("1. expired certificate marked", old and old.expired)
    check("1. token flags", card and card.label == LABEL and not card.pin_pad and not card.locked and not card.final_try)
    choice = smartcard.CardChoice(lib, card.serial, card.label, "01", PIN)
    check("1. the PIN never shows in repr", PIN not in repr(choice) and "***" in repr(choice))

    # === 2. Signing with pyHanko (no GUI) ===
    src = work / "modulo.pdf"
    shutil.copy(PDFS / "modulo.pdf", src)
    img = QImage(600, 200, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    app = QApplication(["t"])
    p = QPainter(img); p.setPen(QPen(QColor("#1a237e"), 14)); p.drawLine(10, 180, 590, 20); p.end()
    from PySide6.QtCore import QBuffer, QByteArray
    buf = QByteArray(); qb = QBuffer(buf); qb.open(QBuffer.OpenModeFlag.WriteOnly); img.save(qb, "PNG")
    png = bytes(buf)

    dest = work / "firmato_qualificato.pdf"
    sealing.sign(str(src), None, str(dest), folder, cert_id=choice,
                 appearance=sealing.Appearance(png, 0, (300, 600, 480, 660)))
    check("2. signed with the qualified certificate (key with ALWAYS_AUTHENTICATE)",
          signers_of(dest) == [("Ada Qualificata", sealing.INTACT, None)], str(signers_of(dest)))
    check("2. no personal seal created", not (folder / sealing.CERT_FILE).exists())

    dest2 = work / "firmato_due.pdf"
    sealing.sign(str(dest), None, str(dest2), folder,
                 cert_id=smartcard.CardChoice(lib, card.serial, card.label, "02", PIN))
    check("2. second signature with the CIE-like certificate, the first stays valid",
          [s[:2] for s in signers_of(dest2)] == [("Ada Qualificata", sealing.ALLOWED), ("ADA LOVELACE", sealing.INTACT)],
          str(signers_of(dest2)))

    best = work / "firmato_migliore.pdf"
    sealing.sign(str(src), None, str(best), folder, cert_id=smartcard.CardChoice(lib, card.serial, card.label, "", PIN))
    check("2. no certificate chosen (read after the PIN): the best one",
          [s[0] for s in signers_of(best)] == ["Ada Qualificata"], str(signers_of(best)))

    locked = work / "bloccato.pdf"
    sealing.seal(str(src), None, str(locked), folder, cert_id=smartcard.CardChoice(lib, card.serial, card.label, "02", PIN))
    status = sealing.seal_status(str(locked))
    check("2. Save and Lock with the card: DocMDP 1 intact", status and status.state == sealing.INTACT
          and status.signer == "ADA LOVELACE", str(status))

    def refused(name, choice_, kind, text):
        out = work / "rifiutato.pdf"
        try:
            sealing.sign(str(src), None, str(out), folder, cert_id=choice_)
            check(name, False, "signed")
        except smartcard.CardError as e:
            check(name, e.kind == kind and str(e) == text and not out.exists(), f"{e.kind}: {e}")

    refused("2. wrong PIN: asked again", smartcard.CardChoice(lib, card.serial, card.label, "01", "0000"),
            "pin", smartcard.PIN_INCORRECT)
    refused("2. expired certificate refused", smartcard.CardChoice(lib, card.serial, card.label, "03", PIN),
            "error", smartcard.tr("The certificate “{name}” expired on {date}.", name="Ada Scaduta",
                                  date=old.expires.astimezone().strftime("%d/%m/%Y")))
    refused("2. certificate not on the card", smartcard.CardChoice(lib, card.serial, card.label, "99", PIN),
            "error", smartcard.NOT_FOUND)

    # Raw mechanism (CKM_RSA_PKCS with the DigestInfo made by pyHanko), as for middlewares
    # without CKM_SHA256_RSA_PKCS.
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    raw_signer, session = smartcard.signer(smartcard.CardChoice(lib, card.serial, card.label, "02", PIN))
    raw_signer.use_raw_mechanism = True
    raw = work / "firmato_raw.pdf"
    try:
        with open(src, "rb") as f, open(raw, "wb") as out:
            signers.PdfSigner(signers.PdfSignatureMetadata(field_name="Raw"), raw_signer).sign_pdf(
                IncrementalPdfFileWriter(f), output=out)
    finally:
        smartcard.close_quietly(session)
    check("2. raw RSA mechanism gives a valid signature", [s[:2] for s in signers_of(raw)] == [("ADA LOVELACE", sealing.INTACT)])

    import multiprocessing
    q_ = multiprocessing.get_context("spawn").Queue()
    sealing.sign_run(str(src), None, str(work / "x.pdf"), str(folder), None, None,
                     smartcard.CardChoice(lib, card.serial, card.label, "01", "0000"), [], None, False, q_)
    msg = q_.get(timeout=10)
    check("2. signing process: wrong PIN = result «pin»", msg[:2] == ("error", "pin"), str(msg))

    # === 3. GUI: «Firma digitalmente» and «Salva e blocca» with the card ===
    settings = QSettings(str(data / "settings.ini"), QSettings.Format.IniFormat)
    settings.setValue(LIBRARIES_KEY, [lib])
    settings.sync()

    def pump(sec=0.05):
        t = time.perf_counter()
        while time.perf_counter() - t < sec:
            app.processEvents(); time.sleep(0.01)

    save_answers = []
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: ((save_answers.pop(0) if save_answers else ""), ""))
    errors_, warnings_ = [], []
    QMessageBox.critical = staticmethod(lambda parent, title, text, *a: errors_.append(text))
    QMessageBox.warning = staticmethod(lambda parent, title, text, *a: warnings_.append(text))
    Button = QMessageBox.StandardButton
    QMessageBox.exec = lambda box: Button.Cancel

    shown = []  # (dialog choices, current data)

    def choose(dlg, data_):
        shown.append(([dlg.cert_box.itemText(i) for i in range(dlg.cert_box.count())],
                      dlg.cert_box.currentData(), dlg.cert_box.isVisibleTo(dlg)))
        dlg.cert_box.setCurrentIndex(dlg.cert_box.findData(data_))
        dlg.timestamp_box.setChecked(False)
        return QDialog.DialogCode.Accepted
    picks = []
    SignDialog.exec = lambda dlg: choose(dlg, picks.pop(0))
    LockDialog.exec = lambda dlg: choose(dlg, picks.pop(0))

    card_answers, card_shown = [], []  # (cert id or None to cancel, PIN)

    def fake_card_exec(dlg):
        t = time.perf_counter()
        while dlg.list.count() == 0 and time.perf_counter() - t < 60:
            app.processEvents(); time.sleep(0.01)
        items = [dlg.list.item(i) for i in range(dlg.list.count())]
        answer = card_answers.pop(0) if card_answers else (None, "")
        card_shown.append({
            "items": [i.text() for i in items],
            "enabled": [bool(i.flags() & Qt.ItemFlag.ItemIsEnabled) for i in items],
            "current": (dlg._selected() or (None, None))[1],
            "ok_without_pin": dlg.buttons.button(dlg.buttons.StandardButton.Ok).isEnabled(),
        })
        if answer[0] is None:
            return QDialog.DialogCode.Rejected
        for item in items:
            if item.data(Qt.ItemDataRole.UserRole)[1].id == answer[0]:
                dlg.list.setCurrentItem(item)
        dlg.pin.setText(answer[1])
        card_shown[-1]["note"] = dlg.note.text()
        card_shown[-1]["ok"] = dlg.buttons.button(dlg.buttons.StandardButton.Ok).isEnabled()
        dlg.done(QDialog.DialogCode.Accepted)
        return QDialog.DialogCode.Accepted
    CardDialog.exec = fake_card_exec
    SealNameDialog.exec = lambda dlg: QDialog.DialogCode.Rejected

    w = MainWindow(); w.resize(1000, 800); w.show()
    pump(0.2)
    sig = w.signatures.add(img, Kind.SIGNATURE)

    def wait_job(timeout=60):
        t = time.perf_counter()
        while w._seal_job is not None and time.perf_counter() - t < timeout:
            app.processEvents(); time.sleep(0.005)
        pump(0.1)

    gui_src = work / "gui.pdf"
    shutil.copy(PDFS / "modulo.pdf", gui_src)
    w.open_file(str(gui_src))
    pump(0.3)
    w.placements.add(Placement(0, QRectF(300, 600, 180, 60), sig.path, Kind.SIGNATURE))
    out1 = work / "gui_firmato.pdf"
    save_answers[:] = [str(out1)]
    picks[:] = [smartcard.SMARTCARD]
    card_answers[:] = [("01", "0000"), ("01", PIN)]  # wrong PIN first, then the right one
    started = w.sign_digitally()
    wait_job()
    wait_job()
    first = card_shown[0] if card_shown else {}
    check("3. «Sign with» lists the personal seal and the smart card",
          shown and shown[0][0] == ["Sigillo personale", "Smart card o token USB…"] and shown[0][2], str(shown[:1]))
    check("3. the dialog lists the card certificates, expired one disabled",
          first.get("enabled") == [True, True, False] and "Ada Qualificata" in first["items"][0]
          and "qualificato" in first["items"][0] and "scaduto" in first["items"][2], str(first))
    check("3. Continue disabled without PIN, enabled with it", first and not first["ok_without_pin"] and first["ok"])
    check("3. qualified certificate note", first.get("note") == main_window.tr(
        "Qualified certificate on a secure device: the signature is a qualified electronic signature."), str(first.get("note")))
    check("3. wrong PIN: message and the PIN is asked again", started and warnings_ == [smartcard.PIN_INCORRECT]
          and len(card_shown) == 2, f"{warnings_} {len(card_shown)}")
    check("3. signed with the card, visual signature as appearance",
          out1.exists() and [s[0] for s in signers_of(out1)] == ["Ada Qualificata"], str(out1.exists() and signers_of(out1)))
    check("3. smart card remembered for next time", settings.value("smartcard/preferred", False, type=bool) or
          QSettings(str(data / "settings.ini"), QSettings.Format.IniFormat).value("smartcard/preferred", False, type=bool))
    check("3. no personal seal created", not (folder / sealing.CERT_FILE).exists())

    # Save and Lock with the CIE-like certificate.
    w.open_file(str(gui_src))
    pump(0.3)
    out2 = work / "gui_bloccato.pdf"
    save_answers[:] = [str(out2)]
    picks[:] = [smartcard.SMARTCARD]
    card_answers[:] = [("02", PIN)]
    warnings_.clear()
    card_shown.clear()
    w.save_and_lock()
    wait_job()
    status = sealing.seal_status(str(out2)) if out2.exists() else None
    check("3. smart card preselected the second time", shown and shown[-1][1] == smartcard.SMARTCARD, str(shown[-1:]))
    check("3. card dialog preselects the last certificate", card_shown and card_shown[0]["current"] is not None
          and card_shown[0]["current"].id == "01", str(card_shown[:1]))
    check("3. CIE note: not a qualified signature", card_shown and card_shown[0].get("note") == main_window.tr(
        "Electronic identity card (CIE): its certificate is meant for authentication, not for signatures. "
        "The PDF will have a digital signature with your identity, but not a qualified electronic signature."))
    check("3. locked with the CIE-like certificate", status and status.state == sealing.INTACT
          and status.signer == "ADA LOVELACE", str(status))

    # Cancelled card dialog: nothing happens.
    w.open_file(str(gui_src))
    pump(0.3)
    picks[:] = [smartcard.SMARTCARD]
    card_answers[:] = [(None, "")]
    save_answers[:] = [str(work / "mai.pdf")]
    check("3. card dialog cancelled: not started", w.save_and_lock() is False and not (work / "mai.pdf").exists())

    # Back to the personal seal: the preference follows.
    picks[:] = [main_window.PERSONAL]
    save_answers[:] = [""]
    w.save_and_lock()
    check("3. personal seal chosen: smart card no longer preferred",
          not w._settings.value("smartcard/preferred", True, type=bool))

    check("no unexpected errors", not errors_ and not warnings_, str(errors_ + warnings_))
    w.close()
    pump(0.2)
    print(f"\n{sum(results)}/{len(results)} ok", flush=True)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
