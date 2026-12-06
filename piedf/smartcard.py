"""Signing with a smart card or USB token over PKCS#11 (#76), without Qt.

The card's own middleware (the driver installed by the card vendor: Bit4id, Thales, IPZS for
the CIE…) exposes the card as a PKCS#11 library (a DLL). PieDF loads it only in separate
"spawn" processes: `scan_run` lists the cards and their certificates (no PIN), `signer` opens a
session with the PIN inside the seal / signing process (`sealing.run`, `sealing.sign_run`).
The PIN only goes to the library, is never saved and is not kept after the job.

The private key never leaves the card: pyHanko's `PKCS11Signer` asks the card to sign the hash.
Nothing goes over the network (the timestamp, if chosen, is the same as with the other
certificates).

`python-pkcs11` and pyHanko are imported only inside those processes; the GUI imports this
module for the constants and the dataclasses only.
"""

import datetime
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from piedf.i18n import tr

# Choice in the "Sign with:" drop-down that stands for "a smart card or token" (#76).
SMARTCARD = "pkcs11"

# PKCS#11 libraries of the middlewares used in Italy and Europe, looked for in the Windows
# system folder (64-bit, like PieDF). Only the ones present are loaded; the user can add others.
WINDOWS_LIBRARIES = (
    "ciepki.dll",          # CIE (Carta d'Identità Elettronica), IPZS "CIE ID" middleware
    "bit4xpki.dll",        # Bit4id universal middleware (Aruba, InfoCert, Namirial… tokens)
    "bit4ipki.dll",        # Bit4id, Incard cards
    "bit4opki.dll",        # Bit4id, Oberthur cards
    "bit4cpki.dll",        # Bit4id, CNS cards
    "incryptoki2.dll",     # Incard
    "asepkcs.dll",         # Athena / InfoCert
    "IDPrimePKCS11.dll",   # Thales (Gemalto) IDPrime
    "eTPKCS11.dll",        # Thales SafeNet eToken
    "siecap11.dll",        # Atos / Eviden CardOS
    "cnsPKCS11.dll",       # Siemens CNS / CRS cards
    "aetpkss1.dll",        # A.E.T. SafeSign
    "OcsCryptoki.dll",     # Oberthur / IDEMIA
    "opensc-pkcs11.dll",   # OpenSC
)
OTHER_LIBRARIES = (
    "/usr/lib/x86_64-linux-gnu/opensc-pkcs11.so", "/usr/lib/opensc-pkcs11.so",
    "/usr/local/lib/libcie-pkcs11.so", "/usr/lib/libcie-pkcs11.so",
    "/Library/OpenSC/lib/opensc-pkcs11.so",
)

SCAN_TIMEOUT = 60  # seconds: the CIE is slow to read, a dead middleware must not hang PieDF

# Object identifiers of the qualified certificate statements (ETSI EN 319 412-5).
QC_COMPLIANCE = "0.4.0.1862.1.1"
QC_SSCD = "0.4.0.1862.1.4"
# CIE certificates are issued by the Ministry of the Interior's CA.
CIE_ISSUER_WORDS = ("ministero dell'interno", "ministero dell interno")

PIN_INCORRECT = tr("Wrong PIN.")
PIN_LOCKED = tr("The PIN of the card is locked. Unlock it with the PUK using the card's program.")
PIN_FINAL_TRY = tr("Careful: one more wrong PIN locks the card.")
CARD_MISSING = tr("The card or token is no longer connected. Insert it and try again.")
NO_KEY = tr("The card has no private key for this certificate.")
NOT_FOUND = tr("The certificate is no longer on the card. Insert the right card and try again.")


class CardError(Exception):
    """Smart card error; the message is ready for the user. `kind` = "pin" for a wrong PIN
    (ask it again), "error" otherwise."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class CardCert:
    """A certificate found on a card, read without the PIN."""

    id: str  # CKA_ID in hex: the private key has the same one
    name: str  # subject CN
    issuer: str  # issuer CN or O
    expires: datetime.datetime
    signing: bool  # keyUsage with nonRepudiation (the certificate meant for signatures)
    qualified: bool  # qualified certificate (QcCompliance + QcSSCD)
    cie: bool  # issued for a CIE (authentication certificate)
    algorithm: str = "rsa"  # key algorithm: "rsa", "ec"…

    @property
    def expired(self) -> bool:
        return self.expires < datetime.datetime.now(datetime.timezone.utc)


@dataclass
class Card:
    """A token found in a slot of a library."""

    library: str
    label: str
    serial: str
    model: str
    pin_pad: bool  # PIN asked by the reader or by the middleware's own window
    final_try: bool  # one more wrong PIN locks it
    locked: bool  # user PIN locked
    certs: list[CardCert] = field(default_factory=list)


@dataclass
class CardChoice:
    """What the seal / signing process needs: library, token (by serial and label),
    certificate (CKA_ID in hex; "" = the best one found after login) and PIN (None = PIN pad)."""

    library: str
    serial: str
    label: str
    cert_id: str
    pin: str | None

    def __repr__(self) -> str:  # never the PIN in a log or a traceback
        return f"CardChoice({self.library!r}, {self.serial!r}, {self.label!r}, {self.cert_id!r}, pin=***)"


def find_libraries(extra: list[str] = ()) -> list[str]:
    """PKCS#11 libraries present on this PC: the known ones, then `extra` (chosen by the user),
    without duplicates."""
    found = []
    if sys.platform == "win32":
        system = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32"
        found = [str(system / name) for name in WINDOWS_LIBRARIES]
    else:
        found = list(OTHER_LIBRARIES)
    out, seen = [], set()
    for path in [*found, *extra]:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and os.path.isfile(path):
            seen.add(key)
            out.append(path)
    return out


def _cn(name) -> str:
    native = name.native
    return native.get("common_name") or native.get("organization_name") or name.human_friendly


def describe_cert(der: bytes, cert_id: str) -> CardCert:
    """`CardCert` from the DER of a certificate (asn1crypto, no cryptography needed)."""
    from asn1crypto import core, x509

    cert = x509.Certificate.load(der)
    usage = cert.key_usage_value.native if cert.key_usage_value is not None else set()
    qc = set()
    for ext in cert["tbs_certificate"]["extensions"]:
        if ext["extn_id"].dotted == "1.3.6.1.5.5.7.1.3":  # qcStatements, unknown to asn1crypto
            try:
                statements = core.Sequence.load(ext["extn_value"].contents)
                for i in range(len(statements)):
                    statement = core.Sequence.load(statements[i].dump())
                    qc.add(core.ObjectIdentifier.load(statement[0].dump()).dotted)
            except Exception:
                qc = set()
    issuer = _cn(cert.issuer)
    issuer_text = cert.issuer.human_friendly.lower().replace("’", "'")
    return CardCert(
        id=cert_id, name=_cn(cert.subject), issuer=issuer,
        expires=cert["tbs_certificate"]["validity"]["not_after"].native,
        signing="non_repudiation" in usage,
        qualified=QC_COMPLIANCE in qc and QC_SSCD in qc,
        cie=any(word in issuer_text for word in CIE_ISSUER_WORDS),
        algorithm=cert.public_key.algorithm,
    )


def _cert_order(cert: CardCert) -> tuple:
    """Best certificate first: not expired, then meant for signatures, then qualified."""
    return (cert.expired, not cert.signing, not cert.qualified)


def _text(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value).strip().strip("\x00").strip()


def scan(libraries: list[str]) -> tuple[list[Card], list[str]]:
    """Cards present in the slots of `libraries` and the certificates readable without a PIN.
    Returns (cards, errors per library). Runs in a separate process (`scan_run`)."""
    import pkcs11
    from pkcs11 import Attribute, ObjectClass, TokenFlag

    cards, errors = [], []
    for path in libraries:
        try:
            lib = pkcs11.lib(path)
            slots = lib.get_slots(token_present=True)
        except Exception as e:
            errors.append(f"{Path(path).name}: {str(e) or type(e).__name__}")
            continue
        for slot in slots:
            try:
                token = slot.get_token()
                flags = token.flags
                if not flags & TokenFlag.TOKEN_INITIALIZED:
                    continue  # empty slot of a token never set up
                card = Card(
                    library=path, label=_text(token.label), serial=_text(token.serial),
                    model=_text(getattr(token, "model", "")),
                    pin_pad=bool(flags & TokenFlag.PROTECTED_AUTHENTICATION_PATH),
                    final_try=bool(flags & TokenFlag.USER_PIN_FINAL_TRY),
                    locked=bool(flags & TokenFlag.USER_PIN_LOCKED),
                )
                with token.open() as session:
                    for obj in session.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
                        try:
                            card.certs.append(describe_cert(bytes(obj[Attribute.VALUE]), bytes(obj[Attribute.ID]).hex()))
                        except Exception:
                            continue  # not an X.509 certificate PieDF can read
                card.certs.sort(key=_cert_order)
                cards.append(card)
            except Exception as e:
                errors.append(f"{Path(path).name}: {str(e) or type(e).__name__}")
    return cards, errors


def scan_run(libraries: list[str], results) -> None:
    """Scanning process: ("cards", cards, errors)."""
    try:
        cards, errors = scan(libraries)
        results.put(("cards", cards, errors))
    except Exception as e:
        results.put(("cards", [], [str(e) or type(e).__name__]))


def _card_error(e: BaseException) -> CardError | None:
    """`CardError` for the PKCS#11 errors the user can do something about (also when pyHanko
    wraps them), otherwise None."""
    from pkcs11 import exceptions as ex

    seen = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, (ex.PinIncorrect, ex.PinInvalid, ex.PinLenRange)):
            return CardError(PIN_INCORRECT, "pin")
        if isinstance(e, (ex.PinLocked, ex.PinExpired)):
            return CardError(PIN_LOCKED)
        if isinstance(e, (ex.TokenNotPresent, ex.DeviceRemoved, ex.NoSuchToken, ex.TokenNotRecognised)):
            return CardError(CARD_MISSING)
        e = e.__cause__ or e.__context__
    return None


def _find_token(choice: CardChoice):
    import pkcs11

    lib = pkcs11.lib(choice.library)
    tokens = []
    for slot in lib.get_slots(token_present=True):
        try:
            tokens.append(slot.get_token())
        except Exception:
            continue
    for match in (
        lambda t: _text(t.serial) == choice.serial and _text(t.label) == choice.label,
        lambda t: _text(t.serial) == choice.serial,
        lambda t: len(tokens) == 1,
    ):
        for token in tokens:
            if match(token):
                return token
    raise CardError(CARD_MISSING)


def signer(choice: CardChoice):
    """(pyHanko `PKCS11Signer`, session to close) for `choice`, after logging in with the PIN.
    Raises `CardError`."""
    import pkcs11
    from pkcs11 import Attribute, Mechanism, ObjectClass, TokenFlag
    from pyhanko.sign.pkcs11 import PKCS11Signer

    try:
        token = _find_token(choice)
        if token.flags & TokenFlag.USER_PIN_LOCKED:
            raise CardError(PIN_LOCKED)
        pin = choice.pin if choice.pin is not None else pkcs11.PROTECTED_AUTH
        session = token.open(user_pin=pin)
    except CardError:
        raise
    except Exception as e:
        raise (_card_error(e) or CardError(tr("Unable to use the card.\n\nDetails: {error}", error=e))) from e
    try:
        keys = {bytes(k[Attribute.ID]).hex(): k for k in session.get_objects({Attribute.CLASS: ObjectClass.PRIVATE_KEY})}
        certs = []
        for obj in session.get_objects({Attribute.CLASS: ObjectClass.CERTIFICATE}):
            try:
                certs.append(describe_cert(bytes(obj[Attribute.VALUE]), bytes(obj[Attribute.ID]).hex()))
            except Exception:
                continue
        if choice.cert_id:
            cert = next((c for c in certs if c.id == choice.cert_id), None)
            if cert is None:
                raise CardError(NOT_FOUND)
            if cert.id not in keys:
                raise CardError(NO_KEY)
        else:
            usable = sorted((c for c in certs if c.id in keys), key=_cert_order)
            if not usable:
                raise CardError(NO_KEY)
            cert = usable[0]
        if cert.expired:
            raise CardError(tr("The certificate “{name}” expired on {date}.", name=cert.name,
                               date=cert.expires.astimezone().strftime("%d/%m/%Y")))
        # Some middlewares (the CIE's among them) sign only a ready DigestInfo (CKM_RSA_PKCS):
        # then pyHanko hashes and the card signs "raw".
        try:
            mechanisms = token.slot.get_mechanisms()
        except Exception:
            mechanisms = set()
        hashing = {"rsa": Mechanism.SHA256_RSA_PKCS, "ec": Mechanism.ECDSA_SHA256}.get(cert.algorithm)
        raw = bool(mechanisms) and hashing is not None and hashing not in mechanisms
        # Signature keys of qualified tokens often want the PIN again for every signature
        # (CKA_ALWAYS_AUTHENTICATE): python-pkcs11 does the context-specific login with `pin`.
        try:
            again = bool(keys[cert.id][Attribute.ALWAYS_AUTHENTICATE])
        except Exception:
            again = False
        extra = {"pin": choice.pin} if again and choice.pin is not None else None
        cert_id = bytes.fromhex(cert.id)
        return PKCS11Signer(session, cert_id=cert_id, key_id=cert_id, other_certs_to_pull=None,
                            use_raw_mechanism=raw, base_sign_kwargs=extra), session
    except CardError:
        session.close()
        raise
    except Exception as e:
        session.close()
        raise (_card_error(e) or CardError(tr("Unable to use the card.\n\nDetails: {error}", error=e))) from e


def close_quietly(session) -> None:
    if session is None:
        return
    try:
        session.close()
    except Exception:
        pass
