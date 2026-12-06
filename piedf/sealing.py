"""Sigillo digitale dei PDF (#70, «Salva e blocca»), senza Qt.

Il sigillo è una firma digitale di **certificazione** (PAdES, DocMDP «nessuna modifica»): il
PDF resta modificabile da chi ha il file, ma ogni modifica successiva rompe il sigillo e i
lettori che controllano le firme lo mostrano. Ordine (`seal`): il documento (già scritto con
firme, campi e annotazioni da `save_with_signatures`) si appiattisce con `Document.bake()`
(annotazioni e campi diventano contenuto della pagina, il testo resta testo, l'AcroForm
sparisce), si scrive in memoria con `PDF_ENCRYPT_KEEP` e pyHanko vi aggiunge la firma in un
campo invisibile; il file si scrive accanto alla destinazione e poi la sostituisce.

Certificato personale autofirmato in `<dati>/sigillo/`: certificato in chiaro, chiave privata
cifrata con DPAPI dell'utente Windows (`CryptProtectData` via ctypes). Copiata su un altro PC
o utente la chiave non si decifra: `identity_state` → "foreign".

Firma digitale di approvazione (#74, `sign`, processo `sign_run`): lascia firmare altri dopo;
la firma visiva diventa l'aspetto del campo firma e sui PDF già firmati si scrive solo in
revisioni incrementali, controllando prima che le firme precedenti restino integre.

pyHanko (e cryptography) si importano solo in `seal` / `sign` / `create_identity`, che girano
nei processi del sigillo e della firma (`run`, `sign_run`), e in `verify`, che gira nel processo della verifica (`check`,
#71, #73: sigillo e scheda Firme): l'avvio di PieDF non cambia e la GUI non si ferma.
`docmdp_level` e `signature_count` (solo PyMuPDF) sono i controlli rapidi dell'apertura.
"""

import ctypes
import datetime
import hashlib
import hmac
import io
import os
import re
import secrets
import socket
import sys
import types
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from piedf.i18n import tr


# Marca temporale RFC 3161 (gratuita). È l'unica rete che PieDF usa senza un clic su un link,
# e solo se l'utente sceglie «Aggiungi data certa».
TSA_URL = "http://timestamp.digicert.com"
TSA_TIMEOUT = 10  # secondi
TSA_MAX_BYTES = 1 << 20

SEAL_DIR = "sigillo"
CERT_FILE = "certificato.pem"
KEY_FILE = "chiave.dpapi"
ORGANIZATION = "PieDF – sigillo personale"
NAME_MAX = 64
VALID_DAYS = 3652  # 10 anni
FIELD_NAME = "SigilloPieDF"
TMP_SUFFIX = ".piedf-tmp"
# Entropia aggiuntiva di DPAPI: un altro programma dello stesso utente non decifra la chiave per caso.
ENTROPY = b"PieDF sigillo personale"

ALREADY_SIGNED = tr("This document already has digital signatures: locking it would invalidate them.")
FOREIGN = tr("The personal seal was created on another PC: create a new one?")
TIMESTAMP_FAILED = tr("Unable to get the timestamp. Lock without a trusted date?")
ENCRYPTION_UNSUPPORTED = (
    tr("The encryption type of this PDF does not allow adding the seal. The document was not "
        "locked (the encryption is never removed).")
)


class SealError(Exception):
    """Il sigillo non è riuscito; il messaggio è pronto per l'utente."""


class AlreadySigned(SealError):
    def __init__(self) -> None:
        super().__init__(ALREADY_SIGNED)


class ForeignIdentity(SealError):
    """La chiave del sigillo non si decifra qui (creata su un altro PC o utente, o alterata)."""

    def __init__(self) -> None:
        super().__init__(FOREIGN)


class TimestampFailed(SealError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(TIMESTAMP_FAILED)
        self.detail = detail


def seal_dir(data: Path) -> Path:
    return Path(data) / SEAL_DIR


# --- Protezione della chiave ------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def _blob(data: bytes) -> tuple["_Blob", ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(protect: bool, data: bytes) -> bytes:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        func.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p if not protect else wintypes.LPCWSTR,
                         ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                         ctypes.POINTER(_Blob)]
        func.restype = wintypes.BOOL
        source, keep1 = _blob(data)
        entropy, keep2 = _blob(ENTROPY)
        out = _Blob()
        description = "PieDF seal" if protect else None
        if not func(ctypes.byref(source), description, ctypes.byref(entropy), None, None,
                    _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            raise OSError(ctypes.get_last_error(), "DPAPI")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def protect(data: bytes) -> bytes:
        """Cifra `data` con DPAPI dell'utente Windows (si decifra solo con lo stesso utente sullo stesso PC)."""
        return _dpapi(True, data)

    def unprotect(blob: bytes) -> bytes:
        """Il contrario di `protect`; solleva OSError se non si decifra."""
        return _dpapi(False, blob)

else:
    # Fuori da Windows (sviluppo e controlli) non c'è DPAPI: una chiave legata a utente e
    # macchina, con HMAC, dà lo stesso comportamento (file illeggibile, alterazione = errore).
    # Non è una protezione vera: PieDF si distribuisce solo per Windows.
    def _local_key() -> bytes:
        try:
            machine = Path("/etc/machine-id").read_bytes().strip()
        except OSError:
            machine = b""
        ident = b"|".join([ENTROPY, machine, socket.gethostname().encode(), str(os.getuid()).encode()])
        return hashlib.sha256(ident).digest()

    def _stream(key: bytes, nonce: bytes, size: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < size:
            out += hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
            counter += 1
        return bytes(out[:size])

    def protect(data: bytes) -> bytes:
        key, nonce = _local_key(), secrets.token_bytes(16)
        body = bytes(a ^ b for a, b in zip(data, _stream(key, nonce, len(data))))
        return nonce + body + hmac.new(key, nonce + body, "sha256").digest()

    def unprotect(blob: bytes) -> bytes:
        key = _local_key()
        nonce, body, tag = blob[:16], blob[16:-32], blob[-32:]
        if len(blob) < 48 or not hmac.compare_digest(tag, hmac.new(key, nonce + body, "sha256").digest()):
            raise OSError("key cannot be decrypted")
        return bytes(a ^ b for a, b in zip(body, _stream(key, nonce, len(body))))


# --- Certificato personale ----------------------------------------------------------------

def identity_state(folder: Path) -> str:
    """"missing" (nessun sigillo), "foreign" (chiave non decifrabile qui) oppure "ok".

    Veloce (niente cryptography): la GUI la chiama prima di chiedere il file.
    """
    folder = Path(folder)
    cert, key = folder / CERT_FILE, folder / KEY_FILE
    if not cert.exists() or not key.exists():
        return "missing"
    try:
        unprotect(key.read_bytes())
    except (OSError, ValueError):
        return "foreign"
    return "ok"


def default_name() -> str:
    """Nome completo dell'utente Windows (GetUserNameExW, NameDisplay), "" se non c'è."""
    if sys.platform != "win32":
        return ""
    try:
        secur32 = ctypes.WinDLL("secur32")
        size = ctypes.c_ulong(0)
        secur32.GetUserNameExW(3, None, ctypes.byref(size))  # 3 = NameDisplay
        if not size.value:
            return ""
        buf = ctypes.create_unicode_buffer(size.value)
        if not secur32.GetUserNameExW(3, buf, ctypes.byref(size)):
            return ""
        return clean_name(buf.value)
    except (OSError, AttributeError):
        return ""


def clean_name(name: str) -> str:
    """Nome del sigillo: spazi normalizzati, massimo NAME_MAX caratteri."""
    return re.sub(r"\s+", " ", name).strip()[:NAME_MAX]


def create_identity(folder: Path, name: str) -> None:
    """Crea (o sostituisce) il certificato personale: EC P-256 autofirmato, 10 anni."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    name = clean_name(name)
    if not name:
        raise SealError(tr("The seal name cannot be empty."))
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, name),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, ORGANIZATION),
    ])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))  # orologi un po' indietro
        .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=True, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
            encipher_only=False, decipher_only=False,
        ), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    der = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    # Prima la chiave, poi il certificato: un sigillo a metà resta "foreign" e si rifà.
    _write_atomic(folder / KEY_FILE, protect(der))
    _write_atomic(folder / CERT_FILE, cert.public_bytes(serialization.Encoding.PEM))


def load_identity(folder: Path):
    """(certificato, chiave) per pyHanko (oggetti asn1crypto). Solleva `ForeignIdentity` /
    `SealError` se manca."""
    from asn1crypto import keys, pem, x509
    from cryptography.hazmat.primitives import serialization

    folder = Path(folder)
    try:
        cert_data = (folder / CERT_FILE).read_bytes()
        blob = (folder / KEY_FILE).read_bytes()
    except FileNotFoundError as e:
        raise SealError(tr("The personal seal does not exist yet.")) from e
    try:
        der = unprotect(blob)
        key = serialization.load_der_private_key(der, password=None)
        if pem.detect(cert_data):
            cert_data = pem.unarmor(cert_data)[2]
        cert = x509.Certificate.load(cert_data)
        public = key.public_key().public_bytes(serialization.Encoding.DER,
                                               serialization.PublicFormat.SubjectPublicKeyInfo)
        if public != cert.public_key.dump():
            raise ValueError("the certificate does not match the key")
    except (OSError, ValueError, TypeError) as e:
        raise ForeignIdentity() from e
    return cert, keys.PrivateKeyInfo.load(der)


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + TMP_SUFFIX)
    tmp.write_bytes(data)
    os.replace(tmp, path)


# --- Firme già presenti ----------------------------------------------------------------------

_REF = re.compile(r"(\d+)\s+0\s+R")


def has_signatures(path: str, password: str | None = None) -> bool:
    """True se il PDF ha firme digitali di qualunque tipo: campi firma compilati (anche marche
    temporali del documento) o firme nel catalogo (/Perms: DocMDP, diritti d'uso). Un campo
    firma vuoto non conta. Solo PyMuPDF: veloce, la GUI la chiama prima di chiedere il file."""
    doc = pymupdf.open(path)
    try:
        if doc.needs_pass:
            doc.authenticate(password or "")
        return _signed(doc)
    finally:
        doc.close()


def _signed(doc) -> bool:
    if doc.xref_get_key(doc.pdf_catalog(), "Perms")[0] != "null":
        return True
    return next(_signed_fields(doc), None) is not None


def signature_count(doc) -> int:
    """Firme digitali (campi /Sig con un valore) del PDF aperto con PyMuPDF (#73). Solo i campi,
    senza pyHanko: il controllo rapido dell'apertura; 0 se qualcosa non si legge."""
    try:
        return sum(ft == "/Sig" for ft in _signed_fields(doc, typed_kids=False))
    except Exception:
        return 0


def _signed_fields(doc, typed_kids: bool = True):
    """Tipo (/Sig o /DocTimeStamp) di ogni campo firma compilato. `typed_kids=False` non scende
    nei figli dei campi di altri tipi (testo, caselle…: i figli sono i loro widget): un modulo
    da 1000 campi si legge in una manciata di ms invece di ~50."""
    kind, fields = doc.xref_get_key(doc.pdf_catalog(), "AcroForm/Fields")
    if kind == "xref":
        fields = doc.xref_object(int(_REF.match(fields).group(1)))
    todo = [(int(n), "") for n in _REF.findall(fields)] if kind in ("array", "xref") else []
    seen = set()
    while todo:
        xref, inherited = todo.pop()
        if xref in seen or not 0 < xref < doc.xref_length():
            continue
        seen.add(xref)
        ft = doc.xref_get_key(xref, "FT")
        ft = ft[1] if ft[0] == "name" else inherited
        if ft in ("/Sig", "/DocTimeStamp") and doc.xref_get_key(xref, "V")[0] != "null":
            yield ft
            continue  # i figli di un campo firmato sono i suoi widget, non altre firme
        if not typed_kids and ft not in ("", "/Sig", "/DocTimeStamp"):
            continue
        kids = doc.xref_get_key(xref, "Kids")
        if kids[0] == "xref":
            kids = ("array", doc.xref_object(int(_REF.match(kids[1]).group(1))))
        if kids[0] == "array":
            todo += [(int(n), ft) for n in _REF.findall(kids[1])]


# --- Sigillo --------------------------------------------------------------------------------

def _stub_aiohttp() -> None:
    """pyHanko importa sempre aiohttp (client HTTP che PieDF non usa): l'exe lo esclude, qui
    si mette un modulo vuoto al suo posto. Le classi richieste dalle annotazioni di tipo sono
    classi vuote; usarle davvero darebbe errore, ma PieDF usa solo `UrllibTimeStamper`."""
    if "aiohttp" in sys.modules:
        return
    stub = types.ModuleType("aiohttp")
    stub.__path__ = []

    def missing(name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        cls = type(name, (), {})
        setattr(stub, name, cls)
        return cls

    stub.__getattr__ = missing
    sys.modules["aiohttp"] = stub


def _timestamper(url: str):
    from asn1crypto import tsp
    from pyhanko.sign.timestamps import TimeStamper

    class UrllibTimeStamper(TimeStamper):
        """Client RFC 3161 con urllib (pyHanko userebbe aiohttp). `failed` = qualcosa non è andato."""

        def __init__(self) -> None:
            super().__init__()
            self.failed = ""

        async def async_request_tsa_response(self, req):
            request = urllib.request.Request(url, data=req.dump(), method="POST", headers={
                "Content-Type": "application/timestamp-query", "Accept": "application/timestamp-reply",
            })
            with urllib.request.urlopen(request, timeout=TSA_TIMEOUT) as response:
                body = response.read(TSA_MAX_BYTES + 1)
            if len(body) > TSA_MAX_BYTES:
                raise OSError("response too large")
            return tsp.TimeStampResp.load(body)

        async def async_timestamp(self, message_digest, md_algorithm):
            try:
                return await super().async_timestamp(message_digest, md_algorithm)
            except Exception as e:
                self.failed = str(e) or type(e).__name__
                raise

    return UrllibTimeStamper()


def seal(src: str, password: str | None, dest: str, folder: Path, tsa_url: str | None = None,
         name: str | None = None, cert_id: str | None = None) -> None:
    """Appiattisce `src` e lo scrive in `dest` (anche lo stesso file) con il sigillo.

    `tsa_url` = marca temporale (PAdES B-T), None = senza (B-B). `name` = crea prima un
    certificato personale nuovo con questo nome. `cert_id` = impronta del certificato con cui
    firmare (#75, `certificates`), None = il sigillo personale. Solleva `SealError` (o le sue
    sottoclassi): in quel caso `dest` non è stato toccato.
    """
    _stub_aiohttp()
    from pyhanko.sign import fields, signers

    signer, session = _signer(folder, name, cert_id)
    try:
        try:
            doc = pymupdf.open(src)
        except Exception as e:
            raise SealError(tr("Unable to read the document again.\n\nDetails: {error}", error=e)) from e
        try:
            if doc.needs_pass and not doc.authenticate(password or ""):
                raise SealError(tr("Invalid document password."))
            if _signed(doc):
                raise AlreadySigned()
            doc.bake()  # annotazioni e campi diventano contenuto della pagina; l'AcroForm sparisce
            _indirect_encrypt(doc)
            data = doc.tobytes(garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        except SealError:
            raise
        except Exception as e:
            raise SealError(tr("Error while flattening the document.\n\nDetails: {error}", error=e)) from e
        finally:
            doc.close()

        writer = _writer(data, password)
        meta = signers.PdfSignatureMetadata(
            field_name=FIELD_NAME, certify=True, docmdp_permissions=fields.MDPPerm.NO_CHANGES,
            subfilter=fields.SigSeedSubFilter.PADES, md_algorithm="sha256",
        )
        stamper = _timestamper(tsa_url) if tsa_url else None
        tmp = dest + TMP_SUFFIX
        try:
            try:
                with open(tmp, "wb") as out:
                    signers.PdfSigner(meta, signer, timestamper=stamper).sign_pdf(writer, output=out)
            except Exception as e:
                raise _sign_error(e, stamper, dest) from e
            try:
                os.replace(tmp, dest)
            except OSError as e:
                raise SealError(_write_message(dest, e)) from e
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    finally:
        _close_card(session)


def _signer(folder: Path, name: str | None, cert_id):
    """(signer di pyHanko, sessione PKCS#11 da chiudere o None). `SimpleSigner` con il sigillo
    personale (creato prima se `name`) oppure con il certificato importato `cert_id` (#75) e la
    sua catena; con `cert_id` = `smartcard.CardChoice` (#76) il `PKCS11Signer` della carta."""
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    from piedf import smartcard
    if isinstance(cert_id, smartcard.CardChoice):
        return smartcard.signer(cert_id)
    if name is not None:
        create_identity(folder, name)
    if cert_id is None:
        cert, key = load_identity(folder)
        chain = []
    else:
        from piedf import certificates
        cert, key, chain = certificates.load_signer(folder, cert_id)
    return signers.SimpleSigner(
        signing_cert=cert, signing_key=key, cert_registry=SimpleCertificateStore.from_certs([cert, *chain]),
    ), None


def _close_card(session) -> None:
    if session is not None:
        from piedf import smartcard
        smartcard.close_quietly(session)


def _indirect_encrypt(doc) -> None:
    """pyHanko vuole il dizionario di cifratura come oggetto a parte, MuPDF lo scrive nel
    trailer: lo si sposta in un oggetto e MuPDF lo conserva così (stessi /O /U)."""
    kind, value = doc.xref_get_key(-1, "Encrypt")
    if kind == "dict":
        xref = doc.get_new_xref()
        doc.update_object(xref, value)
        doc.xref_set_key(-1, "Encrypt", f"{xref} 0 R")


def _writer(data: bytes, password: str | None):
    """Scrittore incrementale di pyHanko, autenticato con la password del documento."""
    from pyhanko.pdf_utils.crypt import AuthStatus
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    try:
        writer = IncrementalPdfFileWriter(io.BytesIO(data))
        if writer.security_handler is not None:
            if writer.encrypt(password or "").status == AuthStatus.FAILED:
                raise SealError(ENCRYPTION_UNSUPPORTED)
    except SealError:
        raise
    except Exception as e:
        raise SealError(tr("{message}\n\nDetails: {error}", message=ENCRYPTION_UNSUPPORTED, error=e)) from e
    return writer


def _sign_error(e: Exception, stamper, dest: str) -> SealError:
    if stamper is not None and stamper.failed:  # pyHanko può incapsulare l'errore di rete
        return TimestampFailed(stamper.failed)
    if isinstance(e, SealError):
        return e
    if "pkcs11" in sys.modules:  # smart card (#76): wrong PIN, card removed…
        from piedf import smartcard
        card = smartcard._card_error(e)
        if card is not None:
            return card
    if isinstance(e, OSError):
        return SealError(_write_message(dest, e))
    return SealError(tr("Error while signing the document.\n\nDetails: {error}", error=e))


# --- Firma digitale di approvazione (#74) ----------------------------------------------------

SIGN_FIELD = "FirmaPieDF"
BREAKS_SIGNATURES = (tr("This change would invalidate the existing signatures. The document was not signed."))
LOCKED_DOCUMENT = tr("The document is locked: no more signatures can be added.")
# Solo per i controlli: aggiunge al documento una modifica che le firme non ammettono, per
# provare il rifiuto. Nell'ambiente perché la firma gira in un processo "spawn".
TEST_FORBIDDEN_ENV = "PIEDF_TEST_MODIFICA_VIETATA"


@dataclass
class Appearance:
    """Firma visiva che diventa l'aspetto del campo firma: PNG, pagina (da 0) e rettangolo in
    punti nello spazio della pagina come si vede (come `Placement.rect`)."""

    png: bytes
    page: int
    rect: tuple[float, float, float, float]


def sign(src: str, password: str | None, dest: str, folder: Path, tsa_url: str | None = None,
         name: str | None = None, cert_id: str | None = None, fields: list = (),
         appearance: Appearance | None = None, certify: bool = False) -> None:
    """Firma digitale di approvazione di `src` in `dest` (anche lo stesso file), che lascia
    firmare altri dopo (#74).

    PDF senza firme digitali (già scritto con tutto il resto da `save_with_signatures`): si
    riscrive una volta (campi con un solo widget uniti al widget, così pyHanko riconosce la
    compilazione che verrà dopo) e pyHanko aggiunge la firma. `certify` = certificazione con
    permesso 2 (solo compilazione e altre firme) invece di approvazione; vale solo qui.
    PDF già firmato: mai un salvataggio completo né un'immagine nella pagina. I valori dei campi
    (`fields`: (pagina, xref del widget, valore)) vanno in una revisione incrementale, la firma
    in un'altra; prima di scrivere `dest` si controlla che le firme che erano integre lo siano
    ancora (con le sole modifiche ammesse), altrimenti `SealError(BREAKS_SIGNATURES)`.
    `appearance` = firma visibile nel campo; None = firma invisibile. Le altre opzioni come
    `seal`. Solleva `SealError` (o sottoclassi): `dest` non è stato toccato.
    """
    _stub_aiohttp()
    from pyhanko.sign import fields as sig_fields, signers

    signer, session = _signer(folder, name, cert_id)
    try:
        try:
            with open(src, "rb") as f:
                original = f.read()
            doc = pymupdf.open(stream=original, filetype="pdf")
        except Exception as e:
            raise SealError(tr("Unable to read the document again.\n\nDetails: {error}", error=e)) from e
        try:
            if doc.needs_pass and not doc.authenticate(password or ""):
                raise SealError(tr("Invalid document password."))
            if docmdp_level(doc) == 1:
                raise SealError(LOCKED_DOCUMENT)
            signed = _signed(doc)
            names = {w.field_name for page in doc for w in page.widgets()}
            box = _field_box(doc[appearance.page], appearance.rect) if appearance is not None else None
            if not signed:
                for page, xref, value in fields:
                    _set_field(doc, page, xref, value)
                _merge_widgets(doc)
                _indirect_encrypt(doc)
                data = doc.tobytes(garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        except SealError:
            raise
        except Exception as e:
            raise SealError(tr("Error while preparing the document.\n\nDetails: {error}", error=e)) from e
        finally:
            doc.close()

        if signed:
            certify = False  # la certificazione è solo la prima firma
            data = original
            if fields:
                data = _incremental(data, password, lambda d: [_set_field(d, *item) for item in fields])
            if os.environ.get(TEST_FORBIDDEN_ENV):
                data = _incremental(data, password, lambda d: d[0].insert_text((36, 36), "forbidden change"))
            before = _verify_data(original, password, None, [])[1] or []

        field = SIGN_FIELD
        number = 1
        while field in names:
            number += 1
            field = f"{SIGN_FIELD}{number}"
        writer = _writer(data, password)
        meta = signers.PdfSignatureMetadata(
            field_name=field, certify=certify, docmdp_permissions=sig_fields.MDPPerm.FILL_FORMS,
            subfilter=sig_fields.SigSeedSubFilter.PADES, md_algorithm="sha256",
        )
        stamper = _timestamper(tsa_url) if tsa_url else None
        tmp = dest + TMP_SUFFIX
        mini = None
        try:
            if box is None:
                spec, style = sig_fields.SigFieldSpec(field), None
            else:
                page_box, shape = box
                spec = sig_fields.SigFieldSpec(field, on_page=appearance.page, box=page_box)
                style, mini = _appearance_style(shape, appearance)
            try:
                out = io.BytesIO()
                signers.PdfSigner(meta, signer, timestamper=stamper, stamp_style=style,
                                  new_field_spec=spec).sign_pdf(writer, output=out)
            except Exception as e:
                raise _sign_error(e, stamper, dest) from e
            result = out.getvalue()
            if signed:
                after = _verify_data(result, password, None, [])[1] or []
                ok = (INTACT, ALLOWED)
                for old, new in zip(before, after):
                    if old.state in ok and new.state not in ok:
                        raise SealError(BREAKS_SIGNATURES)
            try:
                with open(tmp, "wb") as f:
                    f.write(result)
                os.replace(tmp, dest)
            except OSError as e:
                raise SealError(_write_message(dest, e)) from e
        finally:
            for path in (tmp, mini):
                if path:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
    finally:
        _close_card(session)


def _set_field(doc, page: int, xref: int, value: str) -> None:
    from piedf.document import set_field_value
    set_field_value(doc[page], xref, value)


def _incremental(data: bytes, password: str | None, change) -> bytes:
    """Applica `change(doc)` con PyMuPDF in una revisione incrementale in coda a `data`
    (PyMuPDF salva in modo incrementale solo su un file)."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="piedf-firma-", suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        doc = pymupdf.open(path)
        try:
            if doc.needs_pass:
                doc.authenticate(password or "")
            change(doc)
            doc.save(path, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
        finally:
            doc.close()
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _merge_widgets(doc) -> None:
    """Campi con un solo widget figlio (come li crea MuPDF): il widget si unisce al campo, un
    solo oggetto come nei moduli dei programmi più diffusi. pyHanko non riconosce come
    compilazione un aspetto cambiato in un widget figlio: senza questo, dopo la firma ogni
    campo compilato risulterebbe una modifica non ammessa. I radio (più widget) restano così."""
    kind, fields = doc.xref_get_key(doc.pdf_catalog(), "AcroForm/Fields")
    if kind == "xref":
        fields = doc.xref_object(int(_REF.match(fields).group(1)))
    todo = [int(n) for n in _REF.findall(fields)] if kind in ("array", "xref") else []
    merged = {}  # widget → campo
    seen = set()
    while todo:
        xref = todo.pop()
        if xref in seen or not 0 < xref < doc.xref_length():
            continue
        seen.add(xref)
        kind, kids = doc.xref_get_key(xref, "Kids")
        if kind == "xref":
            kind, kids = "array", doc.xref_object(int(_REF.match(kids).group(1)))
        if kind != "array":
            continue
        refs = [int(n) for n in _REF.findall(kids)]
        kid = refs[0] if len(refs) == 1 else 0
        if (kid and doc.xref_get_key(kid, "T")[0] == "null"
                and doc.xref_get_key(kid, "Subtype") == ("name", "/Widget")):
            for key in doc.xref_get_keys(kid):
                if key != "Parent":
                    doc.xref_set_key(xref, key, doc.xref_get_key(kid, key)[1])
            doc.xref_set_key(xref, "Kids", "null")
            merged[kid] = xref
        else:
            todo += refs
    if not merged:
        return
    pattern = re.compile(r"\b(\d+)(\s+0\s+R)")

    def swap(text: str) -> str:
        return pattern.sub(lambda m: f"{merged.get(int(m.group(1)), int(m.group(1)))}{m.group(2)}", text)

    for page in doc:
        kind, annots = doc.xref_get_key(page.xref, "Annots")
        if kind == "array":
            doc.xref_set_key(page.xref, "Annots", swap(annots))
        elif kind == "xref":
            target = int(_REF.match(annots).group(1))
            doc.update_object(target, swap(doc.xref_object(target)))


def _field_box(page, rect) -> tuple[tuple[float, float, float, float], tuple[int, float, float]]:
    """(rettangolo del campo nelle coordinate PDF della pagina, (rotazione, larghezza, altezza)
    dell'aspetto) per la firma visiva nel rettangolo `rect` come si vede. Come in `writer.py` la
    firma si disegna con la rotazione della pagina, così resta dritta a schermo."""
    visible = pymupdf.Rect(rect)
    raw = visible * page.derotation_matrix  # coordinate di MuPDF della pagina non ruotata
    pdf = raw * ~page.transformation_matrix  # coordinate PDF (origine in basso a sinistra)
    pdf.normalize()
    return (pdf.x0, pdf.y0, pdf.x1, pdf.y1), (page.rotation, raw.width, raw.height)


def _appearance_style(shape, appearance: Appearance):
    """Stile di pyHanko che disegna la firma visiva, a tutta grandezza e senza bordo: la pagina
    di un PDF temporaneo con l'immagine (resta un'immagine, niente rasterizzazione)."""
    import tempfile
    from pyhanko.pdf_utils import content, layout
    from pyhanko.stamp import StaticStampStyle

    rotation, width, height = shape
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    page.insert_image(page.rect, stream=appearance.png, rotate=rotation, keep_proportion=True)
    fd, path = tempfile.mkstemp(prefix="piedf-aspetto-", suffix=".pdf")
    os.close(fd)
    doc.save(path, deflate=True)
    doc.close()
    return StaticStampStyle(
        background=content.ImportedPdfPage(path), border_width=0, background_opacity=1.0,
        background_layout=layout.SimpleBoxLayoutRule(
            x_align=layout.AxisAlignment.ALIGN_MID, y_align=layout.AxisAlignment.ALIGN_MID,
            margins=layout.Margins.uniform(0), inner_content_scaling=layout.InnerScaling.STRETCH_FILL,
        ),
    ), path


# --- Lettura del sigillo (#71) ---------------------------------------------------------------

INTACT, MODIFIED, INVALID = "intact", "modified", "invalid"
CHECKING_TEXT = tr("Checking the seal…")
INVALID_TEXT = tr("The seal of this document is not valid.")
LOCKED_TIP = tr("The document is locked")


@dataclass
class SealStatus:
    """Stato della firma di certificazione con DocMDP 1 (`seal_status`)."""

    state: str  # INTACT, MODIFIED o INVALID
    signer: str = ""  # nome nel certificato
    when: datetime.datetime | None = None  # ora della firma (della marca temporale se c'è)
    timestamped: bool = False  # marca temporale integra: «data certificata»
    own: bool = False  # stessa chiave pubblica del certificato personale di questo utente
    personal: bool = False  # certificato di un sigillo personale di PieDF


def docmdp_level(doc) -> int | None:
    """Livello DocMDP (1, 2, 3) della firma di certificazione del PDF aperto con PyMuPDF, None se
    non è certificato. Solo il catalogo (/Perms /DocMDP → /Reference): veloce, senza pyHanko."""
    try:
        kind, value = doc.xref_get_key(doc.pdf_catalog(), "Perms/DocMDP")
        if kind != "xref":
            return None
        kind, ref = doc.xref_get_key(int(_REF.match(value).group(1)), "Reference")
        if kind == "xref":
            ref = doc.xref_object(int(_REF.match(ref).group(1)))
        elif kind != "array":
            return None
        # Gli elementi (e i loro /TransformParams) possono essere oggetti a parte.
        for _ in range(2):
            ref = _REF.sub(lambda m: doc.xref_object(int(m.group(1))) if 0 < int(m.group(1)) < doc.xref_length() else "",
                           ref)
        if not re.search(r"/TransformMethod\s*/DocMDP\b", ref):
            return None
        level = re.search(r"/P\s*(\d+)", ref)
        return int(level.group(1)) if level else 2  # senza /P vale 2 (ISO 32000, 12.8.2.2)
    except Exception:
        return None


def _quiet_logs() -> None:
    """pyHanko scrive nel log ogni certificato non fidato: qui la fiducia non si verifica."""
    import logging
    for name in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


def seal_status(path: str, password: str | None = None, folder: Path | None = None) -> SealStatus | None:
    """Stato della firma di certificazione «nessuna modifica» (DocMDP 1) del PDF; None se non
    ce n'è una. Solo lettura, con pyHanko: niente catena di fiducia, niente revoca, niente rete.
    `folder` = cartella del sigillo personale (per riconoscere i PDF bloccati dall'utente)."""
    return verify(path, password, folder, roots=[])[0]


# --- Firme del documento (#73) ----------------------------------------------------------------

ALLOWED = "allowed"  # integra, con revisioni successive ammesse (altre firme, compilazione…)
SIGNATURES_CHECKING = tr("Checking the signatures…")
SIGNATURES_FAILED = tr("Unable to check the signatures of this document.")
REVOCATION_NOTE = (tr("PieDF does not check whether the certificates have been revoked: that would require an "
    "internet connection."))
STATE_TEXT = {
    INTACT: tr("Intact"),
    ALLOWED: tr("Intact, with allowed changes afterwards"),
    MODIFIED: tr("Modified after signing"),
    INVALID: tr("Not valid"),
}
KIND_TEXT = {
    None: tr("Approval signature"),
    1: tr("Certification (no changes allowed)"),
    2: tr("Certification (form filling and other signatures allowed)"),
    3: tr("Certification (form filling, annotations and other signatures allowed)"),
}
UNTRUSTED_TEXT = tr("Identity not verified by PieDF")


@dataclass
class SignatureInfo:
    """Una firma digitale del PDF (`verify`), in ordine di revisione."""

    field: str  # nome del campo
    state: str = INVALID  # INTACT, ALLOWED, MODIFIED o INVALID
    signer: str = ""  # CN del certificato
    when: datetime.datetime | None = None  # della marca temporale se c'è, altrimenti dichiarata
    timestamped: bool = False  # marca temporale integra: «data certificata»
    docmdp: int | None = None  # livello DocMDP della certificazione; None = firma di approvazione
    trusted: bool = False  # catena fino a una radice di fiducia (archivio di Windows)
    issuer: str = ""  # emittente del certificato del firmatario
    own: bool = False  # chiave di questo utente (come `SealStatus.own`)
    personal: bool = False  # sigillo personale di PieDF
    page: int = -1  # pagina del campo (da 0); -1 = firma invisibile
    rect: tuple[float, float, float, float] | None = None  # nello spazio della pagina come si vede
    end: int = 0  # fine della revisione firmata (/ByteRange): i byte del file da 0 a `end`
    details: tuple[tuple[str, str], ...] = ()  # (voce, valore) del certificato, per il dialog


def system_roots() -> tuple[list[bytes], list[bytes]]:
    """(radici, intermedie) in DER dall'archivio dei certificati di Windows ("ROOT" e "CA"),
    offline. Fuori da Windows niente. Si chiama solo nel processo della verifica."""
    if sys.platform != "win32":
        return [], []
    import ssl
    found = []
    for store in ("ROOT", "CA"):
        try:
            found.append([der for der, encoding, _ in ssl.enum_certificates(store) if encoding == "x509_asn"])
        except (OSError, AttributeError):
            found.append([])
    return found[0], found[1]


def verify(path: str, password: str | None = None, folder: Path | None = None,
           roots: list[bytes] | None = None, intermediates: list[bytes] = ()) -> tuple[SealStatus | None, list[SignatureInfo] | None]:
    """Un solo passaggio di verifica del PDF: (stato del sigillo come `seal_status`, firme).

    Ogni firma si valida una volta con pyHanko (integrità, differenze tra le revisioni, catena
    fino a `roots`; None = l'archivio di Windows). Niente revoca, niente rete. Firme None = il
    file non si legge. `folder` = cartella del sigillo personale (firme «da te»)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return SealStatus(INVALID), None
    return _verify_data(data, password, folder, roots, intermediates)


def _verify_data(data: bytes, password: str | None, folder: Path | None, roots: list[bytes] | None,
                 intermediates: list[bytes] = ()) -> tuple[SealStatus | None, list[SignatureInfo] | None]:
    """`verify` sui byte del PDF (anche non ancora scritto: `sign` controlla il risultato)."""
    _stub_aiohttp()
    _quiet_logs()
    from asn1crypto import x509
    from pyhanko.pdf_utils.crypt import AuthStatus
    from pyhanko.pdf_utils.reader import PdfFileReader

    if roots is None:
        roots, intermediates = system_roots()

    def load(items):
        out = []
        for der in items:
            try:
                cert = x509.Certificate.load(der)
                cert.native  # un certificato rovinato dell'archivio non deve fermare tutto
            except Exception:
                continue
            out.append(cert)
        return out

    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
        if reader.security_handler is not None and reader.decrypt(password or "").status == AuthStatus.FAILED:
            return SealStatus(INVALID), None
        embedded = reader.embedded_signatures
    except Exception:
        return SealStatus(INVALID), None

    trust, others = load(roots), load(intermediates)
    own = _own_keys(Path(folder)) if folder is not None else set()
    places = _signature_places(data, password)
    status = None
    certified = False
    infos = []
    for sig in embedded:
        info, result = _check_one(sig, trust, others, own, places)
        try:
            level = sig.docmdp_level
        except Exception:
            level = None
        if level is not None and not certified:
            certified = True  # conta la prima certificazione (ce n'è al più una)
            if level.value == 1:
                status = _seal_from(info, result)
        try:
            regular = sig.sig_object_type == "/Sig"
        except Exception:
            regular = True
        if regular:
            infos.append(info)
    if not certified:
        try:
            perms = reader.root.get("/Perms")
            if perms is not None and "/DocMDP" in perms:
                status = SealStatus(INVALID)  # c'è una certificazione ma non si legge
        except Exception:
            status = SealStatus(INVALID)
    return status, infos


def _check_one(sig, trust, others, own: set[bytes], places: dict):
    """(SignatureInfo, risultato di pyHanko o None) di una firma."""
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko.sign.validation.settings import KeyUsageConstraints
    from pyhanko.sign.validation.status import SignatureCoverageLevel
    from pyhanko_certvalidator import ValidationContext

    info = SignatureInfo(field=str(getattr(sig, "field_name", "") or ""))
    try:
        info.docmdp = sig.docmdp_level.value if sig.docmdp_level is not None else None
    except Exception:
        pass
    try:
        start, len1, start2, len2 = (int(n) for n in sig.byte_range)
        info.end = start2 + len2
    except Exception:
        pass
    try:
        refs = [sig.sig_field.container_ref]
        kids = sig.sig_field.get("/Kids")
        refs += list(kids) if kids is not None else []
        for ref in refs:
            place = places.get(getattr(ref, "idnum", None))
            if place is not None:
                info.page, info.rect = place
                break
    except Exception:
        pass
    try:
        cert = sig.signer_cert
        subject = cert.subject.native
        info.signer = subject.get("common_name") or cert.subject.human_friendly
        info.issuer = cert.issuer.native.get("common_name") or cert.issuer.human_friendly
        info.personal = subject.get("organization_name") == ORGANIZATION
        info.own = cert.public_key.dump() in own
        info.details = _cert_details(cert)
    except Exception:
        return info, None
    try:
        # Radici solo quelle date (`trust_roots` va scritto: senza, pyHanko legge le radici di
        # sistema con oscrypto, che l'exe non ha). Come i lettori PDF più diffusi, basta uno
        # fra digitalSignature e nonRepudiation (pyHanko di suo vuole nonRepudiation).
        def context():
            return ValidationContext(trust_roots=trust, other_certs=others, allow_fetching=False)
        usage = KeyUsageConstraints(key_usage={"digital_signature", "non_repudiation"})
        result = validate_pdf_signature(sig, context(), context(), diff_policy=_diff_policy(),
                                        key_usage_settings=usage)
    except Exception:
        return info, None
    ts = result.timestamp_validity
    info.timestamped = ts is not None and ts.intact and ts.valid
    info.when = ts.timestamp if info.timestamped else result.signer_reported_dt
    info.trusted = bool(result.trusted)
    if not (result.intact and result.valid):
        info.state = INVALID
    elif result.coverage == SignatureCoverageLevel.ENTIRE_FILE:
        info.state = INTACT
    elif result.docmdp_ok:
        # Dopo ci sono solo revisioni ammesse (altre firme, compilazione; con DocMDP 1 solo
        # le informazioni per la verifica a lungo termine).
        info.state = ALLOWED
    else:
        info.state = MODIFIED
    return info, result


def _diff_policy():
    """Le regole di pyHanko sulle revisioni dopo una firma (`DEFAULT_DIFF_POLICY`), con una sola
    differenza: dopo una certificazione con permesso 2 o 3 si può aggiungere un campo firma
    **visibile** (#74: la firma di chi firma dopo). pyHanko di suo lo vieta («più severo di
    Acrobat», dice la sua documentazione); con DocMDP 1 resta vietato comunque."""
    from pyhanko.sign.diff_analysis import policies
    from pyhanko.sign.diff_analysis.form_rules_api import FormUpdatingRule
    from pyhanko.sign.diff_analysis.rules import form_field_rules as rules

    default = policies.DEFAULT_DIFF_POLICY
    return policies.StandardDiffPolicy(
        global_rules=default.global_rules,
        form_rule=FormUpdatingRule(field_rules=[
            rules.SigFieldCreationRule(allow_new_visible_after_certify=True),
            rules.SigFieldModificationRule(),
            rules.GenericFieldModificationRule(),
        ]),
    )


def _seal_from(info: SignatureInfo, result) -> SealStatus:
    """Stato della barra del sigillo (#71) dalla firma di certificazione DocMDP 1."""
    status = SealStatus(INVALID, info.signer, info.when, info.timestamped, info.own, info.personal)
    if result is not None and info.state != INVALID:
        status.state = MODIFIED if info.state == MODIFIED else INTACT
    return status


def _signature_places(data: bytes, password: str | None) -> dict[int, tuple[int, tuple]]:
    """xref del widget → (pagina, rettangolo come si vede) dei campi firma visibili."""
    places = {}
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return places
    try:
        if doc.needs_pass:
            doc.authenticate(password or "")
        for page in doc:
            for widget in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]):
                rect = widget.rect * page.rotation_matrix
                if rect.width > 0.5 and rect.height > 0.5:
                    places[widget.xref] = (page.number, (rect.x0, rect.y0, rect.x1, rect.y1))
    except Exception:
        pass
    finally:
        doc.close()
    return places


def _cert_details(cert) -> tuple[tuple[str, str], ...]:
    """Voci del dialog «Dettagli del certificato»."""
    def when(value) -> str:
        return f"{value.astimezone():%d/%m/%Y %H:%M}"

    validity = cert["tbs_certificate"]["validity"]
    def pairs(hex_text: str) -> str:
        hex_text = hex_text.upper().rjust(len(hex_text) + len(hex_text) % 2, "0")
        return " ".join(hex_text[i:i + 2] for i in range(0, len(hex_text), 2))

    validity = cert["tbs_certificate"]["validity"]
    return (
        (tr("Subject"), cert.subject.human_friendly),
        (tr("Issuer"), cert.issuer.human_friendly),
        (tr("Valid from"), when(validity["not_before"].native)),
        (tr("Valid until"), when(validity["not_after"].native)),
        (tr("Serial number"), pairs(f"{cert.serial_number:x}")),
        (tr("SHA-256 fingerprint"), pairs(hashlib.sha256(cert.dump()).hexdigest())),
    )


def signature_lines(info: SignatureInfo) -> list[str]:
    """Righe della scheda Firme: nome, data, tipo, stato, identità."""
    notes = ([tr("by you")] if info.own else []) + ([tr("personal seal")] if info.personal else [])
    name = info.signer or tr("Unknown signer")
    if notes:
        name += f" ({', '.join(notes)})"
    if info.when is not None:
        when = info.when.astimezone()
        date = f"{when:%d/%m/%Y %H:%M}, " + (tr("certified date") if info.timestamped else tr("date declared by the signer"))
    else:
        date = tr("No date given")
    if info.trusted:
        identity = tr("Identity verified: certificate issued by {issuer}, recognized by Windows", issuer=info.issuer)
    else:
        identity = UNTRUSTED_TEXT
    return [name, date, KIND_TEXT.get(info.docmdp, KIND_TEXT[2]), STATE_TEXT[info.state], identity]


def _own_keys(folder: Path) -> set[bytes]:
    """Chiavi pubbliche (DER) dei certificati di questo utente: il sigillo personale e i
    certificati importati (#75) la cui chiave si decifra su questo PC."""
    from asn1crypto import pem, x509

    def public(path: Path) -> bytes:
        data = path.read_bytes()
        if pem.detect(data):
            data = pem.unarmor(data)[2]  # il primo blocco: il certificato, poi la catena
        return x509.Certificate.load(data).public_key.dump()

    keys = set()
    try:
        keys.add(public(folder / CERT_FILE))
    except Exception:
        pass
    for crt in sorted(folder.glob("*.crt")) if folder.is_dir() else []:
        try:
            unprotect(crt.with_suffix(".key").read_bytes())
            keys.add(public(crt))
        except Exception:
            continue
    return keys


def describe(status: SealStatus) -> str:
    """Testo della barra del sigillo."""
    if status.state == INVALID:
        return INVALID_TEXT
    who = tr("you ({name})", name=status.signer) if status.own else status.signer
    when = status.when.astimezone() if status.when is not None else None
    if status.state == MODIFIED:
        if when is None:
            return tr("Warning: the document was modified after being locked by {who}.", who=who)
        return tr("Warning: the document was modified after being locked on {date} by {who}.",
                  date=f"{when:%d/%m/%Y}", who=who)
    notes = []
    if not status.own:
        notes.append(tr("personal seal, identity not verified") if status.personal
                     else tr("identity not verified by PieDF"))
    if status.timestamped:
        notes.append(tr("certified date"))
    if when is None:
        text = tr("Signed and locked by {who}", who=who)
    else:
        text = tr("Signed and locked on {date} at {time} by {who}", date=f"{when:%d/%m/%Y}", time=f"{when:%H:%M}", who=who)
    if notes and status.own:
        return f"{text}, {', '.join(notes)}"
    return f"{text} ({', '.join(notes)})" if notes else text


def check(path: str, password: str | None, folder: str, delay: float, roots, results) -> None:
    """Processo della verifica del sigillo e delle firme (#71, #73): ("status", SealStatus |
    None, list[SignatureInfo] | None). `roots` = radici di fiducia in DER, None = archivio di
    Windows (i controlli ne passano una di prova). `delay` (secondi) solo per i controlli:
    rallenta apposta la verifica."""
    if delay:
        import time
        time.sleep(delay)
    try:
        status, signatures = verify(path, password, Path(folder), roots)
    except Exception:
        status, signatures = SealStatus(INVALID), None
    results.put(("status", status, signatures))


def verify_cli(args: list[str]) -> int:
    """`PieDF.exe --piedf-verifica <pdf> <cartella sigillo> <uscita.txt>`: scrive il testo della
    barra del sigillo (o «nessun sigillo»), per provare l'exe (`tests/check_exe.py`)."""
    src, folder, out = args
    try:
        status = seal_status(src, None, Path(folder))
        text = tr("no seal") if status is None else describe(status)
    except Exception as e:
        text = f"{type(e).__name__}: {e}"
    Path(out).write_text(text, encoding="utf-8")
    return 0


def _write_message(dest: str, error: Exception) -> str:
    return (
        tr("Unable to write “{name}”.\n\nThe folder may not be writable, or the file is open in "
            "another program.\n\nDetails: {error}", name=Path(dest).name, error=error)
    )


def cli(args: list[str]) -> int:
    """`PieDF.exe --piedf-sigilla <pdf> <destinazione> <cartella sigillo> <nome>`: sigilla senza
    finestra (B-B), per provare l'exe (`tests/check_exe.py`). L'exe non ha console: un errore
    si scrive in `<destinazione>.errore.txt`. Uscita 0 se riuscito."""
    src, dest, folder, name = args
    try:
        state = identity_state(Path(folder))
        seal(src, None, dest, Path(folder), None, name if state != "ok" else None)
        return 0
    except Exception as e:
        Path(dest + ".errore.txt").write_text(f"{type(e).__name__}: {e}", encoding="utf-8")
        return 1


def _card_errors():
    from piedf.smartcard import CardError
    return CardError


def run(src, password, dest, folder, tsa_url, name, cert_id, results) -> None:
    """Processo del sigillo: ("done",) oppure ("error", tipo, messaggio) con tipo
    "signed" / "foreign" / "timestamp" / "pin" (smart card, #76) / "error"."""
    try:
        seal(src, password, dest, Path(folder), tsa_url, name, cert_id)
        results.put(("done",))
    except AlreadySigned as e:
        results.put(("error", "signed", str(e)))
    except ForeignIdentity as e:
        results.put(("error", "foreign", str(e)))
    except TimestampFailed as e:
        results.put(("error", "timestamp", str(e)))
    except _card_errors() as e:
        results.put(("error", e.kind, str(e)))
    except SealError as e:
        results.put(("error", "error", str(e)))
    except Exception as e:
        results.put(("error", "error", tr("Error while locking the document.\n\nDetails: {error}", error=e)))


def sign_run(src, password, dest, folder, tsa_url, name, cert_id, fields, appearance, certify, results) -> None:
    """Processo della firma digitale (#74): come `run`, con `sign`."""
    try:
        sign(src, password, dest, Path(folder), tsa_url, name, cert_id, fields, appearance, certify)
        results.put(("done",))
    except ForeignIdentity as e:
        results.put(("error", "foreign", str(e)))
    except TimestampFailed as e:
        results.put(("error", "timestamp", str(e)))
    except _card_errors() as e:
        results.put(("error", e.kind, str(e)))
    except SealError as e:
        results.put(("error", "error", str(e)))
    except Exception as e:
        results.put(("error", "error", tr("Error while signing the document.\n\nDetails: {error}", error=e)))
