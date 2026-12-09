import os
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, QEventLoop, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPixmap
from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QSpinBox,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from piedf import certificates, data_import, fonts, i18n, paths
from piedf.about_dialog import AboutDialog
from piedf.certificates_dialog import DEFAULT_KEY, CertificatesDialog, ask_foreign, import_certificate
from piedf.annotations import (
    COLORS,
    DEFAULT_DRAW,
    DEFAULT_STYLE,
    ERASER,
    FONT_LABELS,
    HIGHLIGHTER,
    HIGHLIGHTER_COLORS,
    MAX_SIZE,
    MIN_SIZE,
    PEN,
    PEN_COLORS,
    PEN_WIDTHS,
    TOOL_LABELS,
    Annotations,
)
from piedf.document import OpenError, PasswordRequired, PdfDocument, TextBox, open_document
from piedf.external import open_external
from piedf.forms import FormValues
from piedf.i18n import ntr, tr
from piedf.locking import LockDialog, SealCheckJob, SealJob, SignDialog, SignJob, ask_seal_name
from piedf.smartcard import SMARTCARD, CardChoice
from piedf.smartcard_dialog import ask_card
from piedf.page_ops import MAIN, PageRef
from piedf.page_organizer import PageJob, PageOrganizer, open_with_password, run_with_progress
from piedf.placements import Placements
from piedf.positions import Positions
from piedf.printing import NO_PRINT_MESSAGE, PrintJob, PrintOptions, PrintOptionsDialog, can_print, print_source, remove_quietly, selected_pages
from piedf.renderer import Renderer
from piedf.sealing import (
    ALREADY_SIGNED, CHECKING_TEXT, FOREIGN, INTACT, LOCKED_TIP, TIMESTAMP_FAILED, TMP_SUFFIX, TSA_URL, Appearance,
    default_name, describe, SignatureInfo, has_signatures, identity_state, seal_dir,
)
from piedf.search_bar import SearchBar
from piedf.sidebar import PAGES_TAB, SIGNATURES_TAB, TOC_TAB, Sidebar
from piedf.signature_dialog import SignatureDialog
from piedf.signature_manager import SignatureManager, choose_data_folder, thumbnail_pixmap
from piedf.signatures import Kind, Signature, SignatureStore
from piedf.viewer import BOX_FONTS, FitMode, PdfView
from piedf.writer import SaveError, has_digital_signatures, save_with_signatures

MAX_RECENT = 10
MAX_RECENT_FONTS = 5
MISSING_FONT_ROLE = Qt.ItemDataRole.UserRole + 1  # voce del font di una casella che qui non è installato
FONTS_RETRY_MS = 200  # l'elenco dei font lo legge un processo: finché non è pronto ci sono solo i tre standard
FONTS_LOADING = tr("Loading fonts…")
POSITION_SAVE_MS = 30_000
FIT_NAMES = {FitMode.WIDTH: "width", FitMode.PAGE: "page", FitMode.NONE: None}
FIT_LABELS = {FitMode.WIDTH: tr("Fit Width"), FitMode.PAGE: tr("Fit Page")}
ZOOM_PRESETS = [50, 75, 100, 125, 150, 200, 300, 400]
MENU_THUMB = QSize(160, 52)
PLACING_HINT = tr("Click to place the signature · Esc to cancel")
TEXT_HINT = tr("Click on the page to type · Esc to cancel")
DATE_HINT = tr("Click on the page to insert the date · Esc to cancel")
DRAW_HINT = tr("Drag on the page to draw · Esc to finish")
ERASER_HINT = tr("Click or drag over a stroke to erase it · Esc to finish")
COPY_HINT = tr("Copying text…")
COPY_DIALOG_MS = 500  # una copia che dura di più mostra l'avanzamento, con Annulla
ALIGN_LABELS = [tr("Left"), tr("Center"), tr("Right")]
FORM_MESSAGE = tr("This document contains fillable fields.")
NOT_INSTALLED = tr("{} (not installed)")
FONT_FALLBACK = tr("The font “{}” is not installed and does not have all the characters of the text: the box "
    "uses Helvetica.")
XFA_MESSAGE = tr("This form uses a technology (XFA) that PieDF does not support: the fields cannot be filled in.")
MAX_HISTORY = 50
SIDEBAR_WIDTH = 220  # px logici, larghezza del pannello laterale la prima volta
SAVE_FIRST = tr("Save or discard the changes before organizing the pages.")
# Modalità firma (#74): PDF con firme digitali, non bloccato.
SIGNED_TIP = tr("The document has digital signatures: this change would invalidate them")
SIGNING_TEXT = tr("This document already has {}: you can fill in the fields and add your digital signature.")
ASK_VISIBLE = (tr("Do you want the digital signature to have a visible signature too? Place it on the "
    "document, then choose Sign Digitally again."))
CHOOSE_VISIBLE = tr("Select the visual signature to link to the digital signature.")
SEAL_BAR_STYLE = "#seal_bar { background: #e8f0fe; border-bottom: 1px solid #c6d4f0; }"
SEAL_BAR_ALERT = "#seal_bar { background: #fde7e7; border-bottom: 1px solid #f0b4b4; } #seal_bar QLabel { color: #b3261e; }"


class ThumbnailItem(QLabel):
    """Voce del menu Firma: solo la miniatura (un'icona di QMenu sarebbe troppo piccola)."""

    clicked = Signal()

    def __init__(self, signature: Signature) -> None:
        super().__init__()
        self.setPixmap(thumbnail_pixmap(signature.image(), MENU_THUMB))
        self.setToolTip(signature.kind.label)
        self.setMargin(3)
        self.setStyleSheet("QLabel:hover { background: palette(highlight); }")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


# «Firma con»: sigillo personale non ancora creato e preferenza della smart card (#76).
PERSONAL = "personal"
SMARTCARD_KEY = "smartcard/preferred"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.resize(1000, 800)
        self.setAcceptDrops(True)

        self._settings = paths.settings()
        self._positions = Positions(paths.data_dir() / "posizioni.json")
        self.signatures = SignatureStore()
        self.placements = Placements(self)
        self.placements.changed.connect(self._update_title)
        self.placements.undo_stack.cleanChanged.connect(self._update_enabled)
        # Stesso stack delle firme: annulla/ripeti e "modificato" valgono per tutto.
        self.forms = FormValues(self.placements.undo_stack, self)
        self.annotations = Annotations(self.placements.undo_stack, self)
        self._path: str | None = None
        self._password: str | None = None
        self._save_path: str | None = None  # dove scrive "Salva"; None finché non si è salvato
        # Dopo "Organizza pagine" il documento aperto è un temporaneo: `_original` è il file
        # da cui viene (nome nel titolo e proposto al salvataggio). Non None = pagine da salvare.
        self._original: str | None = None
        self._temps: list[str] = []  # temporanei delle pagine, da cancellare quando non servono più
        self._page_job: PageJob | None = None
        self._seal_job: SealJob | None = None
        # Documento con una firma di certificazione DocMDP 1 (#71): si legge soltanto.
        self._locked = False
        # Documento con firme digitali, non bloccato (#74): si compilano i campi e si firma
        # soltanto con Firma digitalmente (`_sign_blocked` disattivate).
        self._signing = False
        self._job_ok = False  # l'ultimo sigillo o firma digitale è riuscito (per `_confirm_discard`)
        self._seal_check: SealCheckJob | None = None
        self._gen = 0
        # Cronologia dei link interni: posizioni (pagina, y in punti) come scroll_position.
        self._back: list[tuple[int, float]] = []
        self._forward: list[tuple[int, float]] = []
        self._print_job: PrintJob | None = None
        self._copy_done = (0, 0)  # pagine lette e da leggere dalla copia in corso
        # Copia del testo in corso (#49): avanzamento, mostrato dopo COPY_DIALOG_MS.
        self._copy_dialog: QProgressDialog | None = None
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(COPY_DIALOG_MS)
        self._copy_timer.timeout.connect(self._show_copy_dialog)

        self._renderer = Renderer(self)
        self._renderer.failed.connect(self._on_render_failed)
        self.view = PdfView(self._renderer)
        self.view.page_changed.connect(self._on_page_changed)
        self.view.zoom_changed.connect(self._on_zoom_changed)
        self.view.placing_changed.connect(self._on_placing_changed)
        self.view.link_goto.connect(self._follow_link)
        self.view.link_uri.connect(self._open_uri)
        self.view.set_placements(self.placements)
        self.view.set_forms(self.forms)
        self.view.set_annotations(self.annotations)
        self.view.text_tool_changed.connect(self._on_text_tool_changed)
        self.view.text_box_changed.connect(self._update_text_bar)
        self.view.text_style = self._text_style()
        self.view.draw_style = self._draw_style()
        self.view.draw_tool_changed.connect(self._on_draw_tool_changed)
        self.view.copy_busy.connect(self._on_copy_busy)
        self.view.copy_progress.connect(self._on_copy_progress)
        self.view.copy_failed.connect(self._on_copy_failed)
        self.view.font_fallback.connect(lambda family: self.statusBar().showMessage(FONT_FALLBACK.format(family), 10_000))
        self.view.set_highlight(self._settings.value("highlight_fields", True, type=bool))
        self.search_bar = SearchBar(self.view, self._renderer, self.annotations)
        self.search_bar.show_hit.connect(self._show_search_hit)
        self.search_bar.toggled.connect(self._place_text_bar)
        self._build_form_bar()
        self._build_seal_bar()
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.seal_bar)
        layout.addWidget(self.form_bar)
        layout.addWidget(self.view)
        self.setCentralWidget(central)

        self.sidebar = Sidebar(self._renderer, self)
        self.sidebar.page_clicked.connect(self._go_to_thumbnail)
        self.sidebar.toc_clicked.connect(lambda page, y: self._follow_link(page, self.view.view_y(page, y)))
        self.sidebar.signatures.signature_clicked.connect(self._go_to_signature)
        self.sidebar.signatures.save_requested.connect(self.save_signed_version)
        self.view.rotation_changed.connect(self._on_rotation_changed)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.sidebar)
        # Firme digitali del documento (#73): risultati della verifica e nota nella barra di stato.
        self._signatures: list[SignatureInfo] = []
        self.signatures_note = QLabel()
        self.signatures_note.setTextFormat(Qt.TextFormat.RichText)
        self.signatures_note.linkActivated.connect(lambda _: self.show_signatures())
        self.statusBar().addPermanentWidget(self.signatures_note)
        self.signatures_note.hide()

        # Se il programma si blocca, la posizione di lettura si perde al massimo per questo intervallo.
        self._position_timer = QTimer(self)
        self._position_timer.timeout.connect(lambda: self._save_position(force=False))
        self._position_timer.start(POSITION_SAVE_MS)

        self._build_actions()
        self._build_menu()
        self._build_toolbar()
        self._build_text_bar()
        self._restore_sidebar()
        self._update_title()
        self._update_enabled()

    # --- Costruzione UI ---------------------------------------------------------------

    def _action(self, text: str, slot, shortcuts=()) -> QAction:
        action = QAction(text, self)
        action.setShortcuts([QKeySequence(s) for s in shortcuts])
        action.triggered.connect(slot)
        self.addAction(action)  # le scorciatoie funzionano anche a toolbar nascosta
        return action

    def _build_actions(self) -> None:
        self.act_open = self._action(tr("&Open…"), self._choose_file, [QKeySequence.StandardKey.Open])
        self.act_save = self._action(tr("&Save"), self.save, [QKeySequence.StandardKey.Save])
        self.act_save_as = self._action(tr("Save &As…"), self.save_as, ["Ctrl+Shift+S"])
        self.act_lock = self._action(tr("Save and &Lock…"), self.save_and_lock)
        self.act_sign_digital = self._action(tr("Sign &Digitally…"), self.sign_digitally)
        self.act_print = self._action(tr("&Print…"), self.print_document, [QKeySequence.StandardKey.Print])
        self.act_close = self._action(tr("&Close"), self.close_document, ["Ctrl+W"])
        # StandardKey.Quit non ha una scorciatoia su Windows.
        self.act_quit = self._action(tr("E&xit"), self.close, ["Ctrl+Q"])

        self.act_zoom_in = self._action(tr("Zoom &In"), self.view.zoom_in, ["Ctrl++", "Ctrl+="])
        self.act_zoom_out = self._action(tr("Zoom &Out"), self.view.zoom_out, ["Ctrl+-"])
        self.act_actual = self._action(tr("&Actual Size"), lambda: self.view.set_zoom(1.0), ["Ctrl+1"])
        self.act_fit_page = self._action(
            tr("Fit &Page"), lambda: self.view.set_fit_mode(FitMode.PAGE), ["Ctrl+0"]
        )
        self.act_fit_width = self._action(
            tr("Fit &Width"), lambda: self.view.set_fit_mode(FitMode.WIDTH), ["Ctrl+2"]
        )
        self.act_prev = self._action(
            tr("&Previous Page"), lambda: self.view.go_to_page(self.view.current_page - 1), ["Ctrl+PgUp"]
        )
        self.act_next = self._action(
            tr("&Next Page"), lambda: self.view.go_to_page(self.view.current_page + 1), ["Ctrl+PgDown"]
        )
        self.act_goto = self._action(tr("&Go to Page…"), self._focus_page_box, ["Ctrl+G"])
        self.act_back = self._action(tr("&Back"), self.go_back, ["Alt+Left"])
        # Single keys as in the web app (T, D, S, P, Shift+P): Qt gives them to a text field that
        # has the focus (page number, in-place editor), so they work only when nobody is typing.
        self.act_text = self._action(tr("Add &Text"), self.view.start_text_tool, ["Ctrl+T", "T"])
        self.act_date = self._action(
            tr("Add &Date"), lambda: self.view.start_text_tool(QDate.currentDate().toString("dd/MM/yyyy")), ["D"]
        )
        self.act_forward = self._action(tr("F&orward"), self.go_forward, ["Alt+Right"])
        self.act_find = self._action(tr("&Find…"), self.search_bar.open_bar, [QKeySequence.StandardKey.Find])
        self.act_find_next = self._action(tr("Find &Next"), self.search_bar.next, ["F3"])
        self.act_find_prev = self._action(tr("Find &Previous"), self.search_bar.previous, ["Shift+F3"])
        # Disegna: accende l'ultimo strumento usato, o lo spegne (come Esc).
        self.act_draw = self._action(tr("&Draw"), self._toggle_draw, ["Ctrl+D"])
        self.act_draw.setCheckable(True)
        self.draw_actions = {}
        self._draw_group = QActionGroup(self)
        self._draw_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        for tool, label in TOOL_LABELS.items():
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked, t=tool: self.set_draw_tool(t if checked else None))
            self._draw_group.addAction(action)
            self.addAction(action)  # the shortcuts work with the menu closed
            self.draw_actions[tool] = action
        self.draw_actions[PEN].setShortcut(QKeySequence("P"))
        self.draw_actions[HIGHLIGHTER].setShortcut(QKeySequence("Shift+P"))
        # S: the Sign menu of the toolbar (saved signatures, new signature or initials).
        self.act_sign_menu = self._action(tr("&Insert Signature"), self._show_sign_menu, ["S"])

        self.act_organize = self._action(tr("&Organize Pages…"), lambda: self.organize_pages(), ["Ctrl+Shift+O"])
        self.act_merge = self._action(tr("&Merge PDFs…"), self.merge_files)
        self.act_rotate_left = self._action(tr("Rotate Current Page &Left"), lambda: self.rotate_current(-90))
        self.act_rotate_right = self._action(tr("Rotate Current Page &Right"), lambda: self.rotate_current(90))
        # Solo a schermo: il file non cambia (al contrario di "Ruota pagina corrente").
        self.act_view_right = self._action(tr("&Rotate View Right"), lambda: self.view.rotate_view(90), ["Ctrl+Shift++"])
        self.act_view_left = self._action(tr("Rotate View &Left"), lambda: self.view.rotate_view(-90), ["Ctrl+Shift+-"])
        self.act_sidebar = self._action(tr("Side &Panel"), self._set_sidebar, ["F4"])
        self.act_sidebar.setCheckable(True)

        # Il testo segue l'ultimo comando: "Annulla spostamento firma".
        stack = self.placements.undo_stack
        self.act_undo = stack.createUndoAction(self, tr("Undo"))
        self.act_undo.setShortcuts([QKeySequence("Ctrl+Z")])
        self.act_redo = stack.createRedoAction(self, tr("Redo"))
        self.act_redo.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.addAction(self.act_undo)
        self.addAction(self.act_redo)
        self.act_copy = self._action(tr("&Copy"), self.copy_text, [QKeySequence.StandardKey.Copy])
        self.act_select_all = self._action(tr("Select &All"), self.select_all_text, [QKeySequence.StandardKey.SelectAll])

        self._doc_actions = [
            self.act_save_as, self.act_lock, self.act_sign_digital, self.act_print, self.act_close, self.act_zoom_in, self.act_zoom_out, self.act_actual,
            self.act_fit_page, self.act_fit_width, self.act_prev, self.act_next, self.act_goto,
            self.act_text, self.act_date, self.act_organize, self.act_rotate_left, self.act_rotate_right,
            self.act_find, self.act_find_next, self.act_find_prev,
            self.act_draw, *self.draw_actions.values(), self.act_copy, self.act_select_all,
            self.act_view_right, self.act_view_left,
        ]

    def _build_menu(self) -> None:
        file_menu = self.menuBar().addMenu(tr("&File"))
        self._file_menu = file_menu
        file_menu.addAction(self.act_open)
        self._recent_menu = file_menu.addMenu(tr("&Recent Files"))
        self._recent_menu.aboutToShow.connect(self._fill_recent_menu)
        file_menu.addSeparator()
        file_menu.addAction(self.act_save)
        file_menu.addAction(self.act_save_as)
        file_menu.addAction(self.act_lock)
        file_menu.addAction(self.act_sign_digital)
        file_menu.addSeparator()
        file_menu.addAction(self.act_print)
        file_menu.addSeparator()
        file_menu.addAction(self.act_close)
        file_menu.addSeparator()
        file_menu.addAction(self.act_quit)

        edit_menu = self.menuBar().addMenu(tr("&Edit"))
        edit_menu.addAction(self.act_undo)
        edit_menu.addAction(self.act_redo)
        edit_menu.addSeparator()
        edit_menu.addAction(self.act_copy)
        edit_menu.addAction(self.act_select_all)
        edit_menu.addSeparator()
        edit_menu.addAction(self.act_find)
        edit_menu.addAction(self.act_find_next)
        edit_menu.addAction(self.act_find_prev)

        view_menu = self.menuBar().addMenu(tr("&View"))
        view_menu.addAction(self.act_sidebar)
        view_menu.addSeparator()
        for action in (self.act_zoom_in, self.act_zoom_out, self.act_actual):
            view_menu.addAction(action)
        view_menu.addSeparator()
        view_menu.addAction(self.act_fit_page)
        view_menu.addAction(self.act_fit_width)
        view_menu.addSeparator()
        view_menu.addAction(self.act_view_right)
        view_menu.addAction(self.act_view_left)
        view_menu.addSeparator()
        for action in (self.act_prev, self.act_next, self.act_goto):
            view_menu.addAction(action)
        view_menu.addSeparator()
        view_menu.addAction(self.act_back)
        view_menu.addAction(self.act_forward)
        view_menu.addSeparator()
        self._build_language_menu(view_menu)

        pages_menu = self.menuBar().addMenu(tr("&Pages"))
        self._pages_menu = pages_menu
        pages_menu.addAction(self.act_organize)
        pages_menu.addAction(self.act_merge)
        pages_menu.addSeparator()
        pages_menu.addAction(self.act_rotate_left)
        pages_menu.addAction(self.act_rotate_right)

        sign_menu = self.menuBar().addMenu(tr("&Tools"))
        self._tools_menu = sign_menu
        self._insert_sign_menu = sign_menu.addMenu(tr("&Insert Signature"))
        self._insert_sign_menu.aboutToShow.connect(lambda: self._fill_sign_menu(self._insert_sign_menu))
        sign_menu.addSeparator()
        sign_menu.addAction(tr("Create &Signature…"), lambda: self.create_signature(Kind.SIGNATURE))
        sign_menu.addAction(tr("Create &Initials…"), lambda: self.create_signature(Kind.INITIALS))
        sign_menu.addSeparator()
        sign_menu.addAction(tr("&Manage Signatures…"), self.manage_signatures)
        sign_menu.addAction(tr("&Certificates…"), self.manage_certificates)
        sign_menu.addSeparator()
        sign_menu.addAction(self.act_text)
        sign_menu.addAction(self.act_date)
        sign_menu.addSeparator()
        self._build_draw_menu()
        sign_menu.addAction(self.act_draw)
        sign_menu.addMenu(self.draw_menu)

        help_menu = self.menuBar().addMenu(tr("&Help"))
        help_menu.addAction(tr("&About PieDF…"), lambda: AboutDialog(self).exec())

    def _build_language_menu(self, parent: QMenu) -> None:
        """View › Language (#65): automatic (the system language) or one of the dictionaries in
        `piedf/locales`. Saved in `settings.ini` (`ui/language`), applied at the next start."""
        menu = parent.addMenu(tr("&Language"))
        self.language_menu = menu
        group = QActionGroup(self)
        saved = str(self._settings.value(i18n.SETTING, i18n.AUTO))
        choices = [(i18n.AUTO, tr("Automatic (system language)"))] + list(i18n.available().items())
        for code, name in choices:
            action = QAction(name, self)
            action.setCheckable(True)
            action.setData(code)
            action.setChecked(code == saved or (code == i18n.AUTO and saved not in i18n.available()))
            action.triggered.connect(lambda _=False, c=code: self.set_language(c))
            group.addAction(action)
            menu.addAction(action)
            if code == i18n.AUTO:
                menu.addSeparator()

    def set_language(self, code: str) -> None:
        """Saves the interface language; it applies from the next start."""
        if code == str(self._settings.value(i18n.SETTING, i18n.AUTO)):
            return
        self._settings.setValue(i18n.SETTING, code)
        self._settings.sync()
        if i18n.resolve(code, use_env=False) != i18n.language():
            self.statusBar().showMessage(tr("The new language will be used the next time PieDF starts."), 10000)

    def _build_toolbar(self) -> None:
        bar = QToolBar(tr("Tools"))
        bar.setMovable(False)
        bar.setFloatable(False)
        # Finché non ci sono icone (#8), i simboli ◀ ▶ − + vanno ingranditi per essere leggibili.
        bar.setStyleSheet("QToolButton { font-size: 15px; padding: 2px 8px; }")
        self.addToolBar(bar)

        bar.addAction(self.act_open)
        bar.addAction(self.act_save)
        bar.addAction(self.act_print)
        bar.addSeparator()

        self.act_prev.setIconText("◀")
        self.act_next.setIconText("▶")
        bar.addAction(self.act_prev)
        self._page_box = QSpinBox()
        self._page_box.setKeyboardTracking(False)
        self._page_box.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._page_box.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self._page_box.setMinimumWidth(56)
        self._page_box.valueChanged.connect(lambda v: self.view.go_to_page(v - 1))
        bar.addWidget(self._page_box)
        self._page_total = QLabel(" / 0 ")
        bar.addWidget(self._page_total)
        bar.addAction(self.act_next)
        bar.addSeparator()

        self.act_zoom_out.setIconText("−")
        self.act_zoom_in.setIconText("+")
        bar.addAction(self.act_zoom_out)
        self._zoom_box = QComboBox()
        self._zoom_box.setEditable(True)
        self._zoom_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._zoom_box.setMinimumWidth(140)
        self._zoom_box.addItems(list(FIT_LABELS.values()) + [f"{z}%" for z in ZOOM_PRESETS])
        self._zoom_box.activated.connect(lambda _: self._apply_zoom_text(self._zoom_box.currentText()))
        self._zoom_box.lineEdit().returnPressed.connect(
            lambda: self._apply_zoom_text(self._zoom_box.lineEdit().text())
        )
        bar.addWidget(self._zoom_box)
        bar.addAction(self.act_zoom_in)
        bar.addSeparator()

        self._sign_menu = QMenu(self)
        self._sign_menu.aboutToShow.connect(lambda: self._fill_sign_menu(self._sign_menu))
        self.sign_button = QToolButton()
        self.sign_button.setText(tr("Sign ▾"))
        self.sign_button.setToolTip(tr("Put a signature on the document"))
        self.sign_button.setMenu(self._sign_menu)
        self.sign_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        # La freccia è già nel testo.
        self.sign_button.setStyleSheet("QToolButton::menu-indicator { image: none; }")
        bar.addWidget(self.sign_button)
        self.act_text.setIconText("T")
        self.act_text.setToolTip(tr("Add text (Ctrl+T)"))
        self.act_date.setIconText(tr("Date"))
        self.act_date.setToolTip(tr("Add today's date"))
        bar.addAction(self.act_text)
        bar.addAction(self.act_date)
        # Clic sul pulsante: accende o spegne il disegno; la freccia apre strumenti e colori.
        self.draw_button = QToolButton()
        self.draw_button.setDefaultAction(self.act_draw)
        self.draw_button.setToolTip(tr("Draw freehand: pen, highlighter, eraser (Ctrl+D)"))
        self.draw_button.setMenu(self.draw_menu)
        self.draw_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addWidget(self.draw_button)

        self._doc_widgets = [self._page_box, self._zoom_box, self.sign_button, self.draw_button]
        # Disattivati con il documento bloccato (#71), con il loro tooltip da rimettere dopo.
        self._lockable = [
            self.act_save, self.act_lock, self.act_sign_digital, self.act_text, self.act_date, self.act_draw,
            *self.draw_actions.values(), self.act_organize, self.act_merge, self.act_rotate_left, self.act_rotate_right,
            self._insert_sign_menu.menuAction(), self.sign_button, self.draw_button,
        ]
        # Disattivati nella modalità firma (#74): cambierebbero il contenuto firmato.
        self._sign_blocked = [
            self.act_save, self.act_lock, self.act_text, self.act_date, self.act_draw, *self.draw_actions.values(),
            self.act_organize, self.act_merge, self.act_rotate_left, self.act_rotate_right, self.draw_button,
        ]
        # Solo i tooltip impostati apposta: "" rimette quello predefinito (il testo dell'azione).
        self._tips = {
            item: item.toolTip() if isinstance(item, QToolButton) or item.toolTip() != QAction(item.text()).toolTip() else ""
            for item in self._lockable
        }
        for menu in (self._file_menu, self._pages_menu, self._tools_menu, self.draw_menu):
            menu.setToolTipsVisible(True)  # mostra solo i tooltip impostati: «Il documento è bloccato»

    def _build_draw_menu(self) -> None:
        """Strumenti di disegno, colori e spessori: scegliere un colore accende il suo strumento."""
        menu = QMenu(tr("&Drawing Tools"), self)
        for action in self.draw_actions.values():
            menu.addAction(action)
        menu.addSeparator()
        self.draw_option_actions = {}
        for title, key, options, tool in (
            (tr("Pen Color"), "pen_color", PEN_COLORS, PEN),
            (tr("Pen Thickness"), "pen_width", PEN_WIDTHS, PEN),
            (tr("Highlighter Color"), "highlighter_color", HIGHLIGHTER_COLORS, HIGHLIGHTER),
        ):
            submenu = menu.addMenu(title)
            group = QActionGroup(self)
            for value, label in options.items():
                action = QAction(label, self)
                if key == "pen_width":
                    action.setText(tr("{label} ({value:g} pt)", label=label, value=value))
                else:
                    swatch = QPixmap(12, 12)
                    swatch.fill(QColor(value))
                    action.setIcon(QIcon(swatch))
                action.setCheckable(True)
                action.setChecked(self.view.draw_style[key] == value)
                action.triggered.connect(lambda _=False, k=key, v=value, t=tool: self.set_draw_option(k, v, t))
                group.addAction(action)
                submenu.addAction(action)
                self.draw_option_actions[(key, value)] = action
        self.draw_menu = menu

    def _draw_style(self) -> dict:
        """Strumento, colori e spessore del disegno, ricordati in settings.ini."""
        s = self._settings
        style = {
            "tool": s.value("draw/tool", DEFAULT_DRAW["tool"], type=str),
            "pen_color": s.value("draw/pen_color", DEFAULT_DRAW["pen_color"], type=str),
            "pen_width": s.value("draw/pen_width", DEFAULT_DRAW["pen_width"], type=float),
            "highlighter_color": s.value("draw/highlighter_color", DEFAULT_DRAW["highlighter_color"], type=str),
        }
        for key, options in (("tool", TOOL_LABELS), ("pen_color", PEN_COLORS), ("pen_width", PEN_WIDTHS),
                             ("highlighter_color", HIGHLIGHTER_COLORS)):
            if style[key] not in options:
                style[key] = DEFAULT_DRAW[key]
        return style

    def set_draw_tool(self, tool: str | None) -> None:
        if tool is None:
            self.view.cancel_draw_tool()
        else:
            self._settings.setValue("draw/tool", tool)
            self.view.draw_style["tool"] = tool
            self.view.start_draw_tool(tool)
        self._on_draw_tool_changed(self.view.draw_tool)  # anche se non è cambiato (es. nessun documento)

    def set_draw_option(self, key: str, value, tool: str) -> None:
        """Colore o spessore: diventa il default e accende lo strumento che lo usa."""
        self._settings.setValue(f"draw/{key}", value)
        self.view.draw_style[key] = value
        self.set_draw_tool(tool)

    def _show_sign_menu(self) -> None:
        if self.sign_button.isEnabled() and self.sign_button.isVisible():
            self.sign_button.showMenu()

    def _toggle_draw(self) -> None:
        if self.view.draw_tool is not None:
            self.set_draw_tool(None)
        else:
            self.set_draw_tool(self.view.draw_style["tool"])

    def _on_draw_tool_changed(self, tool) -> None:
        self._update_enabled()
        self.act_draw.setChecked(tool is not None)
        for name, action in self.draw_actions.items():
            action.setChecked(name == tool)
        if tool is not None:
            self.statusBar().showMessage(ERASER_HINT if tool == ERASER else DRAW_HINT)
        elif self.statusBar().currentMessage() in (DRAW_HINT, ERASER_HINT):
            self.statusBar().clearMessage()

    def _build_text_bar(self) -> None:
        """Proprietà della casella di testo: visibile solo con una casella selezionata o in modifica.

        Sta sopra la vista, in alto a destra: comparendo non sposta le pagine (né la casella
        che si sta trascinando).
        """
        bar = QToolBar(tr("Text"), self.view)
        bar.setObjectName("text_bar")
        bar.setStyleSheet("#text_bar { background: palette(window); border: 1px solid palette(mid); border-radius: 3px; }")
        self.text_bar = bar
        self.view.installEventFilter(self)
        # Senza focus: l'editor della casella resta attivo mentre si cambia il formato.
        self.font_box = QComboBox()
        self.font_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Larghezza fissa: senza, la combo misurerebbe ogni voce nel suo font.
        self.font_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.font_box.setMinimumContentsLength(16)
        self.font_box.setMaxVisibleItems(20)
        self.font_box.activated.connect(lambda _: self._choose_font(self.font_box.currentData()))
        # L'elenco dei font installati si chiede solo quando serve (`_request_fonts`): mai all'avvio.
        self._font_box_full = False
        self._fonts_timer = QTimer(self)
        self._fonts_timer.setSingleShot(True)
        self._fonts_timer.setInterval(FONTS_RETRY_MS)
        self._fonts_timer.timeout.connect(self._fill_font_box)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(fonts.shutdown)
        self._fill_font_box()
        bar.addWidget(self.font_box)
        self.size_box = QSpinBox()
        self.size_box.setRange(MIN_SIZE, MAX_SIZE)
        self.size_box.setSuffix(" pt")
        self.size_box.setKeyboardTracking(False)
        self.size_box.valueChanged.connect(lambda v: self._set_text_style(size=float(v)))
        bar.addWidget(self.size_box)
        self.color_box = QComboBox()
        self.color_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for color, label in COLORS.items():
            swatch = QPixmap(12, 12)
            swatch.fill(QColor(color))
            self.color_box.addItem(QIcon(swatch), label, color)
        self.color_box.activated.connect(lambda _: self._set_text_style(color=self.color_box.currentData()))
        bar.addWidget(self.color_box)
        group = QActionGroup(self)
        self.align_actions = []
        for align, label in enumerate(ALIGN_LABELS):
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, a=align: self._set_text_style(align=a))
            group.addAction(action)
            bar.addAction(action)
            self.align_actions.append(action)
        bar.hide()

    def _text_style(self) -> dict:
        """Formato delle prossime caselle, ricordato in settings.ini."""
        s = self._settings
        style = {
            "font": s.value("text/font", DEFAULT_STYLE["font"], type=str),
            "size": s.value("text/size", DEFAULT_STYLE["size"], type=float),
            "color": s.value("text/color", DEFAULT_STYLE["color"], type=str),
            "align": s.value("text/align", DEFAULT_STYLE["align"], type=int),
        }
        if not style["font"]:  # un font non più installato lo sostituisce la vista alla prossima casella
            style["font"] = DEFAULT_STYLE["font"]
        if style["color"] not in COLORS:
            style["color"] = DEFAULT_STYLE["color"]
        style["size"] = float(max(MIN_SIZE, min(MAX_SIZE, style["size"])))
        style["align"] = style["align"] if 0 <= style["align"] < 3 else 0
        return style

    def _fill_font_box(self) -> None:
        """Ultimi usati, poi Helvetica/Times/Courier, poi i font installati in ordine alfabetico,
        ognuno scritto nel suo font. Finché l'elenco non è pronto (processo di `fonts.request`)
        ci sono solo i tre standard con «Caricamento dei font…» e si riprova poco dopo."""
        combo = self.font_box
        ready = fonts.ready()
        loading = not ready and fonts.loading()
        self._font_box_full = ready
        families = []
        if ready:
            known = set(QFontDatabase.families())  # solo quelli che anche l'editor sa mostrare
            families = sorted((f for f in fonts.installed() if f in known and f not in FONT_LABELS), key=str.casefold)
        recent = [f for f in self._recent_fonts() if f in FONT_LABELS or f in families]
        combo.blockSignals(True)
        combo.clear()
        size = combo.font().pointSizeF()
        for group in (recent, list(FONT_LABELS), families):
            if group and combo.count():
                combo.insertSeparator(combo.count())
            for family in group:
                face, hint = BOX_FONTS.get(family, (family, QFont.StyleHint.AnyStyle))
                font = QFont(face)
                font.setStyleHint(hint)
                font.setPointSizeF(size)
                combo.addItem(FONT_LABELS.get(family, family), family)
                combo.setItemData(combo.count() - 1, font, Qt.ItemDataRole.FontRole)
        if loading:
            combo.insertSeparator(combo.count())
            combo.addItem(FONTS_LOADING)
            combo.model().item(combo.count() - 1).setEnabled(False)
        combo.blockSignals(False)
        if loading:
            self._fonts_timer.start()
        elif ready and self.text_bar.isVisible():
            self._update_text_bar(self.view.active_text_box)

    def _request_fonts(self) -> None:
        """L'elenco dei font installati serve: lo legge un processo a parte, la tendina si
        riempie quando arriva (Testo/Data, casella selezionata, documento con font non standard)."""
        fonts.request()
        if not self._font_box_full:
            self._fill_font_box()

    def _recent_fonts(self) -> list[str]:
        return [f for f in self._settings.value("text/recent_fonts", [], type=list) if f][:MAX_RECENT_FONTS]

    def _choose_font(self, family: str | None) -> None:
        if not family:
            return
        recent = [family] + [f for f in self._recent_fonts() if f != family]
        self._settings.setValue("text/recent_fonts", recent[:MAX_RECENT_FONTS])
        self._fill_font_box()
        self._set_text_style(font=family)

    def _set_text_style(self, **changes) -> None:
        for key, value in changes.items():
            self._settings.setValue(f"text/{key}", value)
        self.view.set_text_style(**changes)

    def _update_text_bar(self, box) -> None:
        if box is None:
            self.text_bar.hide()
            return
        self._request_fonts()
        for widget in (self.font_box, self.size_box, self.color_box):
            widget.blockSignals(True)
        combo = self.font_box
        for i in reversed(range(combo.count())):
            if combo.itemData(i, MISSING_FONT_ROLE):
                combo.removeItem(i)
        if combo.findData(box.font) < 0 and box.font not in FONT_LABELS:
            # Font della casella non installato qui: l'aspetto è quello incorporato nel file.
            combo.insertItem(0, NOT_INSTALLED.format(box.font) if fonts.ready() else box.font, box.font)
            combo.setItemData(0, True, MISSING_FONT_ROLE)
        combo.setCurrentIndex(max(0, combo.findData(box.font)))
        self.size_box.setValue(round(box.size))
        index = self.color_box.findData(box.color)
        self.color_box.setCurrentIndex(index)  # -1 = un colore non della lista (da un altro programma)
        for widget in (self.font_box, self.size_box, self.color_box):
            widget.blockSignals(False)
        self.align_actions[box.align if 0 <= box.align < 3 else 0].setChecked(True)
        self.text_bar.show()
        self.text_bar.raise_()
        self._place_text_bar()

    def _place_text_bar(self) -> None:
        """In alto a destra; con la barra di ricerca aperta, sotto di lei."""
        bar, viewport = self.text_bar, self.view.viewport()
        bar.adjustSize()
        x = viewport.x() + max(0, viewport.width() - bar.width() - 8)
        y = viewport.y() + 8
        if self.search_bar.isVisible():
            y = self.search_bar.geometry().bottom() + 5
        bar.move(x, y)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.view and event.type() == QEvent.Type.Resize:
            if self.search_bar.isVisible():
                self.search_bar.place()
            if self.text_bar.isVisible():
                self._place_text_bar()
        return super().eventFilter(obj, event)

    # --- Ricerca ----------------------------------------------------------------------

    def _show_search_hit(self, page: int, rect, first: bool) -> None:
        """Porta in vista un risultato; il primo salto di una ricerca si può annullare con Indietro."""
        if first:
            self._back = (self._back + [self.view.scroll_position()])[-MAX_HISTORY:]
            self._forward = []
            self._update_enabled()
        self.view.scroll_to_rect(page, rect)

    def keyPressEvent(self, event) -> None:
        # Esc arriva qui se la vista non lo usa (nessuno strumento, niente selezionato).
        if event.key() == Qt.Key.Key_Escape and self.search_bar.isVisible():
            self.search_bar.close_bar()
        else:
            super().keyPressEvent(event)

    def _build_form_bar(self) -> None:
        """Barra sottile sopra la vista, solo per i documenti con campi compilabili."""
        self.form_bar = QFrame()
        self.form_bar.setObjectName("form_bar")
        self.form_bar.setStyleSheet("#form_bar { background: #e8f0fe; border-bottom: 1px solid #c6d4f0; }")
        layout = QHBoxLayout(self.form_bar)
        layout.setContentsMargins(8, 3, 8, 3)
        self.form_label = QLabel(FORM_MESSAGE)
        layout.addWidget(self.form_label)
        layout.addStretch()
        self.highlight_button = QPushButton(tr("Highlight Fields"))
        self.highlight_button.setCheckable(True)
        self.highlight_button.setChecked(self._settings.value("highlight_fields", True, type=bool))
        self.highlight_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.highlight_button.toggled.connect(self._set_highlight)
        layout.addWidget(self.highlight_button)
        self.form_bar.hide()

    def _set_highlight(self, on: bool) -> None:
        self._settings.setValue("highlight_fields", on)
        self.view.set_highlight(on)

    def _build_seal_bar(self) -> None:
        """Barra sopra la vista con lo stato del sigillo, solo per i documenti bloccati (#71)."""
        self.seal_bar = QFrame()
        self.seal_bar.setObjectName("seal_bar")
        self.seal_bar.setStyleSheet(SEAL_BAR_STYLE)
        layout = QHBoxLayout(self.seal_bar)
        layout.setContentsMargins(8, 3, 8, 3)
        self.seal_label = QLabel()
        self.seal_label.setWordWrap(True)
        self.seal_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.seal_label, 1)
        self.seal_bar.hide()

    def _show_seal(self, text: str | None, alert: bool = False) -> None:
        if text is None:
            self.seal_bar.hide()
            return
        self.seal_label.setText(text)
        self.seal_bar.setStyleSheet(SEAL_BAR_ALERT if alert else SEAL_BAR_STYLE)
        self.seal_bar.show()

    def _check_seal(self, doc: PdfDocument | None) -> None:
        """Documento bloccato: sola lettura subito (controllo rapido di `open_document`). Con un
        sigillo o firme digitali (#73) una sola verifica in un processo a parte, che riempie sia
        la barra del sigillo sia la scheda Firme; il risultato di un documento non più aperto si
        scarta. Senza firme nessun processo."""
        if self._seal_check is not None:
            self._seal_check.cancel()
            self._seal_check.deleteLater()
            self._seal_check = None
        self._locked = doc is not None and doc.certified
        self.view.set_read_only(self._locked)
        count = doc.signatures if doc is not None else 0
        self._signing = count > 0 and not self._locked
        self.view.set_sign_mode(self._signing)
        self._signatures = []
        self.sidebar.set_signatures_tab(count > 0)
        self._show_signature_count(count)
        if self._locked:
            self._show_seal(CHECKING_TEXT)
        elif self._signing:
            self._show_seal(SIGNING_TEXT.format(ntr("{n} digital signature", "{n} digital signatures", count)))
        else:
            self._show_seal(None)
        if not self._locked and not count:
            return
        job = SealCheckJob(self._path, self._password, seal_dir(paths.data_dir()), self)
        self._seal_check = job
        gen = self._gen

        def done(status, signatures) -> None:
            if job is not self._seal_check or gen != self._gen:
                return
            self._seal_check = None
            job.deleteLater()
            if self._locked:
                if status is None:
                    self._show_seal(None)
                else:
                    self._show_seal(describe(status), alert=status.state != INTACT)
            if count:
                self._signatures = signatures or []
                self.sidebar.signatures.set_signatures(signatures)

        job.finished.connect(done)
        job.start()

    def _show_signature_count(self, count: int) -> None:
        """«Questo documento ha N firme digitali · Mostra» nella barra di stato (#73)."""
        if not count:
            self.signatures_note.hide()
            return
        what = ntr("{n} digital signature", "{n} digital signatures", count)
        self.signatures_note.setText(tr('This document has {what} · <a href="show">Show</a>', what=what))
        self.signatures_note.show()

    def show_signatures(self) -> None:
        """Apre il pannello laterale sulla scheda Firme."""
        if not self.sidebar.tabs.isTabVisible(SIGNATURES_TAB):
            return
        self._set_sidebar(True)
        self.sidebar.tabs.setCurrentIndex(SIGNATURES_TAB)

    def _go_to_signature(self, index: int) -> None:
        """Clic su una firma visibile della scheda Firme: la vista va al suo campo."""
        if not 0 <= index < len(self._signatures):
            return
        info = self._signatures[index]
        if info.page < 0 or info.rect is None:
            return
        self._back = (self._back + [self.view.scroll_position()])[-MAX_HISTORY:]
        self._forward = []
        x0, y0, x1, y1 = info.rect
        self.view.scroll_to_rect(info.page, QRectF(x0, y0, x1 - x0, y1 - y0))
        self._update_enabled()

    def save_signed_version(self, index: int) -> bool:
        """«Salva la versione firmata…»: i byte del file fino alla fine della revisione coperta
        dalla firma `index` (/ByteRange), cioè esattamente quello che è stato firmato."""
        if self._path is None or not 0 <= index < len(self._signatures):
            return False
        end = self._signatures[index].end
        src = Path(self._shown_path())
        proposed = str(src.with_name(f"{src.stem}_versione_firmata_{index + 1}.pdf"))
        dest, _ = QFileDialog.getSaveFileName(self, tr("Save the Signed Version"), proposed, tr("PDF documents (*.pdf)"))
        if not dest:
            return False
        if not Path(dest).suffix:
            dest += ".pdf"
        dest = os.path.abspath(dest)
        if os.path.normcase(dest) in (os.path.normcase(self._path), os.path.normcase(str(src))):
            QMessageBox.warning(self, tr("Save the Signed Version"),
                                tr("This is the open document: choose another name for the "
                                    "signed version."))
            return False
        tmp = dest + TMP_SUFFIX
        try:
            with open(self._path, "rb") as f:
                data = f.read(end) if end > 0 else b""
            if not end or len(data) != end:
                raise OSError(tr("the signed revision is not in the file"))
            with open(tmp, "wb") as out:
                out.write(data)
            os.replace(tmp, dest)
        except OSError as e:
            remove_quietly(tmp)
            QMessageBox.critical(
                self, tr("Save Failed"),
                tr("Unable to write “{name}”.\n\nThe folder may not be writable, or the file is open in another program."
                   "\n\nDetails: {error}", name=Path(dest).name, error=e),
            )
            return False
        self.statusBar().showMessage(tr("Signed version saved in {name}", name=Path(dest).name), 10000)
        return True

    def _update_form_bar(self, doc: PdfDocument | None) -> None:
        if doc is not None and doc.certified:
            self.form_bar.hide()  # bloccato: i campi non si compilano
        elif doc is not None and doc.xfa:
            self.form_label.setText(XFA_MESSAGE)
            self.highlight_button.hide()
            self.form_bar.show()
        elif doc is not None and any(f.fillable for f in doc.fields):
            self.form_label.setText(FORM_MESSAGE)
            self.highlight_button.show()
            self.form_bar.show()
        else:
            self.form_bar.hide()

    def _update_enabled(self) -> None:
        has_doc = self._path is not None
        for item in self._doc_actions + self._doc_widgets:
            item.setEnabled(has_doc)
        self.act_save.setEnabled(has_doc and self.modified)
        self._insert_sign_menu.menuAction().setEnabled(has_doc)
        self.act_back.setEnabled(has_doc and bool(self._back))
        self.act_forward.setEnabled(has_doc and bool(self._forward))
        self.act_merge.setEnabled(True)
        # Documento bloccato: si legge soltanto (Salva con nome scrive una copia identica).
        for item in self._lockable:
            signed = self._signing and item in self._sign_blocked
            if self._locked or signed:
                item.setEnabled(False)
            item.setToolTip(LOCKED_TIP if self._locked else SIGNED_TIP if signed else self._tips[item])
        # La vista si ruota solo senza firme, campi, caselle o tratti da salvare e senza strumenti
        # attivi: con la vista ruotata il documento si legge soltanto. Raddrizzarla si può sempre.
        tool = self.view.placing or self.view.text_tool or self.view.draw_tool is not None
        can_rotate = has_doc and (self.view.rotation != 0 or not (self.placements.modified or tool))
        self.act_view_right.setEnabled(can_rotate)
        self.act_view_left.setEnabled(can_rotate)

    @property
    def modified(self) -> bool:
        """Firme, campi o pagine da salvare."""
        return self.placements.modified or self._original is not None

    def _shown_path(self) -> str:
        """Il file che l'utente conosce: l'originale se il documento aperto è un temporaneo."""
        return self._original or self._path

    def _update_title(self) -> None:
        if self._path:
            star = "* " if self.modified else ""
            self.setWindowTitle(f"{star}{Path(self._shown_path()).name} – PieDF")
        else:
            self.setWindowTitle("PieDF")

    # --- Apertura file ----------------------------------------------------------------

    def _choose_file(self) -> None:
        start = str(Path(self._path).parent) if self._path else ""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Open PDF"), start, tr("PDF documents (*.pdf);;All files (*)")
        )
        if path:
            self.open_file(path)

    def open_file(self, path: str, password: str | None = None) -> bool:
        path = os.path.abspath(path)
        name = Path(path).name
        while True:
            try:
                doc = open_document(path, password)
                break
            except PasswordRequired as e:
                prompt = tr("Wrong password, try again:") if e.wrong else tr("“{name}” is password protected:", name=name)
                password, ok = QInputDialog.getText(
                    self, tr("Protected Document"), prompt, QLineEdit.EchoMode.Password
                )
                if not ok:
                    return False
            except OpenError as e:
                QMessageBox.critical(
                    self,
                    tr("Unable to Open the File"),
                    tr("PieDF cannot open “{name}”.\n\nThe file may not be a PDF, or it may be "
                        "too damaged.\n\nDetails: {error}", name=name, error=e),
                )
                self._remove_recent(path)
                return False

        if not self._confirm_discard():
            return False
        self._save_position()
        self._set_document(path, doc)
        self._add_recent(path)
        self._restore_position(path, len(doc.page_sizes))
        self.view.setFocus()
        if doc.repaired:
            self.statusBar().showMessage(tr("The file was damaged and has been repaired for reading."), 10000)
        else:
            self.statusBar().clearMessage()
        return True

    def _set_document(
        self, path: str, doc: PdfDocument, original: str | None = None, save_path: str | None = None,
    ) -> None:
        """Mostra `doc` (già aperto e con la password giusta) senza chiedere nulla."""
        self.placements.clear()
        self._clear_history()
        self._gen += 1
        self._path = path
        self._password = doc.password
        self._save_path = save_path
        self._original = original
        self._renderer.open(self._gen, path, doc.password)
        self.view.set_document(self._gen, doc.page_sizes, path, doc.password)
        self.sidebar.set_document(self._gen, doc.page_sizes, doc.toc)
        self.sidebar.set_current(self.view.current_page)
        self.forms.set_fields(doc.fields)
        self.annotations.set_items(doc.annotations)
        if any(isinstance(a, TextBox) and a.font not in fonts.STANDARD for a in doc.annotations):
            self._request_fonts()
        self._update_form_bar(doc)
        self._check_seal(doc)
        self.search_bar.reset(self._gen)
        self._page_box.setRange(1, len(doc.page_sizes))
        self._page_total.setText(f" / {len(doc.page_sizes)} ")
        self._update_title()
        self._update_enabled()
        self._remove_temps()

    def close_document(self) -> bool:
        if not self._confirm_discard():
            return False
        self._save_position()
        self.placements.clear()
        self._clear_history()
        self._path = None
        self._password = None
        self._save_path = None
        self._original = None
        self._gen += 1
        self._renderer.close(self._gen)
        self._remove_temps()
        self.view.clear()
        self.sidebar.clear()
        self.forms.set_fields([])
        self.annotations.set_items([])
        self._update_form_bar(None)
        self._check_seal(None)
        self.search_bar.reset(self._gen)
        self._page_box.setRange(0, 0)
        self._page_total.setText(" / 0 ")
        self._update_title()
        self._update_enabled()
        return True

    def _confirm_discard(self) -> bool:
        """Chiede se salvare o scartare le modifiche non salvate; False se l'utente annulla."""
        self.view.commit_editor()
        if self._path is None or not self.modified:
            return True
        name = Path(self._shown_path()).name
        Button = QMessageBox.StandardButton
        if self.forms.changed() or self.annotations.pending() is not None or self._original is not None:
            title, text = tr("Unsaved Changes"), tr("The changes to “{name}” have not been saved.", name=name)
        else:
            title, text = tr("Unsaved Signatures"), tr("The signatures added to “{name}” have not been saved.", name=name)
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, Button.Save | Button.Discard | Button.Cancel, self)
        box.button(Button.Save).setText(tr("Save"))
        box.button(Button.Discard).setText(tr("Discard"))
        box.button(Button.Cancel).setText(tr("Cancel"))
        box.setDefaultButton(Button.Save)
        answer = box.exec()
        if answer == Button.Save:
            return self.save()
        return answer == Button.Discard

    # --- Posizione di lettura ---------------------------------------------------------

    def _save_position(self, force: bool = True) -> None:
        if self._path is None or self._path in self._temps or not self.view.page_count:
            return  # di un temporaneo non si ricorda la posizione
        page, y = self.view.scroll_position()
        fit, zoom = FIT_NAMES[self.view.fit_mode], self.view.zoom
        if force or not self._positions.same(self._path, page, y, fit, zoom):
            self._positions.set(self._path, page, y, fit, zoom)

    def _restore_position(self, path: str, page_count: int) -> None:
        entry = self._positions.get(path)
        if entry is None:
            return
        page, y = entry["pagina"], entry["y"]
        if page >= page_count:
            page, y = page_count - 1, 0.0
        self.view.go_to_page(page)  # Adatta pagina misura la pagina corrente
        if entry["fit"] == "width":
            self.view.set_fit_mode(FitMode.WIDTH)
        elif entry["fit"] == "page":
            self.view.set_fit_mode(FitMode.PAGE)
        else:
            self.view.set_zoom(entry["zoom"])
        self.view.set_scroll_position(page, y)

    # --- Copia del testo ---------------------------------------------------------------

    def _text_editor(self) -> QLineEdit | QPlainTextEdit | None:
        """Campo di testo con il focus (editor sul posto, numero di pagina, zoom): Copia e Seleziona
        tutto valgono per lui. Con le scorciatoie ci pensa già lui; serve per il menu."""
        focus = QApplication.focusWidget()
        if isinstance(focus, (QAbstractSpinBox, QComboBox)):
            focus = focus.findChild(QLineEdit)  # il testo sta nel suo QLineEdit (se è modificabile)
        return focus if isinstance(focus, (QLineEdit, QPlainTextEdit)) else None

    def copy_text(self) -> None:
        editor = self._text_editor()
        if editor is not None:
            editor.copy()
        elif self.view.editor is None:  # un altro editor (elenco, menu a tendina) non ha testo da copiare
            self.view.copy_selection()

    def select_all_text(self) -> None:
        editor = self._text_editor()
        if editor is not None:
            editor.selectAll()
        elif self.view.editor is None:
            self.view.select_all_text()

    def _on_copy_busy(self, busy: bool) -> None:
        if busy:
            QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
            self.statusBar().showMessage(COPY_HINT)
            self._copy_timer.start()
            return
        QApplication.restoreOverrideCursor()
        self._copy_timer.stop()
        if self.statusBar().currentMessage() == COPY_HINT:
            self.statusBar().clearMessage()
        if self._copy_dialog is not None:
            dialog, self._copy_dialog = self._copy_dialog, None
            dialog.canceled.disconnect(self.view.cancel_copy)
            dialog.close()
            dialog.deleteLater()

    def _show_copy_dialog(self) -> None:
        if not self.view.copying or self._copy_dialog is not None:
            return
        dialog = QProgressDialog(COPY_HINT, tr("Cancel"), 0, 1, self)
        dialog.setWindowTitle(tr("Copy"))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        dialog.canceled.connect(self.view.cancel_copy)
        self._copy_dialog = dialog
        dialog.show()
        self._on_copy_progress(*self._copy_done)

    def _on_copy_progress(self, done: int, total: int) -> None:
        self._copy_done = (done, total)
        dialog = self._copy_dialog
        if dialog is not None:
            dialog.setLabelText(tr("Copying text: {done} of {total} pages read…", done=done, total=total))
            dialog.setMaximum(total)
            dialog.setValue(done)  # modale: elabora gli eventi, la copia può finire qui dentro

    def _on_copy_failed(self) -> None:
        QMessageBox.warning(self, tr("Copy Failed"), tr("Unable to copy the text."))

    # --- Link e cronologia -----------------------------------------------------------

    def _follow_link(self, page: int, y: float) -> None:
        self._back = (self._back + [self.view.scroll_position()])[-MAX_HISTORY:]
        self._forward = []
        self.view.set_scroll_position(page, y)
        self._update_enabled()

    def go_back(self) -> None:
        self._step_history(self._back, self._forward)

    def go_forward(self) -> None:
        self._step_history(self._forward, self._back)

    def _step_history(self, source: list, dest: list) -> None:
        if not source or self._path is None:
            return
        dest.append(self.view.scroll_position())
        del dest[:-MAX_HISTORY]
        self.view.set_scroll_position(*source.pop())
        self._update_enabled()

    def _clear_history(self) -> None:
        self._back.clear()
        self._forward.clear()

    def _open_uri(self, uri: str) -> None:
        if not open_external(uri, self):
            self.statusBar().showMessage(tr("Link not supported for security reasons"), 10000)

    def mousePressEvent(self, event) -> None:
        # Tasti laterali del mouse, anche sopra la vista (che non li usa e li lascia passare).
        if event.button() == Qt.MouseButton.BackButton:
            self.go_back()
        elif event.button() == Qt.MouseButton.ForwardButton:
            self.go_forward()
        else:
            super().mousePressEvent(event)

    # --- Salvataggio ------------------------------------------------------------------

    def save(self) -> bool:
        """Il primo Salva di un documento chiede il nome, per non sovrascrivere l'originale per sbaglio.
        Nella modalità firma (#74) le modifiche si salvano solo con Firma digitalmente."""
        if self._path is None or self._locked:
            return False
        if self._signing:
            return self._sign_and_wait()
        if self._save_path is None:
            return self.save_as()
        return self._save_to(self._save_path)

    def save_as(self) -> bool:
        if self._path is None:
            return False
        if self._locked or self._signing:
            return self._save_copy()
        if self._save_path is not None:
            proposed = self._save_path
        else:
            src = Path(self._shown_path())
            suffix = "_modificato" if self._original is not None else "_firmato"
            proposed = str(src.with_name(f"{src.stem}{suffix}.pdf"))
        title = tr("Save Modified PDF") if self._original is not None else tr("Save Signed PDF")
        # Il dialog chiede già la conferma se il file esiste.
        dest, _ = QFileDialog.getSaveFileName(self, title, proposed, tr("PDF documents (*.pdf)"))
        if not dest:
            return False
        if not Path(dest).suffix:
            dest += ".pdf"
        return self._save_to(os.path.abspath(dest))

    def _save_to(self, dest: str) -> bool:
        self.view.commit_editor()
        self.view.cancel_copy()  # il processo della copia tiene aperto il file
        if has_digital_signatures(self._path, self._password):
            Button = QMessageBox.StandardButton
            box = QMessageBox(
                QMessageBox.Icon.Warning, tr("Digital Signatures"),
                tr("This document contains digital signatures. Adding the signature will make "
                    "them no longer valid in Acrobat. Continue?"),
                Button.Ok | Button.Cancel, self,
            )
            box.button(Button.Ok).setText(tr("Continue"))
            box.button(Button.Cancel).setText(tr("Cancel"))
            box.setDefaultButton(Button.Cancel)
            if box.exec() != Button.Ok:
                return False

        self.view.cancel_placing()
        src, password = self._path, self._password
        overwrite = os.path.normcase(dest) == os.path.normcase(src)
        # Il processo di render tiene aperto il file: va rilasciato prima di sovrascriverlo.
        if overwrite and not self._renderer.close(self._gen, wait=True):
            self._renderer.open(self._gen, src, password)
            QMessageBox.critical(self, tr("Save Failed"), tr("The document is still in use, try again."))
            return False
        try:
            save_with_signatures(
                src, password, self.placements.items, dest, self.placements.missing_pngs(), self.forms.changed(),
                self.annotations.pending(),
            )
        except SaveError as e:
            if overwrite:
                self._renderer.open(self._gen, src, password)
                self.view.reload()
            QMessageBox.critical(self, tr("Save Failed"), str(e))
            return False

        # Le firme ora fanno parte del PDF: non sono più modificabili né annullabili (i campi sì);
        # le caselle di testo tornano nel modello dal file riaperto, modificabili.
        if not self._reopen_saved(dest, password):
            return False
        self._save_path = dest
        self.statusBar().showMessage(tr("Saved in {name}", name=Path(dest).name), 10000)
        return True

    def _save_copy(self) -> bool:
        """Salva con nome di un documento bloccato o con firme digitali (#74): copia del file byte
        per byte, firme intatte (niente `save_with_signatures`). Il documento aperto resta quello."""
        src = Path(self._path)
        proposed = str(src.with_name(f"{src.stem}_copia.pdf"))
        title = tr("Save a Copy of the Locked PDF") if self._locked else tr("Save a Copy of the Signed PDF")
        dest, _ = QFileDialog.getSaveFileName(self, title, proposed, tr("PDF documents (*.pdf)"))
        if not dest:
            return False
        if not Path(dest).suffix:
            dest += ".pdf"
        dest = os.path.abspath(dest)
        if os.path.normcase(dest) == os.path.normcase(str(src)):
            return True  # è già lui
        tmp = dest + TMP_SUFFIX
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)
        except OSError as e:
            remove_quietly(tmp)
            QMessageBox.critical(
                self, tr("Save Failed"),
                tr("Unable to write “{name}”.\n\nThe folder may not be writable, or the file is open in another program."
                   "\n\nDetails: {error}", name=Path(dest).name, error=e),
            )
            return False
        self.statusBar().showMessage(tr("Copy saved in {name}", name=Path(dest).name), 10000)
        return True

    def _reopen_saved(self, dest: str, password: str | None) -> bool:
        """Apre il file appena scritto alla stessa pagina, zoom e scorrimento."""
        page, zoom, fit = self.view.current_page, self.view.zoom, self.view.fit_mode
        scroll_x, scroll_y = self.view.horizontalScrollBar().value(), self.view.verticalScrollBar().value()
        self.placements.clear()
        self._original = None  # le pagine ora sono nel file salvato
        if not self.open_file(dest, password):
            return False
        if fit == FitMode.NONE:
            self.view.set_zoom(zoom)
        else:
            self.view.set_fit_mode(fit)
        self.view.go_to_page(page)
        self.view.horizontalScrollBar().setValue(scroll_x)
        self.view.verticalScrollBar().setValue(scroll_y)
        return True

    # --- Salva e blocca (#70) ---------------------------------------------------------

    def _ask(self, title: str, text: str, yes: str) -> bool:
        Button = QMessageBox.StandardButton
        box = QMessageBox(QMessageBox.Icon.Question, title, text, Button.Ok | Button.Cancel, self)
        box.button(Button.Ok).setText(yes)
        box.button(Button.Cancel).setText(tr("Cancel"))
        box.setDefaultButton(Button.Cancel)
        return box.exec() == Button.Ok

    def save_and_lock(self) -> bool:
        """Conferma, nome del sigillo al primo uso, file di destinazione; poi il sigillo in un
        processo a parte (`_lock_to`). False se non si parte (annullato o rifiutato)."""
        if self._path is None or self._seal_job is not None or self._locked:
            return False
        self.view.commit_editor()
        self.view.cancel_copy()  # il processo della copia tiene aperto il file
        try:
            signed = has_signatures(self._path, self._password)
        except Exception as e:
            QMessageBox.critical(self, tr("Lock Failed"), tr("Unable to read the document again.\n\nDetails: {error}", error=e))
            return False
        if signed:
            QMessageBox.warning(self, tr("Save and Lock"), ALREADY_SIGNED)
            return False

        folder, cert_id, choices = self._certificate_choices()
        dialog = LockDialog(self._settings.value("lock/timestamp", False, type=bool), self, choices, cert_id)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        timestamp = dialog.timestamp()
        cert_id = self._picked(dialog, cert_id, accepted)
        dialog.deleteLater()
        if not accepted:
            return False
        self._settings.setValue("lock/timestamp", timestamp)
        ready, cert_id, name = self._signer_ready(folder, cert_id, tr("Save and Lock"))
        if not ready:
            return False

        src = Path(self._shown_path())
        proposed = str(src.with_name(f"{src.stem}_bloccato.pdf"))
        # Il dialog chiede già la conferma se il file esiste.
        dest, _ = QFileDialog.getSaveFileName(self, tr("Save and Lock PDF"), proposed, tr("PDF documents (*.pdf)"))
        if not dest:
            return False
        if not Path(dest).suffix:
            dest += ".pdf"
        return self._lock_to(os.path.abspath(dest), TSA_URL if timestamp else None, name, cert_id)

    def _certificate_choices(self) -> tuple[Path, str | None, list[tuple[str, str]]]:
        """(cartella del sigillo, scelta iniziale, scelte della tendina «Firma con»). Con
        certificati importati (#75) si sceglie con quale firmare; cryptography si carica solo in
        quel caso, per leggerne i nomi. L'ultima voce è sempre la smart card (#76), scelta
        all'inizio se è stata usata l'ultima volta."""
        folder = seal_dir(paths.data_dir())
        cert_id = certificates.resolve(folder, self._settings.value(DEFAULT_KEY, "", type=str))
        if certificates.imported_fingerprints(folder):
            choices = [(info.label, info.fingerprint) for info in certificates.entries(folder)]
        else:
            choices = [(tr("Personal seal"), certificates.personal_fingerprint(folder) or PERSONAL)]
        choices.append((tr("Smart card or USB token…"), SMARTCARD))
        if self._settings.value(SMARTCARD_KEY, False, type=bool):
            cert_id = SMARTCARD
        return folder, cert_id, choices

    def _picked(self, dialog, cert_id, accepted: bool):
        """Scelta della tendina «Firma con»: impronta, None (sigillo personale) o `SMARTCARD`."""
        picked = dialog.certificate()
        if picked is None:
            return None if cert_id == SMARTCARD else cert_id
        if accepted:
            self._settings.setValue(SMARTCARD_KEY, picked == SMARTCARD)
        return None if picked == PERSONAL else picked

    def _signer_ready(self, folder: Path, cert_id: str | None, title: str) -> tuple[bool, str | None, str | None]:
        """(si può firmare, certificato, nome del sigillo da creare). Un certificato importato
        deve avere la chiave decifrabile qui; il sigillo personale si crea al primo uso (nome) e
        se è «di un altro PC» si chiede se crearne uno nuovo o importarlo. Smart card (#76):
        certificato e PIN dal dialog, il certificato diventa una `CardChoice`."""
        name = None
        if cert_id == SMARTCARD:
            card = ask_card(self, self._settings, title)
            return (card is not None), card, None
        if cert_id is not None and cert_id != certificates.personal_fingerprint(folder):
            if certificates.key_state(folder, cert_id) == "foreign":
                info = next((i for i in certificates.entries(folder) if i.fingerprint == cert_id), None)
                QMessageBox.warning(self, title, certificates.IMPORTED_FOREIGN.format(
                    name=info.name if info else ""))
                return False, None, None
            return True, cert_id, None
        state = identity_state(folder)
        if state == "foreign":
            answer = ask_foreign(self)
            if answer == "import":
                import_certificate(self, folder, self._settings)
                state = identity_state(folder)
                if state != "ok":
                    return False, None, None
            elif answer != "new":
                return False, None, None
        if state != "ok":
            name = ask_seal_name(self, default_name())
            if name is None:
                return False, None, None
        return True, None, name  # il sigillo personale

    def _lock_to(self, dest: str, tsa_url: str | None, name: str | None, cert_id: str | None = None) -> bool:
        """Scrive le modifiche in un temporaneo (come la stampa) e lo fa sigillare in `dest`
        da `SealJob` con il certificato `cert_id` (None = sigillo personale); alla fine riapre
        `dest` come dopo Salva."""
        self.view.cancel_placing()
        password = self._password
        try:
            source, temp = print_source(
                self._path, password, self.placements.items, self.placements.missing_pngs(),
                self.forms.changed(), self.annotations.pending(), prefix="piedf-blocco-",
            )
        except SaveError as e:
            QMessageBox.critical(self, tr("Lock Failed"), str(e))
            return False
        src = self._path
        overwrite = os.path.normcase(dest) == os.path.normcase(src)
        # Il processo di render tiene aperto il file: va rilasciato prima di sovrascriverlo.
        if overwrite and not self._renderer.close(self._gen, wait=True):
            self._renderer.open(self._gen, src, password)
            if temp:
                remove_quietly(temp)
            QMessageBox.critical(self, tr("Lock Failed"), tr("The document is still in use, try again."))
            return False

        job = SealJob(source, password, dest, seal_dir(paths.data_dir()), tsa_url, name, cert_id, self)
        self._run_job(job, dest, temp, overwrite, tr("Save and Lock"), tr("Locking the PDF…"), tr("Saved and locked in {name}"),
                      tr("Lock Failed"), tr("Lock Without"), tr("Lock cancelled"),
                      lambda tsa, new_name, cert: self._lock_to(dest, tsa, new_name, cert), tsa_url, cert_id)
        return True

    def _run_job(self, job, dest: str, temp: str | None, overwrite: bool, title: str, busy: str, done: str,
                 failed: str, without: str, cancelled: str, retry, tsa_url: str | None, cert_id: str | None) -> None:
        """Avvia il processo del sigillo o della firma (`SealJob` / `SignJob`) con il dialog
        modale «…» e Annulla; alla fine riapre `dest` come dopo Salva. `retry(tsa_url, nome,
        certificato)` riprova dopo una domanda (marca temporale, sigillo di un altro PC)."""
        src, password = self._path, self._password
        self._seal_job = job
        self._job_ok = False
        gen = self._gen
        progress = QProgressDialog(busy, tr("Cancel"), 0, 0, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumDuration(0)  # subito modale: niente modifiche al documento durante il processo
        progress.canceled.connect(job.cancel)
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        self.statusBar().showMessage(busy)

        def on_finished(result: str, message: str) -> None:
            progress.canceled.disconnect(job.cancel)
            progress.close()
            progress.deleteLater()
            job.deleteLater()
            self._seal_job = None
            QApplication.restoreOverrideCursor()
            self.statusBar().clearMessage()
            if temp:
                remove_quietly(temp)
            if result == "done" and gen == self._gen:
                if self._reopen_saved(dest, password):
                    self._job_ok = True
                    self._save_path = None  # Salva sul file firmato romperebbe le firme: si richiede il nome
                    self.statusBar().showMessage(done.format(name=Path(dest).name), 10000)
                return
            if overwrite and gen == self._gen:
                self._renderer.open(self._gen, src, password)
                self.view.reload()
            if result == "timestamp":
                if self._ask(tr("Timestamp"), message, without):
                    retry(None, None, cert_id)
            elif result == "pin" and isinstance(cert_id, CardChoice):  # PIN sbagliato: si richiede
                QMessageBox.warning(self, title, message)
                card = ask_card(self, self._settings, title, f"{cert_id.serial}/{cert_id.cert_id}")
                if card is not None:
                    retry(tsa_url, None, card)
            elif result == "foreign":
                answer = ask_foreign(self)
                if answer == "new":
                    new_name = ask_seal_name(self, default_name())
                    if new_name is not None:
                        retry(tsa_url, new_name, None)
                elif answer == "import":
                    folder = seal_dir(paths.data_dir())
                    import_certificate(self, folder, self._settings)
                    if identity_state(folder) == "ok":
                        retry(tsa_url, None, None)
            elif result == "signed":
                QMessageBox.warning(self, title, message)
            elif result:
                QMessageBox.critical(self, failed, message)
            else:
                self.statusBar().showMessage(cancelled, 10000)

        job.finished.connect(on_finished)
        job.start()

    # --- Firma digitalmente (#74) -----------------------------------------------------

    def sign_digitally(self) -> bool:
        """Firma digitale di approvazione che lascia firmare altri dopo. La firma visiva piazzata
        (la selezionata, o l'unica) diventa l'aspetto del campo firma. False se non si parte."""
        if self._path is None or self._seal_job is not None or self._locked:
            return False
        self.view.commit_editor()
        self.view.cancel_copy()  # il processo della copia tiene aperto il file
        self.view.cancel_placing()
        try:
            signed = has_signatures(self._path, self._password)
        except Exception as e:
            QMessageBox.critical(self, tr("Signing Failed"), tr("Unable to read the document again.\n\nDetails: {error}", error=e))
            return False
        items = list(self.placements.items)
        chosen = self.placements.selected if self.placements.selected in items else None
        if chosen is None and len(items) == 1:
            chosen = items[0]
        if chosen is None and items:
            QMessageBox.information(self, tr("Sign Digitally"), CHOOSE_VISIBLE)
            return False
        if chosen is None:
            Button = QMessageBox.StandardButton
            box = QMessageBox(QMessageBox.Icon.Question, tr("Sign Digitally"), ASK_VISIBLE,
                              Button.Yes | Button.No | Button.Cancel, self)
            box.button(Button.Yes).setText(tr("Place the Signature"))
            box.button(Button.No).setText(tr("Sign Without a Visible Signature"))
            box.button(Button.Cancel).setText(tr("Cancel"))
            box.setDefaultButton(Button.Yes)
            answer = box.exec()
            if answer == Button.Yes:
                self._place_default_signature()
                return False
            if answer != Button.No:
                return False

        folder, cert_id, choices = self._certificate_choices()
        dialog = SignDialog(self._settings.value("lock/timestamp", False, type=bool), not signed,
                            signed and len(items) > 1, self, choices, cert_id)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        timestamp, certify = dialog.timestamp(), dialog.certify()
        cert_id = self._picked(dialog, cert_id, accepted)
        dialog.deleteLater()
        if not accepted:
            return False
        self._settings.setValue("lock/timestamp", timestamp)
        ready, cert_id, name = self._signer_ready(folder, cert_id, tr("Sign Digitally"))
        if not ready:
            return False

        src = Path(self._shown_path())
        proposed = str(src.with_name(f"{src.stem}_firmato.pdf"))
        # Il dialog chiede già la conferma se il file esiste.
        dest, _ = QFileDialog.getSaveFileName(self, tr("Sign the PDF Digitally"), proposed, tr("PDF documents (*.pdf)"))
        if not dest:
            return False
        if not Path(dest).suffix:
            dest += ".pdf"
        return self._sign_to(os.path.abspath(dest), TSA_URL if timestamp else None, name, cert_id, chosen, certify)

    def _sign_to(self, dest: str, tsa_url: str | None, name: str | None, cert_id: str | None,
                 chosen, certify: bool) -> bool:
        """PDF senza firme digitali: le modifiche (tranne la firma visiva scelta) in un temporaneo
        come per Salva e blocca. PDF già firmato: il file com'è, con i valori dei campi da
        scrivere in modo incremental (le altre firme piazzate non si salvano). Poi `SignJob`."""
        password = self._password
        appearance = None
        if chosen is not None:
            path = chosen.image_path
            try:
                png = path.read_bytes() if path.exists() else self.placements.missing_pngs()[path]
            except (OSError, KeyError):
                QMessageBox.critical(self, tr("Signing Failed"), tr("The signature image “{name}” no longer exists.", name=path.name))
                return False
            rect = chosen.rect
            appearance = Appearance(png, chosen.page, (rect.left(), rect.top(), rect.right(), rect.bottom()))
        try:
            signed = has_signatures(self._path, password)
        except Exception as e:
            QMessageBox.critical(self, tr("Signing Failed"), tr("Unable to read the document again.\n\nDetails: {error}", error=e))
            return False
        if signed:
            source, temp, fields = self._path, None, self.forms.changed()
        else:
            others = [p for p in self.placements.items if p is not chosen]
            try:
                source, temp = print_source(
                    self._path, password, others, self.placements.missing_pngs(),
                    self.forms.changed(), self.annotations.pending(), prefix="piedf-firma-",
                )
            except SaveError as e:
                QMessageBox.critical(self, tr("Signing Failed"), str(e))
                return False
            fields = []
        src = self._path
        overwrite = os.path.normcase(dest) == os.path.normcase(src)
        # Il processo di render tiene aperto il file: va rilasciato prima di sovrascriverlo.
        if overwrite and not self._renderer.close(self._gen, wait=True):
            self._renderer.open(self._gen, src, password)
            if temp:
                remove_quietly(temp)
            QMessageBox.critical(self, tr("Signing Failed"), tr("The document is still in use, try again."))
            return False
        job = SignJob(source, password, dest, seal_dir(paths.data_dir()), tsa_url, name, cert_id,
                      fields, appearance, certify, self)
        self._run_job(job, dest, temp, overwrite, tr("Sign Digitally"), tr("Signing the PDF…"), tr("Digitally signed in {name}"),
                      tr("Signing Failed"), tr("Sign Without"), tr("Signing cancelled"),
                      lambda tsa, new_name, cert: self._sign_to(dest, tsa, new_name, cert, chosen, certify),
                      tsa_url, cert_id)
        return True

    def _sign_and_wait(self) -> bool:
        """«Salva» nella modalità firma (anche dalla domanda Salva/Scarta): Firma digitalmente,
        aspettando la fine del processo. True se il documento è stato firmato."""
        if not self.sign_digitally():
            return False
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(30)
        timer.timeout.connect(lambda: loop.quit() if self._seal_job is None else None)
        timer.start()
        loop.exec()
        timer.stop()
        return self._job_ok

    def _place_default_signature(self) -> None:
        """«Piazza la firma»: la prima firma salvata, oppure il dialog per crearne una."""
        signatures = self.signatures.list(Kind.SIGNATURE)
        if signatures:
            self.place_signature(signatures[0])
        else:
            self._create_and_place(Kind.SIGNATURE)

    # --- Stampa -----------------------------------------------------------------------

    def print_document(self) -> None:
        if self._path is None or self._print_job is not None:
            return
        try:
            allowed = can_print(self._path, self._password)
        except Exception as e:
            QMessageBox.critical(self, tr("Printing Failed"), tr("Unable to read the document again.\n\nDetails: {error}", error=e))
            return
        if not allowed:
            QMessageBox.warning(self, tr("Printing Not Allowed"), NO_PRINT_MESSAGE)
            return
        self.view.cancel_placing()
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        name = self._settings.value("print/printer", "", type=str)
        if name and name in QPrinterInfo.availablePrinterNames():
            printer.setPrinterName(name)
        options = self._ask_print(printer)
        if options is None:
            return
        self._settings.setValue("print/fit", options.fit)
        self._settings.setValue("print/auto_rotate", options.auto_rotate)
        if printer.outputFormat() == QPrinter.OutputFormat.NativeFormat and printer.printerName():
            self._settings.setValue("print/printer", printer.printerName())
        self.start_print(printer, options)

    def _ask_print(self, printer: QPrinter) -> PrintOptions | None:
        """Opzioni di PieDF e poi il dialog di stampa di sistema; None se si annulla."""
        saved = PrintOptions(
            fit=self._settings.value("print/fit", True, type=bool),
            auto_rotate=self._settings.value("print/auto_rotate", True, type=bool),
        )
        options_dialog = PrintOptionsDialog(saved, self)
        if options_dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        count = self.view.page_count
        printer.setFromTo(1, count)
        dialog = QPrintDialog(printer, self)
        dialog.setWindowTitle(tr("Print"))
        dialog.setMinMax(1, count)
        Option = QAbstractPrintDialog.PrintDialogOption
        dialog.setOption(Option.PrintPageRange, True)
        dialog.setOption(Option.PrintCurrentPage, True)
        dialog.setOption(Option.PrintSelection, False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return options_dialog.options()

    def start_print(self, printer: QPrinter, options: PrintOptions) -> None:
        pages = selected_pages(printer, self.view.page_count, self.view.current_page)
        if not pages:
            QMessageBox.warning(self, tr("Print"), tr("No pages to print in the chosen range."))
            return
        self.view.commit_editor()
        try:
            path, temp = print_source(
                self._path, self._password, self.placements.items, self.placements.missing_pngs(),
                self.forms.changed(), self.annotations.pending(),
            )
        except SaveError as e:
            QMessageBox.critical(self, tr("Printing Failed"), str(e))
            return
        job = PrintJob(printer, path, self._password, pages, self.view.page_sizes, options, temp, self)
        self._print_job = job
        progress = QProgressDialog(tr("Printing page {page} of {total}…", page=1, total=job.total), tr("Cancel"), 0, job.total, self)
        progress.setWindowTitle(tr("Print"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.canceled.connect(job.cancel)

        def on_progress(done: int, total: int) -> None:
            progress.setValue(done)
            if done < total:
                progress.setLabelText(tr("Printing page {page} of {total}…", page=done + 1, total=total))

        def on_finished(completed: bool, error: str) -> None:
            progress.canceled.disconnect(job.cancel)
            progress.close()
            progress.deleteLater()
            self._print_job = None
            job.deleteLater()
            if error:
                QMessageBox.critical(self, tr("Printing Failed"), error)
            elif completed:
                self.statusBar().showMessage(ntr("Print sent: {n} page", "Print sent: {n} pages", job.total), 10000)
            else:
                self.statusBar().showMessage(tr("Printing cancelled"), 10000)

        job.progress.connect(on_progress)
        job.finished.connect(on_finished)
        job.start()

    # --- Pagine -----------------------------------------------------------------------

    def _ensure_saved(self) -> bool:
        """Le pagine si organizzano solo senza firme, campi o caselle di testo da salvare: chiede Salva/Scarta/Annulla."""
        self.view.commit_editor()
        if self._path is None:
            return False
        if not self.placements.modified:
            return True
        Button = QMessageBox.StandardButton
        box = QMessageBox(
            QMessageBox.Icon.Warning, tr("Unsaved Changes"), SAVE_FIRST,
            Button.Save | Button.Discard | Button.Cancel, self,
        )
        box.button(Button.Save).setText(tr("Save"))
        box.button(Button.Discard).setText(tr("Discard"))
        box.button(Button.Cancel).setText(tr("Cancel"))
        box.setDefaultButton(Button.Save)
        answer = box.exec()
        if answer == Button.Save:
            return self.save() and not self.placements.modified
        if answer != Button.Discard:
            return False
        # Scarta: si riparte dal file (anche da un temporaneo di pagine, che resta da salvare).
        self.view.cancel_placing()
        try:
            doc = open_document(self._path, self._password)
        except (OpenError, PasswordRequired) as e:
            QMessageBox.critical(self, tr("Unable to Reopen the Document"), str(e))
            return False
        position = self.view.scroll_position()
        self._set_document(self._path, doc, self._original, self._save_path)
        self.view.set_scroll_position(*position)
        return True

    def organize_pages(self, files: list[tuple[str, PdfDocument]] = ()) -> None:
        """Apre "Organizza pagine"; i `files` (Unisci PDF) si aggiungono in fondo."""
        if self._page_job is not None or self._locked or self._signing or not self._ensure_saved():
            return
        self.view.cancel_placing()
        dialog = PageOrganizer(self._path, self._password, self.view.page_sizes, self._shown_path(), self)
        for path, doc in files:
            dialog.add_document(path, doc, at=len(dialog.refs))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        sources, refs, changed = dialog.sources, dialog.refs, dialog.changed
        dialog.deleteLater()
        if accepted and changed:
            self.apply_pages(sources, refs)

    def merge_files(self) -> None:
        start = str(Path(self._shown_path()).parent) if self._path else ""
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Merge PDFs"), start, tr("PDF documents (*.pdf)"))
        if not paths:
            return
        if self._path is None:  # senza documento aperto il primo file diventa il documento
            if not self.open_file(paths[0]):
                return
            paths = paths[1:]
        elif self._locked or self._signing or not self._ensure_saved():
            return
        files = []
        for path in paths:
            doc = open_with_password(self, path)
            if doc is not None:
                files.append((os.path.abspath(path), doc))
        if files or not paths:
            self.organize_pages(files)

    def rotate_current(self, delta: int) -> None:
        if self._page_job is not None or self._locked or self._signing or not self._ensure_saved():
            return
        current = self.view.current_page
        refs = [PageRef(MAIN, i, size, delta % 360 if i == current else 0) for i, size in enumerate(self.view.page_sizes)]
        self.apply_pages([(self._path, self._password)], refs)

    def apply_pages(self, sources: list[tuple[str, str | None]], refs: list[PageRef]) -> None:
        """Costruisce il documento riorganizzato in un temporaneo (fuori dalla GUI) e lo mostra
        come documento modificato, alla stessa pagina e zoom."""
        fd, tmp = tempfile.mkstemp(prefix="piedf-pagine-", suffix=".pdf")
        os.close(fd)
        self._temps.append(tmp)
        job = PageJob(sources, refs, tmp, self._password, self)
        self._page_job = job
        original = self._shown_path()
        gen = self._gen

        def done(doc, error: str) -> None:
            self._page_job = None
            if doc is None or gen != self._gen:
                self._remove_temps()
                if error:
                    QMessageBox.critical(self, tr("Editing the Pages Failed"), error)
                return
            page, zoom, fit = self.view.current_page, self.view.zoom, self.view.fit_mode
            self._set_document(tmp, doc, original)
            if fit == FitMode.NONE:
                self.view.set_zoom(zoom)
            else:
                self.view.set_fit_mode(fit)
            self.view.go_to_page(min(page, len(doc.page_sizes) - 1))
            self.view.setFocus()
            self.statusBar().showMessage(tr("Pages modified: save to keep the changes."), 10000)

        run_with_progress(self, job, tr("Editing the pages…"), done)

    def _remove_temps(self) -> None:
        """Cancella i temporanei delle pagine non più aperti (su Windows un file ancora aperto
        dal processo di render non si cancella: si riprova la volta dopo, al più tardi all'uscita)."""
        keep = []
        for path in self._temps:
            if path == self._path or (self._page_job is not None and path == self._page_job.dest):
                keep.append(path)
                continue
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                keep.append(path)
        self._temps = keep

    def _on_render_failed(self, gen: int, message: str) -> None:
        if gen == self._gen:
            self.statusBar().showMessage(tr("Display error: {message}", message=message), 10000)

    # --- Drag & drop ------------------------------------------------------------------

    def _dropped_file(self, event) -> str | None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                return url.toLocalFile()
        return None

    def dragEnterEvent(self, event) -> None:
        if self._dropped_file(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        path = self._dropped_file(event)
        if path:
            event.acceptProposedAction()
            self.open_file(path)

    # --- Pagine e zoom ----------------------------------------------------------------

    def _on_page_changed(self, index: int) -> None:
        self._page_box.blockSignals(True)
        self._page_box.setValue(index + 1)
        self._page_box.blockSignals(False)
        self.sidebar.set_current(index)

    def _go_to_thumbnail(self, index: int) -> None:
        self.view.go_to_page(index)
        self.view.setFocus()

    def _on_rotation_changed(self, rotation: int) -> None:
        self.sidebar.set_rotation(rotation)
        self._update_enabled()

    # --- Pannello laterale ------------------------------------------------------------

    def _restore_sidebar(self) -> None:
        """Visibile, larghezza e scheda come l'ultima volta (settings.ini, `sidebar/…`)."""
        s = self._settings
        visible = s.value("sidebar/visible", False, type=bool)
        tab = s.value("sidebar/tab", PAGES_TAB, type=int)
        self.sidebar.tabs.setCurrentIndex(tab if tab in (PAGES_TAB, TOC_TAB) else PAGES_TAB)
        self.sidebar.tabs.currentChanged.connect(lambda i: self._settings.setValue("sidebar/tab", i))
        self.act_sidebar.setChecked(visible)
        self.sidebar.setVisible(visible)
        self._apply_sidebar_width()

    def _apply_sidebar_width(self) -> None:
        width = self._settings.value("sidebar/width", SIDEBAR_WIDTH, type=int)
        width = max(self.sidebar.minimumSizeHint().width(), min(width, max(self.width() // 2, 1)))
        self.resizeDocks([self.sidebar], [width], Qt.Orientation.Horizontal)

    def _set_sidebar(self, visible: bool) -> None:
        if not visible:
            self._save_sidebar_width()
        self.act_sidebar.setChecked(visible)
        self.sidebar.setVisible(visible)
        if visible:
            self._apply_sidebar_width()
        self._settings.setValue("sidebar/visible", visible)

    def _save_sidebar_width(self) -> None:
        if self.sidebar.isVisible():
            self._settings.setValue("sidebar/width", self.sidebar.width())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not event.spontaneous() and self.sidebar.isVisible():
            self._apply_sidebar_width()  # prima di mostrarsi la finestra non ha ancora la sua misura

    def _focus_page_box(self) -> None:
        self._page_box.setFocus()
        self._page_box.selectAll()

    def _on_zoom_changed(self, zoom: float, fit: FitMode) -> None:
        text = FIT_LABELS.get(fit, f"{round(zoom * 100)}%")
        self._zoom_box.blockSignals(True)
        self._zoom_box.setEditText(text)
        self._zoom_box.blockSignals(False)

    def _apply_zoom_text(self, text: str) -> None:
        for mode, label in FIT_LABELS.items():
            if text == label:
                self.view.set_fit_mode(mode)
                return
        try:
            percent = float(text.strip().rstrip("%").replace(",", "."))
        except ValueError:
            self._on_zoom_changed(self.view.zoom, self.view.fit_mode)
            return
        self.view.set_zoom(percent / 100)
        self.view.setFocus()

    # --- Firme ------------------------------------------------------------------------

    def create_signature(self, kind: Kind) -> Signature | None:
        dialog = SignatureDialog(self.signatures, kind, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            saved = tr("Signature saved.") if dialog.saved.kind is Kind.SIGNATURE else tr("Initials saved.")
            self.statusBar().showMessage(saved, 5000)
            return dialog.saved
        return None

    def offer_previous_data(self) -> bool:
        """Al primo avvio di una versione nuova propone di copiare i dati della precedente.
        True se ha copiato qualcosa."""
        data = paths.data_dir()
        if (not paths.is_frozen() or os.environ.get("PIEDF_NO_DATA_IMPORT")
                or (data / data_import.SETTINGS).exists() or any((data / "firme").glob("*.png"))):
            return False
        source = data_import.find_previous(paths.base_dir(), data, paths.appdata_dir())
        while source is not None:
            answer = self._ask_copy_data(source)
            if answer == "copy":
                try:
                    data_import.copy_data(source, data)
                except OSError as e:
                    QMessageBox.warning(self, tr("Copying the Data"), tr("Unable to copy the data: {error}", error=e))
                    return False
                self._settings.sync()  # rilegge il settings.ini copiato
                self._positions.reload()
                self.statusBar().showMessage(tr("Data copied from the previous version."), 5000)
                return True
            if answer == "other":
                source = choose_data_folder(self)
                continue
            self._settings.setValue(data_import.SKIP_KEY, True)
            self._settings.sync()
            return False
        return False

    def _ask_copy_data(self, source: Path) -> str:
        """Dialog di copia: "copy", "other" o "no"."""
        version = data_import.exe_version(source)
        where = source.parent if source.name == "data" else source
        name = f"PieDF {version}" if version else "PieDF"
        box = QMessageBox(QMessageBox.Icon.Question, tr("PieDF Data"),
                          tr("I found the data of {name} in {where}: {what}.\n\nCopy them to this version?",
                             name=name, where=where, what=data_import.summarize(source).describe()), parent=self)
        copy = box.addButton(tr("Copy"), QMessageBox.ButtonRole.AcceptRole)
        other = box.addButton(tr("Choose Another Folder…"), QMessageBox.ButtonRole.ActionRole)
        no = box.addButton(tr("No"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(copy)
        box.setEscapeButton(no)
        box.exec()
        clicked = box.clickedButton()
        return "copy" if clicked is copy else "other" if clicked is other else "no"

    def manage_signatures(self) -> None:
        SignatureManager(self.signatures, self).exec()

    def manage_certificates(self) -> None:
        dialog = CertificatesDialog(seal_dir(paths.data_dir()), self._settings, self)
        dialog.exec()
        dialog.deleteLater()

    def place_signature(self, signature: Signature) -> None:
        for menu in (self._sign_menu, self._insert_sign_menu, self._tools_menu):
            menu.close()
        self.view.start_placing(signature)

    def _create_and_place(self, kind: Kind) -> None:
        signature = self.create_signature(kind)
        if signature is not None and self._path is not None:
            self.place_signature(signature)

    def _fill_sign_menu(self, menu: QMenu) -> None:
        menu.clear()
        signatures = self.signatures.list(Kind.SIGNATURE)
        initials = self.signatures.list(Kind.INITIALS)
        for group in (signatures, initials):
            if group and not menu.isEmpty():
                menu.addSeparator()
            for signature in group:
                action = QWidgetAction(menu)
                item = ThumbnailItem(signature)
                item.clicked.connect(action.trigger)
                action.setDefaultWidget(item)
                action.setToolTip(signature.kind.label)
                action.triggered.connect(lambda _=False, s=signature: self.place_signature(s))
                menu.addAction(action)
        if not menu.isEmpty():
            menu.addSeparator()
        menu.addAction(tr("New Signature…"), lambda: self._create_and_place(Kind.SIGNATURE))
        menu.addAction(tr("New Initials…"), lambda: self._create_and_place(Kind.INITIALS))
        if signatures or initials:
            menu.addAction(tr("Manage Signatures…"), self.manage_signatures)

    def _on_placing_changed(self, placing: bool) -> None:
        self._update_enabled()
        if placing:
            self.statusBar().showMessage(PLACING_HINT)
        elif self.statusBar().currentMessage() == PLACING_HINT:
            self.statusBar().clearMessage()

    def _on_text_tool_changed(self, active: bool) -> None:
        self._update_enabled()
        if active:
            self._request_fonts()
            self.statusBar().showMessage(DATE_HINT if self.view.date_tool else TEXT_HINT)
        elif self.statusBar().currentMessage() in (TEXT_HINT, DATE_HINT):
            self.statusBar().clearMessage()

    # --- File recenti -----------------------------------------------------------------

    def _recent(self) -> list[str]:
        return self._settings.value("recent_files", [], type=list)

    def _add_recent(self, path: str) -> None:
        key = os.path.normcase(path)
        files = [p for p in self._recent() if os.path.normcase(p) != key]
        self._settings.setValue("recent_files", [path] + files[: MAX_RECENT - 1])

    def _remove_recent(self, path: str) -> None:
        key = os.path.normcase(path)
        self._settings.setValue("recent_files", [p for p in self._recent() if os.path.normcase(p) != key])

    def _fill_recent_menu(self) -> None:
        menu = self._recent_menu
        menu.clear()
        files = self._recent()
        for i, path in enumerate(files, 1):
            action = menu.addAction(f"&{i % 10}  {Path(path).name}")
            action.setToolTip(path)
            action.setStatusTip(path)
            action.triggered.connect(lambda _=False, p=path: self.open_file(p))
        if not files:
            menu.addAction(tr("No recent files")).setEnabled(False)
        else:
            menu.addSeparator()
            menu.addAction(tr("Clear List"), lambda: self._settings.setValue("recent_files", []))
        menu.addAction(tr("Forget the Positions"), self._positions.clear)

    # --- Chiusura ---------------------------------------------------------------------

    def closeEvent(self, event) -> None:
        if not self._confirm_discard():
            event.ignore()
            return
        self._save_position()
        self._save_sidebar_width()
        if self._print_job is not None:
            self._print_job.cancel()
            self._print_job.wait()
        if self._page_job is not None:
            self._page_job.cancel()
        if self._seal_job is not None:
            self._seal_job.cancel()
        if self._seal_check is not None:
            self._seal_check.cancel()
        self.view.cancel_copy()
        self._settings.sync()  # all'uscita Python può non distruggere QSettings
        self._renderer.shutdown()
        self._path = None
        self._remove_temps()
        super().closeEvent(event)
