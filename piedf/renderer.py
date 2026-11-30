import multiprocessing
import threading

from PySide6.QtCore import QCoreApplication, QObject, QThread, Signal
from PySide6.QtGui import QImage

from piedf import render_worker
from piedf.i18n import tr

# Se il processo di render muore (es. un PDF che manda in crash MuPDF) si riavvia,
# ma non all'infinito sullo stesso documento.
MAX_RESTARTS = 3
CLOSE_TIMEOUT = 5.0  # secondi di attesa perché il processo rilasci il file


class Renderer(QObject):
    """Interfaccia lato GUI verso il processo di render."""

    page_ready = Signal(int, int, float, QImage)  # gen, pagina, scala, immagine
    thumb_ready = Signal(int, int, QImage)  # gen, pagina, miniatura del pannello laterale
    links_ready = Signal(int, int, list)  # gen, pagina, link (vedi render_worker)
    words_ready = Signal(int, int, list)  # gen, pagina, parole (vedi render_worker)
    failed = Signal(int, str)  # gen, messaggio
    field_applied = Signal(int, int)  # gen, pagina: il campo è nel documento, la pagina va ridisegnata
    search_hits = Signal(int, int, int, list)  # gen, id della ricerca, pagina, rettangoli (vedi render_worker)
    search_done = Signal(int, int, bool)  # gen, id della ricerca, almeno una pagina ha testo

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._ctx = multiprocessing.get_context("spawn")
        self._requests = self._ctx.Queue()
        self._results = self._ctx.Queue()
        self._process = None
        self._open_msg = None
        self._search_msg = None  # ricerca da rilanciare se il processo riparte
        # Valori dei campi già mandati per il documento aperto (xref → messaggio):
        # si rimandano se il processo riparte o riapre il file.
        self._fields: dict[int, tuple] = {}
        self._fields_gen: int | None = None
        self._restarts = 0
        self._closed = threading.Condition()
        self._closed_gen: int | None = None
        self._start_process()

        self._reader = _ResultReader(self._results, self._on_closed)
        self._reader.page_ready.connect(self.page_ready)
        self._reader.thumb_ready.connect(self.thumb_ready)
        self._reader.links_ready.connect(self.links_ready)
        self._reader.words_ready.connect(self.words_ready)
        self._reader.failed.connect(self.failed)
        self._reader.field_applied.connect(self.field_applied)
        self._reader.search_hits.connect(self.search_hits)
        self._reader.search_done.connect(self.search_done)
        self._reader.start()
        self._shut_down = False
        app = QCoreApplication.instance()
        if app is not None:  # se l'applicazione esce senza closeEvent: mai un QThread vivo all'uscita
            app.aboutToQuit.connect(self.shutdown)

    def _start_process(self) -> None:
        self._process = self._ctx.Process(
            target=render_worker.run, args=(self._requests, self._results), daemon=True
        )
        self._process.start()

    def _ensure_alive(self) -> bool:
        if self._process.is_alive():
            return True
        if self._restarts >= MAX_RESTARTS:
            return False
        self._restarts += 1
        self._start_process()
        if self._open_msg is not None:
            self._requests.put(self._open_msg)
            self._send_fields()
            if self._search_msg is not None:
                self._requests.put(self._search_msg)
        return True

    def open(self, gen: int, path: str, password: str | None) -> None:
        """Apre il documento. Riaprendo lo stesso `gen` (salvataggio fallito) i campi cambiati restano."""
        self._open_msg = ("open", gen, path, password)
        self._search_msg = None
        if gen != self._fields_gen:
            self._fields = {}
            self._fields_gen = gen
        self._restarts = 0
        if self._ensure_alive():
            self._requests.put(self._open_msg)
            self._send_fields()

    def set_field(self, gen: int, page: int, xref: int, value: str) -> None:
        """Cambia un campo nel documento in memoria del processo di render (il file non si tocca)."""
        if gen != self._fields_gen:
            return
        msg = ("field", gen, page, xref, value)
        self._fields[xref] = msg
        if self._ensure_alive():
            self._requests.put(msg)

    def _send_fields(self) -> None:
        for msg in self._fields.values():
            self._requests.put(msg)

    def close(self, gen: int, wait: bool = False) -> bool:
        """Chiude il documento; con `wait` aspetta che il file sia davvero rilasciato.

        Serve prima di sovrascrivere il file aperto: su Windows è bloccato finché è aperto.
        Restituisce False se il processo non ha risposto in tempo.
        """
        self._open_msg = None
        self._search_msg = None
        if not self._process.is_alive():
            return True
        with self._closed:
            self._closed_gen = None
        self._requests.put(("open", gen, None, None))
        if not wait:
            return True
        with self._closed:
            return self._closed.wait_for(
                lambda: self._closed_gen == gen or not self._process.is_alive(), CLOSE_TIMEOUT
            )

    def _on_closed(self, gen: int) -> None:
        with self._closed:
            self._closed_gen = gen
            self._closed.notify_all()

    def request(self, gen: int, items: list[tuple[int, float]]) -> None:
        if self._ensure_alive():
            self._requests.put(("want", gen, items))
        else:
            self.failed.emit(gen, tr("The rendering engine stopped on this document."))

    def request_thumbs(self, gen: int, items: list[tuple[int, float]]) -> None:
        """Miniature (pagina, scala): sostituiscono la lista precedente, dopo le pagine della vista."""
        if self._ensure_alive():
            self._requests.put(("thumbs", gen, items))

    def request_links(self, gen: int, page: int) -> None:
        if self._ensure_alive():
            self._requests.put(("links", gen, page))

    def request_words(self, gen: int, page: int) -> None:
        if self._ensure_alive():
            self._requests.put(("words", gen, page))

    def search(self, gen: int, search_id: int, text: str, case: bool, start: int) -> None:
        """Cerca `text` in tutte le pagine, a partire da `start`; annulla la ricerca in corso.
        Testo vuoto = ferma la ricerca."""
        msg = ("search", gen, search_id, text, case, start)
        self._search_msg = msg if text.strip() else None
        if self._ensure_alive():
            self._requests.put(msg)

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        self._requests.put(("quit",))
        self._results.put(None)
        self._reader.wait(2000)
        self._process.join(2)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(2)


class _ResultReader(QThread):
    """Legge i risultati dal processo e li inoltra alla GUI come segnali."""

    page_ready = Signal(int, int, float, QImage)
    thumb_ready = Signal(int, int, QImage)
    links_ready = Signal(int, int, list)
    words_ready = Signal(int, int, list)
    failed = Signal(int, str)
    field_applied = Signal(int, int)
    search_hits = Signal(int, int, int, list)
    search_done = Signal(int, int, bool)

    def __init__(self, results, on_closed) -> None:
        super().__init__()
        self._results = results
        self._on_closed = on_closed  # chiamata da questo thread, non dalla GUI

    def run(self) -> None:
        while True:
            msg = self._results.get()
            if msg is None:
                return
            if msg[0] == "page":
                _, gen, page, scale, width, height, stride, samples = msg
                image = QImage(samples, width, height, stride, QImage.Format.Format_RGB888).copy()
                self.page_ready.emit(gen, page, scale, image)
            elif msg[0] == "thumb":
                _, gen, page, width, height, stride, samples = msg
                image = QImage(samples, width, height, stride, QImage.Format.Format_RGB888).copy()
                self.thumb_ready.emit(gen, page, image)
            elif msg[0] == "links":
                self.links_ready.emit(msg[1], msg[2], msg[3])
            elif msg[0] == "words":
                self.words_ready.emit(msg[1], msg[2], msg[3])
            elif msg[0] == "error":
                self.failed.emit(msg[1], msg[2])
            elif msg[0] == "field":
                self.field_applied.emit(msg[1], msg[2])
            elif msg[0] == "hits":
                self.search_hits.emit(msg[1], msg[2], msg[3], msg[4])
            elif msg[0] == "search_done":
                self.search_done.emit(msg[1], msg[2], msg[3])
            elif msg[0] == "closed":
                self._on_closed(msg[1])
