from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from piedf import data_import
from piedf.i18n import ntr, tr
from piedf.signature_dialog import SignatureDialog
from piedf.signatures import Kind, Signature, SignatureStore

THUMB = QSize(220, 80)


def thumbnail_pixmap(image: QImage, size: QSize = THUMB) -> QPixmap:
    """Miniatura su fondo bianco con proporzioni fisse, così l'elenco resta allineato."""
    pixmap = QPixmap(size)
    pixmap.fill(QColor("#ffffff"))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    margin = size.height() // 10
    scaled = image.scaled(size - QSize(2 * margin, 2 * margin), Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    painter.drawImage((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2, scaled)
    painter.end()
    return pixmap


def thumbnail(image: QImage) -> QIcon:
    return QIcon(thumbnail_pixmap(image))


def choose_data_folder(parent) -> Path | None:
    """Fa scegliere una cartella di PieDF (con `PieDF.exe`, la sua `data\\` o `data\\firme\\`) e
    restituisce la sua `data`. Una cartella non valida avvisa e riapre la scelta; Annulla = None."""
    start = ""
    while True:
        folder = QFileDialog.getExistingDirectory(parent, tr("Choose the PieDF Folder"), start)
        if not folder:
            return None
        source = data_import.resolve_source(Path(folder))
        if source is not None:
            return source
        QMessageBox.warning(parent, tr("Invalid Folder"),
                            tr("There are no PieDF signatures or settings here. Choose the "
                                "folder that contains PieDF.exe, or its “data” folder."))
        start = folder


class SignatureManager(QDialog):
    """Elenco delle firme e iniziali salvate: crea, elimina."""

    def __init__(self, store: SignatureStore, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("My Signatures"))
        self._store = store
        self.lists: dict[Kind, QListWidget] = {}

        layout = QVBoxLayout(self)
        for kind in Kind:
            header = QHBoxLayout()
            title = QLabel(f"<b>{kind.label}</b>")
            new = QPushButton(tr("New Signature…") if kind is Kind.SIGNATURE else tr("New Initials…"))
            new.clicked.connect(lambda _=False, k=kind: self.create(k))
            header.addWidget(title)
            header.addStretch()
            header.addWidget(new)
            layout.addLayout(header)

            widget = QListWidget()
            widget.setViewMode(QListWidget.ViewMode.IconMode)
            widget.setIconSize(THUMB)
            widget.setMovement(QListWidget.Movement.Static)
            widget.setResizeMode(QListWidget.ResizeMode.Adjust)
            widget.setSpacing(6)
            widget.setFixedHeight(THUMB.height() + 36)
            widget.setFlow(QListWidget.Flow.LeftToRight)
            widget.setWrapping(False)
            widget.itemSelectionChanged.connect(lambda k=kind: self._selection_changed(k))
            self.lists[kind] = widget
            layout.addWidget(widget)

        self.delete_button = QPushButton(tr("Delete"))
        self.delete_button.clicked.connect(self.delete_selected)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("Close"))
        buttons.addButton(self.delete_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.import_button = QPushButton(tr("Import Signatures…"))
        self.import_button.clicked.connect(self.import_signatures)
        buttons.addButton(self.import_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.resize(560, 420)
        self.refresh()

    def refresh(self) -> None:
        for kind, widget in self.lists.items():
            widget.clear()
            signatures = self._store.list(kind)
            for signature in signatures:
                item = QListWidgetItem(thumbnail(signature.image()), "")
                item.setData(Qt.ItemDataRole.UserRole, signature)
                item.setToolTip(signature.path.name)
                widget.addItem(item)
            if not signatures:
                placeholder = QListWidgetItem(tr("None saved yet"))
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                widget.addItem(placeholder)
        self.delete_button.setEnabled(False)

    def _selection_changed(self, kind: Kind) -> None:
        # Una sola selezione tra i due elenchi.
        if self.lists[kind].selectedItems():
            for other, widget in self.lists.items():
                if other is not kind:
                    widget.blockSignals(True)
                    widget.clearSelection()
                    widget.blockSignals(False)
        self.delete_button.setEnabled(self.selected() is not None)

    def selected(self) -> Signature | None:
        for widget in self.lists.values():
            items = widget.selectedItems()
            if items:
                return items[0].data(Qt.ItemDataRole.UserRole)
        return None

    def create(self, kind: Kind) -> Signature | None:
        dialog = SignatureDialog(self._store, kind, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            return dialog.saved
        return None

    def import_signatures(self) -> None:
        source = choose_data_folder(self)
        if source is None:
            return
        try:
            imported, present = data_import.import_signatures(source, self._store.directory.parent)
        except OSError as e:
            QMessageBox.warning(self, tr("Import Signatures"), tr("Unable to import the signatures: {error}", error=e))
            return
        self.refresh()
        first = ntr("Imported {n} signature", "Imported {n} signatures", imported)
        second = ntr("{n} was already there", "{n} were already there", present)
        QMessageBox.information(self, tr("Import Signatures"), tr("{imported}, {present}.", imported=first, present=second))

    def delete_selected(self) -> None:
        signature = self.selected()
        if signature is None:
            return
        answer = QMessageBox.question(
            self, tr("Delete"),
            tr("Delete this signature?") if signature.kind is Kind.SIGNATURE else tr("Delete these initials?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._store.delete(signature)
            self.refresh()
