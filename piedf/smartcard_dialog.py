"""Choosing the smart card or token certificate and typing the PIN (#76), GUI side.

`ScanJob` lists cards and certificates with `smartcard.scan_run` in a "spawn" process (the
vendor libraries can be slow or hang: never in the GUI). `CardDialog` shows them, asks the
PIN and returns a `smartcard.CardChoice`. The PIN is not saved anywhere.
"""

import multiprocessing
import queue
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout,
)

from piedf import smartcard
from piedf.i18n import tr

POLL_MS = 30
LIBRARIES_KEY = "smartcard/libraries"  # libraries added by the user
LAST_KEY = "smartcard/last"  # "<serial>/<certificate id>" of the last certificate used

INTRO_TEXT = tr("Insert the card in the reader or connect the token, then choose the certificate.")
SEARCHING_TEXT = tr("Looking for smart cards and tokens…")
NONE_TEXT = tr("No card found. Check that it is inserted and that the card's program (middleware) is installed, "
               "then search again. If the program is installed elsewhere, add its PKCS#11 library.")
PIN_TEXT = tr("PieDF sends the PIN only to the card and never saves it. Too many wrong PINs lock the card.")
PIN_PAD_TEXT = tr("Type the PIN on the reader or in the window of the card's program.")
QUALIFIED_TEXT = tr("Qualified certificate on a secure device: the signature is a qualified electronic signature.")
CIE_TEXT = tr("Electronic identity card (CIE): its certificate is meant for authentication, not for signatures. "
              "The PDF will have a digital signature with your identity, but not a qualified electronic signature.")
NOT_QUALIFIED_TEXT = tr("This certificate is not qualified: the signature is not a qualified electronic signature.")
AFTER_PIN_TEXT = tr("{label}: the certificates are read after the PIN")


class ScanJob(QObject):
    """`smartcard.scan_run` in a "spawn" process; `finished(cards, errors)`."""

    finished = Signal(list, list)

    def __init__(self, libraries: list[str], parent=None) -> None:
        super().__init__(parent)
        ctx = multiprocessing.get_context("spawn")
        self._results = ctx.Queue()
        self._process = ctx.Process(target=smartcard.scan_run, args=(libraries, self._results), daemon=True)
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._done = False
        self._started = 0.0

    def start(self) -> None:
        self._started = time.monotonic()
        self._process.start()
        self._timer.start()

    def cancel(self) -> None:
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
            alive = self._process.is_alive()
            if alive and time.monotonic() - self._started < smartcard.SCAN_TIMEOUT:
                return
            try:  # the result can arrive together with the end of the process
                msg = self._results.get(timeout=0.5)
            except queue.Empty:
                msg = ("cards", [], [tr("The card's program did not answer.")])
        self.cancel()
        self.finished.emit(msg[1], msg[2])


def _date(moment) -> str:
    return moment.astimezone().strftime("%d/%m/%Y")


class CardDialog(QDialog):
    """List of the certificates on the connected cards and PIN. `choice()` after `exec()`."""

    def __init__(self, settings, parent=None, title: str = "", preselect: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(title or tr("Smart Card or Token"))
        self._settings = settings
        self._preselect = preselect or settings.value(LAST_KEY, "", type=str)
        self._job: ScanJob | None = None
        self._cards: list[smartcard.Card] = []

        intro = QLabel(INTRO_TEXT)
        intro.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.list = QListWidget()
        self.list.setMinimumHeight(110)
        self.list.currentItemChanged.connect(self._update)
        self.search_button = QPushButton(tr("Search Again"))
        self.search_button.clicked.connect(self.search)
        self.add_button = QPushButton(tr("Add Library…"))
        self.add_button.clicked.connect(self._add_library)
        row = QHBoxLayout()
        row.addWidget(self.search_button)
        row.addWidget(self.add_button)
        row.addStretch(1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.pin_label = QLabel(tr("PIN:"))
        self.pin = QLineEdit()
        self.pin.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin.textChanged.connect(self._update)
        self.pin_note = QLabel(PIN_TEXT)
        self.pin_note.setWordWrap(True)
        self.warning = QLabel(smartcard.PIN_FINAL_TRY)
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color: #b00020;")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("Continue"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.list)
        layout.addWidget(self.status)
        layout.addLayout(row)
        layout.addWidget(self.note)
        pin_row = QHBoxLayout()
        pin_row.addWidget(self.pin_label)
        pin_row.addWidget(self.pin, 1)
        layout.addLayout(pin_row)
        layout.addWidget(self.warning)
        layout.addWidget(self.pin_note)
        layout.addWidget(self.buttons)
        self.setMinimumWidth(520)
        self.finished.connect(self._stop)
        self.search()

    # --- Search ---

    def _libraries(self) -> list[str]:
        extra = self._settings.value(LIBRARIES_KEY, [], type=list) or []
        return smartcard.find_libraries([str(p) for p in extra])

    def search(self) -> None:
        self._stop()
        self.list.clear()
        self._cards = []
        libraries = self._libraries()
        if not libraries:
            self._show_status(NONE_TEXT)
            return
        self._show_status(SEARCHING_TEXT)
        self.search_button.setEnabled(False)
        self._job = ScanJob(libraries, self)
        self._job.finished.connect(self._scanned)
        self._job.start()
        self._update()

    def _stop(self, *args) -> None:
        if self._job is not None:
            self._job.cancel()
            self._job.deleteLater()
            self._job = None
        self.search_button.setEnabled(True)

    def _scanned(self, cards: list, errors: list) -> None:
        self._job.deleteLater()
        self._job = None
        self.search_button.setEnabled(True)
        self._cards = cards
        current = None
        for card in cards:
            certs = card.certs or [None]
            for cert in certs:
                if cert is None:
                    text = AFTER_PIN_TEXT.format(label=card.label or card.model or tr("Card"))
                else:
                    text = tr("{name} ({issuer}), expires {date}", name=cert.name, issuer=cert.issuer, date=_date(cert.expires))
                    if cert.expired:
                        text += " · " + tr("expired")
                    elif cert.qualified:
                        text += " · " + tr("qualified")
                if card.locked:
                    text += " · " + tr("PIN locked")
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, (card, cert))
                if card.locked or (cert is not None and cert.expired):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self.list.addItem(item)
                key = f"{card.serial}/{cert.id if cert else ''}"
                enabled = bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                if enabled and (current is None or key == self._preselect):
                    current = item
        if current is not None:
            self.list.setCurrentItem(current)
        if self.list.count():
            self._show_status("")
        else:
            detail = "\n".join(errors[:3])
            self._show_status(NONE_TEXT + (f"\n\n{detail}" if detail else ""))
        self._update()

    def _show_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _add_library(self) -> None:
        pattern = tr("PKCS#11 libraries (*.dll *.so *.dylib)")
        path, _ = QFileDialog.getOpenFileName(self, tr("Add PKCS#11 Library"), "", pattern)
        if not path:
            return
        extra = [str(p) for p in (self._settings.value(LIBRARIES_KEY, [], type=list) or [])]
        if path not in extra:
            extra.append(path)
            self._settings.setValue(LIBRARIES_KEY, extra)
        self.search()

    # --- Selection and PIN ---

    def _selected(self):
        item = self.list.currentItem()
        if item is None or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _update(self, *args) -> None:
        selected = self._selected()
        card, cert = selected if selected else (None, None)
        if cert is None:
            self.note.setText("")
        elif cert.cie:
            self.note.setText(CIE_TEXT)
        elif cert.qualified:
            self.note.setText(QUALIFIED_TEXT)
        else:
            self.note.setText(NOT_QUALIFIED_TEXT)
        self.note.setVisible(bool(self.note.text()))
        pin_pad = card is not None and card.pin_pad
        for widget in (self.pin_label, self.pin):
            widget.setVisible(not pin_pad)
        self.pin_note.setText(PIN_PAD_TEXT if pin_pad else PIN_TEXT)
        self.warning.setVisible(card is not None and card.final_try)
        ok = card is not None and (pin_pad or bool(self.pin.text()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)

    def choice(self) -> smartcard.CardChoice | None:
        selected = self._selected()
        if selected is None:
            return None
        card, cert = selected
        pin = None if card.pin_pad else self.pin.text()
        return smartcard.CardChoice(card.library, card.serial, card.label, cert.id if cert else "", pin)

    def done(self, result: int) -> None:
        if result == QDialog.DialogCode.Accepted:
            choice = self.choice()
            if choice is not None:
                self._settings.setValue(LAST_KEY, f"{choice.serial}/{choice.cert_id}")
        super().done(result)


def ask_card(parent, settings, title: str = "", preselect: str = "") -> smartcard.CardChoice | None:
    """Certificate and PIN of a smart card; None if cancelled. The PIN field is cleared."""
    dialog = CardDialog(settings, parent, title, preselect)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    choice = dialog.choice() if accepted else None
    dialog.pin.clear()
    dialog.deleteLater()
    return choice
