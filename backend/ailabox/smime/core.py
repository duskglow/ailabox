"""S/MIME (RFC 8551): certificates, signing, encryption, and reading signed or encrypted mail.

Signing, encryption and decryption use ``cryptography``'s PKCS #7 support. It doesn't
verify signatures, so ``verify`` does: asn1crypto reads the CMS structure, and
``cryptography`` checks the signature and the certificate chain. A chain counts as
trusted if it leads to a root in Mozilla's set (certifi) or to a certificate you
imported or hold yourself.

Results use the same ``Unwrapped`` and ``Signature`` types as OpenPGP, so the reader
shows both the same way.
"""

from __future__ import annotations

import base64
import hashlib
import warnings
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes
from email.message import Message
from functools import lru_cache
from typing import Any

import certifi
from asn1crypto import cms as acms  # type: ignore[import-untyped]
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers import algorithms
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.x509.verification import ExtensionPolicy, PolicyBuilder, Store

from ailabox.mail import rawmime
from ailabox.pgp.core import Signature, SignatureStatus, Unwrapped

SIGNATURE_TYPES = {"application/pkcs7-signature", "application/x-pkcs7-signature"}
MIME_TYPES = {"application/pkcs7-mime", "application/x-pkcs7-mime"}

_HASH = {
    "sha1": hashes.SHA1(),  # noqa: S303 - still common in received mail; only to verify
    "sha224": hashes.SHA224(),
    "sha256": hashes.SHA256(),
    "sha384": hashes.SHA384(),
    "sha512": hashes.SHA512(),
}


class SmimeError(Exception):
    """A certificate or message that can't be used, with a message for the user."""


# --- certificates ----------------------------------------------------------------------


@dataclass
class CertInfo:
    fingerprint: str  # SHA-256, lower-case hex
    emails: list[str]
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    can_encrypt: bool
    can_sign: bool
    self_signed: bool


def _cn(name: x509.Name) -> str:
    cns = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(cns[0].value) if cns else name.rfc4514_string()


def cert_emails(cert: x509.Certificate) -> list[str]:
    emails: list[str] = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        emails += [str(e) for e in san.value.get_values_for_type(x509.RFC822Name)]
    except x509.ExtensionNotFound:
        pass
    emails += [str(a.value) for a in cert.subject.get_attributes_for_oid(NameOID.EMAIL_ADDRESS)]
    out: list[str] = []
    for e in emails:
        if e.lower() not in out:
            out.append(e.lower())
    return out


def _key_usage(cert: x509.Certificate) -> x509.KeyUsage | None:
    try:
        return cert.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound:
        return None


def _email_protection(cert: x509.Certificate) -> bool:
    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return True
    return (
        ExtendedKeyUsageOID.EMAIL_PROTECTION in eku
        or ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE in eku
    )


def cert_info(cert: x509.Certificate) -> CertInfo:
    ku = _key_usage(cert)
    usable = _email_protection(cert)
    return CertInfo(
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
        emails=cert_emails(cert),
        subject=_cn(cert.subject),
        issuer=_cn(cert.issuer),
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        # cryptography encrypts to RSA keys only.
        can_encrypt=usable
        and isinstance(cert.public_key(), rsa.RSAPublicKey)
        and (ku is None or ku.key_encipherment),
        can_sign=usable and (ku is None or ku.digital_signature or ku.content_commitment),
        self_signed=cert.issuer == cert.subject,
    )


def load_p12(
    data: bytes, password: str | None
) -> tuple[Any, x509.Certificate, list[x509.Certificate]]:
    """The private key, certificate and chain in a PKCS #12 (.p12/.pfx) file."""
    try:
        key, cert, chain = pkcs12.load_key_and_certificates(
            data, password.encode() if password else None
        )
    except ValueError as e:
        raise SmimeError("The file couldn't be opened. Check the password.") from e
    if key is None or cert is None:
        raise SmimeError("The file has no certificate with a private key.")
    if not isinstance(key, rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey):
        raise SmimeError("Only RSA and elliptic-curve keys are supported.")
    return key, cert, list(chain)


def read_certs(data: bytes) -> list[x509.Certificate]:
    """Certificates in PEM, DER or PKCS #7 (.p7b/.p7c) form."""
    loaders = (
        x509.load_pem_x509_certificates,
        lambda d: [x509.load_der_x509_certificate(d)],
        pkcs7.load_pem_pkcs7_certificates,
        pkcs7.load_der_pkcs7_certificates,
    )
    for load in loaders:
        try:
            certs = load(data)
        except ValueError:
            continue
        if certs:
            return list(certs)
    raise SmimeError("That isn't a certificate.")


def pem(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def key_pem(key: Any) -> str:
    return str(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
    )


def load_key(text: str) -> Any:
    return serialization.load_pem_private_key(text.encode(), password=None)


# --- certificate store -------------------------------------------------------------------


@dataclass
class OwnCert:
    cert: x509.Certificate
    key: Any
    chain: list[x509.Certificate]
    emails: list[str]
    fingerprint: str


@dataclass
class CertStore:
    own: list[OwnCert] = field(default_factory=list)
    # Certificates you hold, by SHA-256 fingerprint, and those you chose to trust
    # (your own, and ones you imported) even without a certificate authority.
    known: dict[str, x509.Certificate] = field(default_factory=dict)
    trusted: set[str] = field(default_factory=set)

    def signer_for(self, email: str) -> OwnCert | None:
        email = email.lower()
        now = datetime.now(UTC)
        return next(
            (o for o in self.own if email in o.emails and o.cert.not_valid_after_utc > now), None
        )


@lru_cache(maxsize=1)
def _roots() -> tuple[x509.Certificate, ...]:
    with open(certifi.where(), "rb") as f, warnings.catch_warnings():
        # One of Mozilla's roots has a serial number cryptography warns about.
        warnings.simplefilter("ignore")
        return tuple(x509.load_pem_x509_certificates(f.read()))


def chain_trusted(
    leaf: x509.Certificate, intermediates: list[x509.Certificate], store: CertStore, at: datetime
) -> bool:
    """Does the certificate lead to a trusted root (or is it one I trust directly)?"""
    if leaf.fingerprint(hashes.SHA256()).hex() in store.trusted:
        return not (leaf.not_valid_after_utc < at or leaf.not_valid_before_utc > at)
    extra = [store.known[f] for f in store.trusted if f in store.known]
    try:
        verifier = (
            PolicyBuilder()
            .store(Store([*_roots(), *extra]))
            .time(at)
            .extension_policies(
                ca_policy=ExtensionPolicy.webpki_defaults_ca(),
                ee_policy=ExtensionPolicy.permit_all(),
            )
            .build_client_verifier()
        )
        verifier.verify(leaf, intermediates)
    except Exception:
        return False
    return _email_protection(leaf)


# --- signing and encryption ----------------------------------------------------------------


def sign_detached(inner: bytes, own: OwnCert) -> bytes:
    builder = (
        pkcs7.PKCS7SignatureBuilder().set_data(inner).add_signer(own.cert, own.key, hashes.SHA256())
    )
    for c in own.chain:
        builder = builder.add_certificate(c)
    return builder.sign(
        serialization.Encoding.DER,
        [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
    )


def encrypt(inner: bytes, recipients: list[x509.Certificate]) -> bytes:
    builder = pkcs7.PKCS7EnvelopeBuilder().set_data(inner)
    builder = builder.set_content_encryption_algorithm(algorithms.AES256)
    for c in recipients:
        builder = builder.add_recipient(c)
    return builder.encrypt(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])


def decrypt(der: bytes, store: CertStore) -> bytes:
    if not store.own:
        raise SmimeError(
            "You have no certificate to read encrypted mail. Add one in Settings → Encryption."
        )
    for own in store.own:
        try:
            return pkcs7.pkcs7_decrypt_der(der, own.cert, own.key, [])
        except ValueError:
            continue
    raise SmimeError("None of your certificates can read this message.")


def _b64(der: bytes) -> bytes:
    text = base64.b64encode(der)
    return b"\r\n".join(text[i : i + 76] for i in range(0, len(text), 76))


def _signed_entity(inner: bytes, own: OwnCert) -> tuple[bytes, bytes, str]:
    """(content-type header, multipart body, boundary) for a detached-signed entity."""
    boundary = rawmime.new_boundary()
    sig = sign_detached(inner, own)
    ctype = (
        'Content-Type: multipart/signed; protocol="application/pkcs7-signature";\r\n'
        f' micalg=sha-256; boundary="{boundary}"'
    ).encode()
    parts = [
        inner,
        b'Content-Type: application/pkcs7-signature; name="smime.p7s"\r\n'
        b"Content-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: attachment; filename="smime.p7s"\r\n'
        b"Content-Description: S/MIME Cryptographic Signature\r\n\r\n" + _b64(sig),
    ]
    body = rawmime.multipart([], ctype, boundary, parts, b"This is an S/MIME signed message\r\n")
    return ctype, body.split(b"\r\n\r\n", 1)[1], boundary


def protect(raw: bytes, signer: OwnCert | None, recipients: list[x509.Certificate]) -> bytes:
    """Sign and/or encrypt a message as S/MIME, keeping its outer headers.

    Signed: multipart/signed with a detached signature. Encrypted: the (signed, if
    signing) body in an enveloped-data application/pkcs7-mime part.
    """
    if signer is None and not recipients:
        raise SmimeError("Nothing to do.")
    try:
        outer, inner = rawmime.split_entity(raw)
    except ValueError as e:
        raise SmimeError(str(e)) from e
    if signer is not None:
        ctype, body, _ = _signed_entity(inner, signer)
        if not recipients:
            return b"\r\n".join([*outer, b"MIME-Version: 1.0", ctype]) + b"\r\n\r\n" + body
        inner = ctype + b"\r\n\r\n" + body.rstrip(b"\r\n")
    der = encrypt(inner, recipients)
    headers = [
        b'Content-Type: application/pkcs7-mime; smime-type=enveloped-data; name="smime.p7m"',
        b"Content-Transfer-Encoding: base64",
        b'Content-Disposition: attachment; filename="smime.p7m"',
        b"Content-Description: S/MIME Encrypted Message",
    ]
    return rawmime.single(outer, headers, _b64(der) + b"\r\n")


# --- verification -------------------------------------------------------------------------


@dataclass
class Verified:
    signature: Signature
    content: bytes | None  # the signed content, for opaque (signed-data) messages
    signer_cert: x509.Certificate | None


def _find_signer(sid: Any, certs: list[x509.Certificate]) -> x509.Certificate | None:
    if sid.name == "issuer_and_serial_number":
        serial = sid.chosen["serial_number"].native
        issuer = sid.chosen["issuer"].dump()
        for c in certs:
            if c.serial_number == serial and c.issuer.public_bytes() == issuer:
                return c
    elif sid.name == "subject_key_identifier":
        ski = sid.chosen.native
        for c in certs:
            try:
                ext = c.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
            except x509.ExtensionNotFound:
                continue
            if ext.value.digest == ski:
                return c
    return None


def _check_signature(cert: x509.Certificate, si: Any, data: bytes, digest: str) -> bool:
    signature = si["signature"].native
    algorithm = si["signature_algorithm"]["algorithm"].native
    pub = cert.public_key()
    hash_alg = _HASH[digest]
    try:
        if isinstance(pub, rsa.RSAPublicKey):
            if "pss" in algorithm:
                params = si["signature_algorithm"]["parameters"]
                pss_hash = _HASH.get(params["hash_algorithm"]["algorithm"].native, hash_alg)
                pub.verify(
                    signature,
                    data,
                    padding.PSS(
                        mgf=padding.MGF1(pss_hash), salt_length=int(params["salt_length"].native)
                    ),
                    pss_hash,
                )
            else:
                pub.verify(signature, data, padding.PKCS1v15(), hash_alg)
        elif isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(signature, data, ec.ECDSA(hash_alg))
        else:
            return False
    except InvalidSignature:
        return False
    return True


def verify(content: bytes | None, signature_der: bytes, store: CertStore) -> Verified:
    """Check a CMS SignedData: detached (``content`` given) or opaque (content inside)."""
    try:
        info = acms.ContentInfo.load(signature_der)
        if info["content_type"].native != "signed_data":
            raise ValueError("not signed data")
        signed = info["content"]
        certs = [
            x509.load_der_x509_certificate(c.chosen.dump())
            for c in signed["certificates"] or []
            if c.name == "certificate"
        ]
        if content is None:
            content = signed["encap_content_info"]["content"].native
        if not isinstance(content, bytes):
            raise ValueError("no content")
        signer_info = signed["signer_infos"][0]
    except Exception:
        return Verified(Signature("bad", None, None), None, None)
    cert = _find_signer(signer_info["sid"], [*certs, *store.known.values()])
    if cert is None:
        return Verified(Signature("unknown", None, None), content, None)
    meta = cert_info(cert)
    digest = signer_info["digest_algorithm"]["algorithm"].native
    if digest not in _HASH:
        return Verified(
            Signature("unknown", meta.fingerprint, meta.subject, [], meta.issuer),
            content,
            cert,
        )
    attrs = signer_info["signed_attrs"]
    signing_time = datetime.now(UTC)
    if attrs:
        values = {a["type"].native: a["values"][0].native for a in attrs}
        if values.get("message_digest") != hashlib.new(digest, content).digest():
            return Verified(
                Signature("bad", meta.fingerprint, meta.subject, meta.emails, meta.issuer),
                content,
                cert,
            )
        # The signing time in the message is the sender's claim; it isn't used to judge
        # the certificate, or a backdated one could make an expired certificate pass.
        data = b"\x31" + attrs.dump()[1:]  # signed over as a SET, not the [0] tag
    else:
        data = content
    if not _check_signature(cert, signer_info, data, digest):
        return Verified(
            Signature("bad", meta.fingerprint, meta.subject, meta.emails, meta.issuer),
            content,
            cert,
        )
    intermediates = [c for c in certs if c != cert]
    status: SignatureStatus = (
        "verified" if chain_trusted(cert, intermediates, store, signing_time) else "unknown"
    )
    # Only a trusted certificate's addresses were vouched for. An untrusted one can list
    # any address, so it doesn't count as matching the sender.
    emails = meta.emails if status == "verified" else []
    return Verified(
        Signature(status, meta.fingerprint, meta.subject, emails, meta.issuer), content, cert
    )


# --- reading messages -----------------------------------------------------------------------


def _der(cert: x509.Certificate | None) -> bytes | None:
    return cert.public_bytes(serialization.Encoding.DER) if cert is not None else None


def _smime_type(part: Message) -> str:
    return str(part.get_param("smime-type") or "").lower()


def is_smime(raw_top: Message) -> bool:
    ctype = raw_top.get_content_type().lower()
    protocol = str(raw_top.get_param("protocol") or "").lower()
    return ctype in MIME_TYPES or (ctype == "multipart/signed" and protocol in SIGNATURE_TYPES)


def _detached(raw: bytes, msg: Message, store: CertStore) -> Unwrapped:
    parts: Any = msg.get_payload()
    boundary = msg.get_boundary()
    if not isinstance(parts, list) or len(parts) != 2 or not boundary:
        return Unwrapped(method="smime", error="The signed message is malformed.")
    content = rawmime.first_part_bytes(raw, boundary)
    sig = parts[1].get_payload(decode=True)
    if content is None or not isinstance(sig, bytes):
        return Unwrapped(method="smime", error="The signed message is malformed.")
    checked = verify(content, sig, store)
    return Unwrapped(
        method="smime", signature=checked.signature, signer_cert=_der(checked.signer_cert)
    )


def unwrap(raw: bytes, store: CertStore) -> Unwrapped | None:
    """Decrypt or verify an S/MIME message. None: it isn't one."""
    msg = message_from_bytes(raw)
    if not is_smime(msg):
        return None
    if msg.get_content_type().lower() == "multipart/signed":
        return _detached(raw, msg, store)
    der = msg.get_payload(decode=True)
    if not isinstance(der, bytes):
        return Unwrapped(method="smime", error="The S/MIME message is malformed.")
    kind = _smime_type(msg)
    if kind == "signed-data":
        checked = verify(None, der, store)
        return Unwrapped(
            method="smime",
            signature=checked.signature,
            entity=checked.content,
            signer_cert=_der(checked.signer_cert),
        )
    try:
        entity = decrypt(der, store)
    except SmimeError as e:
        return Unwrapped(method="smime", encrypted=True, error=str(e))
    inner = message_from_bytes(entity)
    if is_smime(inner):  # signed, then encrypted
        nested = unwrap(entity, store)
        if nested is not None:
            if nested.entity is None and inner.get_content_type().lower() == "multipart/signed":
                parts: Any = inner.get_payload()
                nested.entity = parts[0].as_bytes() if isinstance(parts, list) else entity
            nested.encrypted = True
            return nested
    return Unwrapped(method="smime", encrypted=True, entity=entity)
