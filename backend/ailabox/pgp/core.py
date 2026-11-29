"""OpenPGP for mail: keys, PGP/MIME (RFC 3156), inline PGP and Autocrypt headers.

The cryptography is Sequoia-PGP's, through pysequoia. This module keeps pysequoia
behind a small API so the rest of Ailabox deals in bytes, armored text and plain data:

- ``Keyring`` holds my secret keys and the public keys I know, and answers "which key
  made this signature" by subkey fingerprint.
- ``unwrap`` reads a received message: decrypts multipart/encrypted or inline PGP and
  checks multipart/signed or cleartext signatures.
- ``protect`` turns an ordinary message (as the mail server built it) into a signed
  and/or encrypted PGP/MIME message, keeping its headers.
"""

from __future__ import annotations

import base64
import re
import warnings
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import Message
from email.utils import parseaddr
from typing import Any, Literal

from ailabox.mail import rawmime

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import pysequoia as sq

# verified: a key I hold made it. unknown: I don't have the key. bad: the content changed.
# unchecked: signed, but this kind of message can't be checked yet (see decrypt).
SignatureStatus = Literal["verified", "unknown", "bad", "unchecked"]

_KEY_TAGS = ("PublicKey", "PublicSubkey", "SecretKey", "SecretSubkey")

# GnuPG 2.4 encrypts in its own OCB format (LibrePGP) to keys that GnuPG made and that
# advertise it. Sequoia doesn't read that format; RFC 9580 standardised another.
OCB_MESSAGE = (
    "This message uses GnuPG's OCB encryption format, which Ailabox can't read. It happens "
    "when the key it was encrypted to was made by GnuPG 2.4. Use a key made in Ailabox, or "
    "turn off AEAD in that key's preferences in GnuPG."
)


class PgpError(Exception):
    """A key or message that can't be used, with a message for the user."""


# --- keys ------------------------------------------------------------------------------


@dataclass
class KeyInfo:
    fingerprint: str
    user_ids: list[str]
    emails: list[str]  # lower-case
    expires_at: datetime | None
    revoked: bool
    can_encrypt: bool
    subkeys: list[str]  # all key fingerprints, primary first (lower-case hex)
    created_at: datetime | None


def _subkeys(data: bytes) -> tuple[list[str], datetime | None]:
    fprs: list[str] = []
    created: datetime | None = None
    for pkt in sq.packet.PacketPile.from_bytes(data):
        tag = str(pkt.tag).rsplit(".", 1)[-1]
        if tag in _KEY_TAGS and pkt.fingerprint:
            fprs.append(str(pkt.fingerprint).lower())
            if created is None and pkt.key_created is not None:
                created = pkt.key_created
    return fprs, created


def key_info(cert: Any) -> KeyInfo:
    user_ids = [str(u) for u in cert.user_ids]
    emails = []
    for uid in user_ids:
        address = parseaddr(uid)[1] or (uid if "@" in uid else "")
        if address and address.lower() not in emails:
            emails.append(address.lower())
    subkeys, created = _subkeys(bytes(cert))
    try:
        sq.encrypt(b"x", recipients=[cert])
        can_encrypt = True
    except Exception:
        can_encrypt = False
    expires = cert.expiration
    return KeyInfo(
        fingerprint=str(cert.fingerprint).lower(),
        user_ids=user_ids,
        emails=emails,
        expires_at=expires.astimezone(UTC) if expires else None,
        revoked=bool(cert.is_revoked),
        can_encrypt=can_encrypt,
        subkeys=subkeys,
        created_at=created,
    )


def generate(name: str, email: str) -> Any:
    """A new key (Ed25519 signing, X25519 encryption), valid for three years.

    It's a version 4 key (RFC 4880), which every current OpenPGP program reads. Version 6
    keys (RFC 9580) encrypt in a format GnuPG 2.4 and many other apps can't open yet.
    """
    uid = f"{name} <{email}>" if name else f"<{email}>"
    return sq.Tsk.generate(
        user_id=uid,
        profile=sq.Profile.RFC4880,
        cipher_suite=sq.CipherSuite.Cv25519,
        validity_seconds=3 * 365 * 86400,
    )


def public_part(tsk: Any) -> Any:
    return tsk.extract_certificate()


def read_public(data: bytes) -> list[Any]:
    """Every certificate in armored or binary data, as public keys only."""
    try:
        certs = sq.Cert.split_bytes(data)
    except Exception as e:
        raise PgpError("That isn't an OpenPGP key.") from e
    if not certs:
        raise PgpError("That isn't an OpenPGP key.")
    # Re-reading the armored public form drops any secret material.
    return [sq.Cert.from_bytes(str(c).encode()) for c in certs]


def read_secret(data: bytes, passphrase: str | None) -> Any:
    """A secret key, checking that it unlocks with the passphrase (if it has one)."""
    try:
        tsk = sq.Tsk.from_bytes(data)
    except Exception as e:
        raise PgpError("That isn't an OpenPGP secret key.") from e
    try:
        tsk.signer(passphrase)
        tsk.decryptor(passphrase)
    except Exception as e:
        raise PgpError(
            "The passphrase doesn't unlock this key."
            if passphrase
            else "This key needs its passphrase."
        ) from e
    return tsk


def cert_from_text(armored: str) -> Any:
    return sq.Cert.from_bytes(armored.encode())


def tsk_from_text(armored: str) -> Any:
    return sq.Tsk.from_bytes(armored.encode())


# --- keyring ----------------------------------------------------------------------------


@dataclass
class OwnKey:
    tsk: Any
    passphrase: str | None
    emails: list[str]
    fingerprint: str


@dataclass
class KeyringSpec:
    """A keyring as armored text, to rebuild it in another process (see isolate.py)."""

    own: list[tuple[str, str | None, list[str], str]] = field(default_factory=list)
    public: list[tuple[str, list[str]]] = field(default_factory=list)


@dataclass
class Keyring:
    own: list[OwnKey] = field(default_factory=list)
    spec: KeyringSpec = field(default_factory=KeyringSpec)
    certs: list[Any] = field(default_factory=list)  # everyone's public keys, mine included
    _by_subkey: dict[str, Any] = field(default_factory=dict)
    # The addresses each key is trusted for, by primary fingerprint. A key's user IDs
    # can claim any address; a key learned from mail is only bound to the address it
    # came from (pgp/store.py), and that's what decides whether a signature matches.
    _bound: dict[str, list[str]] = field(default_factory=dict)

    def add_cert(self, cert: Any, emails: list[str] | None = None) -> None:
        info = key_info(cert)
        self.certs.append(cert)
        self._bound[info.fingerprint] = [
            e.lower() for e in (info.emails if emails is None else emails)
        ]
        for fpr in info.subkeys:
            self._by_subkey[fpr] = cert

    def emails_for(self, info: KeyInfo) -> list[str]:
        return self._bound.get(info.fingerprint, info.emails)

    def find(self, key_id: str) -> Any | None:
        """The certificate holding a (sub)key, by fingerprint or 16-hex key ID."""
        key_id = key_id.lower()
        if key_id in self._by_subkey:
            return self._by_subkey[key_id]
        return next((c for f, c in self._by_subkey.items() if f.endswith(key_id)), None)

    def signer_for(self, email: str) -> OwnKey | None:
        email = email.lower()
        return next((k for k in self.own if email in k.emails), None)


@dataclass
class Signature:
    status: SignatureStatus
    fingerprint: str | None  # the signer's primary key, when known
    signer: str | None  # its first user ID (S/MIME: the certificate's subject)
    emails: list[str] = field(default_factory=list)
    issuer: str | None = None  # S/MIME: who issued the certificate


def _signature_from(valid: Iterable[Any], keyring: Keyring) -> Signature | None:
    for v in valid:
        fpr = str(getattr(v, "certificate", "") or "").lower()
        cert = keyring.find(fpr) if fpr else None
        info = key_info(cert) if cert is not None else None
        return Signature(
            status="verified",
            fingerprint=fpr or None,
            signer=info.user_ids[0] if info and info.user_ids else None,
            emails=keyring.emails_for(info) if info else [],
        )
    return None


def _unverified(asked: list[str], keyring: Keyring) -> Signature:
    """A signature that didn't verify: "bad" if I know the key, else "unknown"."""
    for key_id in asked:
        cert = keyring.find(key_id)
        if cert is not None:
            info = key_info(cert)
            return Signature(
                "bad",
                info.fingerprint,
                info.user_ids[0] if info.user_ids else None,
                keyring.emails_for(info),
            )
    return Signature("unknown", asked[0].lower() if asked else None, None)


def _unchecked(asked: list[str], keyring: Keyring) -> Signature:
    """Signed by this key (if I hold it), but not checked."""
    for key_id in asked:
        cert = keyring.find(key_id)
        if cert is not None:
            info = key_info(cert)
            return Signature(
                "unchecked",
                info.fingerprint,
                info.user_ids[0] if info.user_ids else None,
                keyring.emails_for(info),
            )
    return Signature("unchecked", asked[0].lower() if asked else None, None)


def _store(keyring: Keyring, asked: list[str]) -> Any:
    def store(ids: list[str]) -> list[Any]:
        asked.extend(str(i) for i in ids)
        found = [keyring.find(str(i)) for i in ids]
        return [c for c in found if c is not None]

    return store


def decrypt(data: bytes, keyring: Keyring) -> tuple[bytes, Signature | None]:
    """Decrypt with whichever of my keys can, and check any signature inside."""
    if not keyring.own:
        raise PgpError("You have no key to read encrypted mail. Add one in Settings → Encryption.")
    for key in keyring.own:
        try:
            decryptor = key.tsk.decryptor(key.passphrase)
        except Exception:  # noqa: S112 - a key that won't unlock: try the next
            continue
        asked: list[str] = []
        try:
            result = sq.decrypt(data, decryptor=decryptor, store=_store(keyring, asked))
            return bytes(result.bytes or b""), _signature_from(result.valid_sigs, keyring)
        except Exception as e:
            text = str(e)
            if "No key to decrypt" in text:
                continue
            if "AEAD Encrypted Data Packet" in text:
                raise PgpError(OCB_MESSAGE) from e
            unchecked = "Unexpected message structure" in text
            if "Signature verification failed" not in text and not unchecked:
                raise PgpError("The encrypted message is damaged.") from e
        try:
            plain = sq.decrypt(data, decryptor=decryptor)
        except Exception as e:
            raise PgpError("The encrypted message is damaged.") from e
        if unchecked and asked:
            # pysequoia 0.1.36 can't check a signature inside compressed encrypted data
            # (GnuPG compresses by default). Decrypt, and say the signature is unchecked.
            return bytes(plain.bytes or b""), _unchecked(asked, keyring)
        # Signed, but not by a key that verifies: decrypt without checking.
        return bytes(plain.bytes or b""), (_unverified(asked, keyring) if asked else None)
    raise PgpError("None of your keys can read this message.")


def verify_detached(content: bytes, signature: bytes, keyring: Keyring) -> Signature:
    try:
        sig = sq.Sig.from_bytes(signature)
    except Exception:
        return Signature("bad", None, None)
    asked: list[str] = []
    try:
        result = sq.verify(bytes=content, store=_store(keyring, asked), signature=sig)
    except Exception:
        issuer = str(sig.issuer_fingerprint or sig.issuer_key_id or "")
        return _unverified(asked or ([issuer] if issuer else []), keyring)
    return _signature_from(result.valid_sigs, keyring) or Signature("bad", None, None)


def verify_cleartext(data: bytes, keyring: Keyring) -> tuple[bytes, Signature]:
    asked: list[str] = []
    try:
        result = sq.verify(bytes=data, store=_store(keyring, asked))
        sig = _signature_from(result.valid_sigs, keyring) or Signature("bad", None, None)
        return bytes(result.bytes or b""), sig
    except Exception:
        return _strip_cleartext(data), _unverified(asked, keyring)


def _strip_cleartext(data: bytes) -> bytes:
    """The text of a cleartext-signed message without checking it (RFC 9580 7)."""
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    # Plain string searches: a backtracking pattern here could be made to run for hours.
    body = text
    start = text.find("-----BEGIN PGP SIGNED MESSAGE-----\n")
    if start >= 0:
        blank = text.find("\n\n", start)  # the armor headers end at an empty line
        if blank >= 0:
            sig = text.find("\n-----BEGIN PGP SIGNATURE-----", blank + 1)
            if sig >= 0:
                body = text[blank + 2 : sig]
    return "\n".join(
        line[2:] if line.startswith("- ") else line for line in body.split("\n")
    ).encode()


# --- reading messages --------------------------------------------------------------------


@dataclass
class Unwrapped:
    encrypted: bool = False
    signature: Signature | None = None
    entity: bytes | None = None  # the decrypted MIME entity (PGP/MIME)
    text: str | None = None  # the decrypted or verified text (inline PGP)
    error: str | None = None
    method: Literal["openpgp", "smime"] = "openpgp"
    signer_cert: bytes | None = None  # S/MIME: the signer's certificate (DER), to keep


def _ctype(part: Message) -> str:
    return part.get_content_type().lower()


def _signed(raw: bytes, msg: Message, keyring: Keyring) -> Unwrapped:
    parts: Any = msg.get_payload()
    boundary = msg.get_boundary()
    if not isinstance(parts, list) or len(parts) != 2 or not boundary:
        return Unwrapped(error="The signed message is malformed.")
    content = rawmime.first_part_bytes(raw, boundary)
    sig = parts[1].get_payload(decode=True)
    if content is None or not isinstance(sig, bytes):
        return Unwrapped(error="The signed message is malformed.")
    return Unwrapped(signature=verify_detached(content, sig, keyring))


def keyring_from_spec(spec: KeyringSpec) -> Keyring:
    ring = Keyring()
    for armored, emails in spec.public:
        ring.add_cert(cert_from_text(armored), emails)
    for secret, phrase, emails, fingerprint in spec.own:
        ring.own.append(OwnKey(tsk_from_text(secret), phrase, emails, fingerprint))
    return ring


def unwrap_with_spec(raw: bytes, spec: KeyringSpec) -> Unwrapped | None:
    """``unwrap`` for the isolated worker process."""
    return unwrap(raw, keyring_from_spec(spec))


def unwrap(raw: bytes, keyring: Keyring) -> Unwrapped | None:
    """Decrypt or verify a received message. None: it isn't signed or encrypted."""
    msg = message_from_bytes(raw)
    ctype = _ctype(msg)
    protocol = str(msg.get_param("protocol") or "").lower() if msg.is_multipart() else ""
    if ctype == "multipart/encrypted" and protocol == "application/pgp-encrypted":
        parts: Any = msg.get_payload()
        data = (
            parts[1].get_payload(decode=True)
            if isinstance(parts, list) and len(parts) == 2
            else None
        )
        if not isinstance(data, bytes):
            return Unwrapped(encrypted=True, error="The encrypted message is malformed.")
        try:
            entity, signature = decrypt(data, keyring)
        except PgpError as e:
            return Unwrapped(encrypted=True, error=str(e))
        inner = message_from_bytes(entity)
        if _ctype(inner) == "multipart/signed":  # signed, then encrypted (RFC 3156 6.1)
            checked = _signed(entity, inner, keyring)
            inner_parts: Any = inner.get_payload()
            first = inner_parts[0] if isinstance(inner_parts, list) else inner
            return Unwrapped(
                encrypted=True,
                signature=checked.signature or signature,
                entity=first.as_bytes(),
                error=checked.error,
            )
        return Unwrapped(encrypted=True, signature=signature, entity=entity)
    if ctype == "multipart/signed" and protocol == "application/pgp-signature":
        return _signed(raw, msg, keyring)
    for part in msg.walk():
        if _ctype(part) != "text/plain" or part.get_filename():
            continue
        body = part.get_payload(decode=True)
        if not isinstance(body, bytes):
            continue
        if b"-----BEGIN PGP MESSAGE-----" in body:
            block = body[body.index(b"-----BEGIN PGP MESSAGE-----") :]
            try:
                plain, signature = decrypt(block, keyring)
            except PgpError as e:
                return Unwrapped(encrypted=True, error=str(e))
            charset = part.get_content_charset() or "utf-8"
            return Unwrapped(
                encrypted=True, signature=signature, text=plain.decode(charset, "replace")
            )
        if b"-----BEGIN PGP SIGNED MESSAGE-----" in body:
            block = body[body.index(b"-----BEGIN PGP SIGNED MESSAGE-----") :]
            plain, signature = verify_cleartext(block, keyring)
            charset = part.get_content_charset() or "utf-8"
            return Unwrapped(signature=signature, text=plain.decode(charset, "replace"))
        break
    return None


@dataclass
class EntityPart:
    index: int
    type: str
    name: str
    size: int
    cid: str | None
    inline: bool


@dataclass
class Rendered:
    html: str | None
    text: str | None
    parts: list[EntityPart]


def render_entity(entity: bytes) -> Rendered:
    """The readable body and the attachments of a decrypted MIME entity."""
    msg = message_from_bytes(entity, policy=policy.default)
    html = text = None
    parts: list[EntityPart] = []
    for i, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        ctype = _ctype(part)
        disposition = (part.get_content_disposition() or "").lower()
        name = part.get_filename()
        if ctype == "text/html" and html is None and disposition != "attachment" and not name:
            html = str(part.get_content())
            continue
        if ctype == "text/plain" and text is None and disposition != "attachment" and not name:
            text = str(part.get_content())
            continue
        payload = part.get_payload(decode=True)
        cid = (part.get("Content-ID") or "").strip().strip("<>") or None
        parts.append(
            EntityPart(
                index=i,
                type=ctype,
                name=name or ("image" if ctype.startswith("image/") else "attachment"),
                size=len(payload) if isinstance(payload, bytes) else 0,
                cid=cid,
                inline=disposition == "inline" or (cid is not None and disposition != "attachment"),
            )
        )
    return Rendered(html=html, text=text, parts=parts)


def entity_part(entity: bytes, index: int) -> tuple[bytes, str, str]:
    """One part of a decrypted entity: (bytes, content type, file name)."""
    msg = message_from_bytes(entity, policy=policy.default)
    for i, part in enumerate(msg.walk()):
        if i == index and not part.is_multipart():
            payload = part.get_payload(decode=True)
            return (
                payload if isinstance(payload, bytes) else b"",
                _ctype(part),
                part.get_filename() or "attachment",
            )
    raise PgpError("No such part.")


# --- sending -----------------------------------------------------------------------------

_HASHES = {"SHA256": "sha256", "SHA384": "sha384", "SHA512": "sha512", "SHA224": "sha224"}


def protect(raw: bytes, signer: OwnKey | None, recipients: list[Any]) -> bytes:
    """Sign and/or encrypt a message as PGP/MIME, keeping its outer headers.

    With recipients, the body is encrypted to them (signed too, with a signer). Without,
    it's signed: multipart/signed with a detached signature over the exact body part.
    """
    if signer is None and not recipients:
        raise PgpError("Nothing to do.")
    try:
        outer, inner = rawmime.split_entity(raw)
    except ValueError as e:
        raise PgpError(str(e)) from e
    boundary = rawmime.new_boundary()
    if recipients:
        sign = signer.tsk.signer(signer.passphrase) if signer else None
        armored = sq.encrypt(inner, recipients=recipients, signer=sign, armor=True)
        ctype = (
            f'Content-Type: multipart/encrypted; protocol="application/pgp-encrypted";\r\n'
            f' boundary="{boundary}"'
        ).encode()
        parts = [
            b"Content-Type: application/pgp-encrypted\r\n"
            b"Content-Description: PGP/MIME version identification\r\n\r\nVersion: 1",
            b'Content-Type: application/octet-stream; name="encrypted.asc"\r\n'
            b"Content-Description: OpenPGP encrypted message\r\n"
            b'Content-Disposition: inline; filename="encrypted.asc"\r\n\r\n'
            + rawmime.canonical(bytes(armored)).rstrip(b"\r\n"),
        ]
        preamble = b"This is an OpenPGP/MIME encrypted message (RFC 4880 and 3156)\r\n"
    else:
        assert signer is not None
        # RFC 3156 5: the part is signed exactly as sent, in canonical CRLF form.
        armored = sq.sign(
            signer.tsk.signer(signer.passphrase), inner, mode=sq.SignatureMode.DETACHED, armor=True
        )
        hash_name = str(sq.Sig.from_bytes(bytes(armored)).hash_algorithm).rsplit(".", 1)[-1]
        micalg = "pgp-" + _HASHES.get(hash_name.upper(), hash_name.lower())
        ctype = (
            f'Content-Type: multipart/signed; micalg="{micalg}";\r\n'
            f' protocol="application/pgp-signature"; boundary="{boundary}"'
        ).encode()
        parts = [
            inner,
            b'Content-Type: application/pgp-signature; name="signature.asc"\r\n'
            b"Content-Description: OpenPGP digital signature\r\n"
            b'Content-Disposition: attachment; filename="signature.asc"\r\n\r\n'
            + rawmime.canonical(bytes(armored)).rstrip(b"\r\n"),
        ]
        preamble = b"This is an OpenPGP/MIME signed message (RFC 4880 and 3156)\r\n"
    return rawmime.multipart(outer, ctype, boundary, parts, preamble)


# --- Autocrypt (https://autocrypt.org/level1.html) ----------------------------------------


def autocrypt_header(address: str, cert: Any, prefer_encrypt: bool = False) -> str:
    """An Autocrypt header value, folded for raw use (each line under 78 octets)."""
    keydata = base64.b64encode(bytes(cert)).decode()
    lines = [
        f"addr={address};" + (" prefer-encrypt=mutual;" if prefer_encrypt else "") + " keydata="
    ]
    lines += [keydata[i : i + 72] for i in range(0, len(keydata), 72)]
    return "\r\n ".join(lines)


@dataclass
class AutocryptKey:
    address: str
    prefer_encrypt: bool
    cert: Any


def parse_autocrypt(value: str) -> AutocryptKey | None:
    attrs: dict[str, str] = {}
    for item in re.sub(r"\s+", "", value).split(";"):
        if "=" in item:
            k, v = item.split("=", 1)
            attrs[k.strip().lower()] = v.strip()
    if any(not k.startswith("_") and k not in ("addr", "prefer-encrypt", "keydata") for k in attrs):
        return None  # unknown critical attribute: ignore the header (spec 2.1.1)
    if "addr" not in attrs or "keydata" not in attrs:
        return None
    try:
        cert = sq.Cert.from_bytes(
            base64.b64decode(attrs["keydata"] + "=" * (-len(attrs["keydata"]) % 4))
        )
    except Exception:
        return None
    return AutocryptKey(attrs["addr"].lower(), attrs.get("prefer-encrypt") == "mutual", cert)


def armor_public(cert: Any) -> str:
    return str(cert)


def armor_secret(tsk: Any) -> str:
    return str(tsk)
