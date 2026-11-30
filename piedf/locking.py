"""«Salva e blocca» (#70), lato GUI: conferma, nome del sigillo e `SealJob`, il processo che
appiattisce e sigilla il PDF con `sealing.run` (pyHanko tiene il GIL: fuori dalla GUI).
`SealCheckJob` (#71, #73) verifica il sigillo e le firme di un PDF aperto con `sealing.check`."""

import multiprocessing
import os
import queue

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout,
)

from piedf import sealing
from piedf.i18n import tr

POLL_MS = 30

CONFIRM_TEXT = (
    tr("The PDF will be saved and sealed. After that it can no longer be edited: signatures, "
        "text boxes, drawings and fields become part of the pages. If someone edits it with "
        "another program, the seal will show it.")
)
TIMESTAMP_TEXT = tr("Add a trusted date (timestamp: connects to the internet)")
NAME_TEXT = (
    tr("This name will appear in the seal of the PDFs you lock. Nobody verifies it: whoever "
        "opens the file will see that it is a personal seal.")
)


SIGN_CONFIRM_TEXT = (
    tr("The PDF will be saved with your digital signature. Other people can add their signature "
        "after you; any other change will be reported.")
)
CERTIFY_TEXT = tr("After me, allow only other signatures and filling in fields")
DISCARDED_TEXT = tr("The other visual signatures placed will not be saved.")


class LockDialog(QDialog):
    """Conferma di «Salva e blocca» con la scelta della marca temporale e, con più certificati
    (#75), la tendina «Firma con: …» (`choices` = (testo, impronta), parte da `selected`)."""

    TITLE, TEXT, BUTTON = tr("Save and Lock"), CONFIRM_TEXT, tr("Save and Lock")

    def __init__(self, timestamp: bool, parent=None, choices=(), selected: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.TITLE)
        text = QLabel(self.TEXT)
        text.setWordWrap(True)
        self.timestamp_box = QCheckBox(TIMESTAMP_TEXT)
        self.timestamp_box.setChecked(timestamp)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(self.BUTTON)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addSpacing(6)
        self._options = layout
        layout.addWidget(self.timestamp_box)
        self.cert_box = QComboBox()
        for label, fp in choices:
            self.cert_box.addItem(label, fp)
        if selected is not None and self.cert_box.findData(selected) >= 0:
            self.cert_box.setCurrentIndex(self.cert_box.findData(selected))
        if len(choices) > 1:
            form = QFormLayout()
            form.addRow(tr("Sign with:"), self.cert_box)
            layout.addLayout(form)
        else:
            self.cert_box.hide()
        layout.addWidget(buttons)
        self.setMinimumWidth(440)

    def timestamp(self) -> bool:
        return self.timestamp_box.isChecked()

    def certificate(self) -> str | None:
        """Impronta del certificato scelto; None se non c'era niente da scegliere."""
        return self.cert_box.currentData() if self.cert_box.count() else None


class SignDialog(LockDialog):
    """Conferma di «Firma digitalmente» (#74): come `LockDialog`, più la casella della
    certificazione con permesso 2 (solo se il documento non ha ancora firme digitali, spenta di
    default) e la nota sulle altre firme visive piazzate che non si salvano (`discarded`)."""

    TITLE, TEXT, BUTTON = tr("Sign Digitally"), SIGN_CONFIRM_TEXT, tr("Sign Digitally")

    def __init__(self, timestamp: bool, can_certify: bool, discarded: bool = False, parent=None,
                 choices=(), selected: str | None = None) -> None:
        super().__init__(timestamp, parent, choices, selected)
        self.certify_box = QCheckBox(CERTIFY_TEXT)
        if can_certify:
            self._options.insertWidget(self._options.indexOf(self.timestamp_box), self.certify_box)
        else:
            self.certify_box.hide()
        if discarded:
            note = QLabel(DISCARDED_TEXT)
            note.setWordWrap(True)
            self._options.insertWidget(1, note)

    def certify(self) -> bool:
        return self.certify_box.isVisibleTo(self) and self.certify_box.isChecked()


class SealNameDialog(QDialog):
    """Nome da mostrare nel sigillo, al primo uso: obbligatorio, massimo `NAME_MAX` caratteri."""

    def __init__(self, name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Personal Seal"))
        text = QLabel(NAME_TEXT)
        text.setWordWrap(True)
        self.edit = QLineEdit(name[:sealing.NAME_MAX])
        self.edit.setMaxLength(sealing.NAME_MAX)
        self.edit.setPlaceholderText(tr("First and last name"))
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.edit.textChanged.connect(self._update_ok)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addWidget(QLabel(tr("Name in the seal:")))
        layout.addWidget(self.edit)
        layout.addWidget(self.buttons)
        self.setMinimumWidth(420)
        self._update_ok()

    def _update_ok(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.name()))

    def name(self) -> str:
        return sealing.clean_name(self.edit.text())


def ask_seal_name(parent, default: str) -> str | None:
    """Chiede il nome del sigillo; None se l'utente annulla."""
    dialog = SealNameDialog(default, parent)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    name = dialog.name()
    dialog.deleteLater()
    return name if accepted and name else None


class SealJob(QObject):
    """Sigillo di un PDF con `sealing.run` in un processo "spawn"."""

    # "done", "signed", "foreign", "timestamp", "error" oppure "" se annullato; messaggio
    finished = Signal(str, str)

    def __init__(self, src: str, password: str | None, dest: str, folder, tsa_url: str | None,
                 name: str | None, cert_id: str | None = None, parent=None) -> None:
        self._setup(dest, sealing.run, (src, password, dest, str(folder), tsa_url, name, cert_id), parent)

    def _setup(self, dest: str, target, args: tuple, parent) -> None:
        QObject.__init__(self, parent)
        self.dest = dest
        ctx = multiprocessing.get_context("spawn")
        self._results = ctx.Queue()
        self._process = ctx.Process(target=target, args=(*args, self._results), daemon=True)
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._done = False

    def start(self) -> None:
        self._process.start()
        self._timer.start()

    def cancel(self) -> None:
        """Ferma il processo; `dest` non viene toccato (si scrive accanto e poi si sostituisce)."""
        if self._done:
            return
        self._process.terminate()
        self._process.join(5)
        try:
            os.remove(self.dest + sealing.TMP_SUFFIX)
        except OSError:
            pass
        self._finish("", "")

    def _poll(self) -> None:
        if self._done:
            return
        try:
            msg = self._results.get_nowait()
        except queue.Empty:
            if self._process.is_alive():
                return
            try:  # il risultato può arrivare insieme alla fine del processo
                msg = self._results.get(timeout=0.5)
            except queue.Empty:
                self._finish("error", tr("The process stopped while locking the document."))
                return
        if msg[0] == "done":
            self._finish("done", "")
        else:
            self._finish(msg[1], msg[2])

    def _finish(self, result: str, message: str) -> None:
        self._done = True
        self._timer.stop()
        self.finished.emit(result, message)


class SignJob(SealJob):
    """Firma digitale di approvazione (#74) con `sealing.sign_run` in un processo "spawn"; stessi
    risultati di `SealJob`. `fields` = valori dei campi da scrivere (solo per i PDF già firmati),
    `appearance` = `sealing.Appearance` o None."""

    def __init__(self, src: str, password: str | None, dest: str, folder, tsa_url: str | None,
                 name: str | None, cert_id: str | None, fields: list, appearance, certify: bool,
                 parent=None) -> None:
        self._setup(dest, sealing.sign_run,
                    (src, password, dest, str(folder), tsa_url, name, cert_id, list(fields), appearance, certify),
                    parent)


# Solo per i controlli: secondi di attesa del processo di verifica prima di leggere il file.
CHECK_DELAY = 0.0
# Solo per i controlli: radici di fiducia (DER) al posto dell'archivio di Windows; None = Windows.
TRUST_ROOTS: list[bytes] | None = None


class SealCheckJob(QObject):
    """Verifica del sigillo (#71) e delle firme (#73) con `sealing.check` in un processo "spawn":
    pyHanko tiene il GIL e si importa solo lì. `finished` porta (stato del sigillo `SealStatus`
    o None, firme `list[SignatureInfo]` o None se non si leggono)."""

    finished = Signal(object, object)

    def __init__(self, path: str, password: str | None, folder, parent=None) -> None:
        super().__init__(parent)
        ctx = multiprocessing.get_context("spawn")
        self._results = ctx.Queue()
        self._process = ctx.Process(
            target=sealing.check, args=(path, password, str(folder), CHECK_DELAY, TRUST_ROOTS, self._results),
            daemon=True,
        )
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._done = False

    def start(self) -> None:
        self._process.start()
        self._timer.start()

    def cancel(self) -> None:
        """Ferma il processo senza risultato (documento chiuso o cambiato, uscita)."""
        if self._done:
            return
        self._done = True
        self._timer.stop()
        self._process.terminate()
        self._process.join(5)

    def _poll(self) -> None:
        if self._done:
            return
        try:
            msg = self._results.get_nowait()
        except queue.Empty:
            if self._process.is_alive():
                return
            try:  # il risultato può arrivare insieme alla fine del processo
                msg = self._results.get(timeout=0.5)
            except queue.Empty:
                msg = ("status", sealing.SealStatus(sealing.INVALID), None)
        self._done = True
        self._timer.stop()
        self._process.join(1)
        self.finished.emit(msg[1], msg[2])
