"""S/MIME core with an invented CA and certificates: sign, encrypt, verify, import."""

from __future__ import annotations

import datetime as dt

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from neutron.smime import core

RAW = (
    b"From: Ann <ann@example.com>\r\nTo: bo@example.org\r\nSubject: Hello\r\n"
    b"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n"
    b"Content-Transfer-Encoding: quoted-printable\r\n\r\nHi Bo =E2=9C=93\r\n"
)
NOW = dt.datetime.now(dt.UTC)


def _name(cn: str, email: str | None = None) -> x509.Name:
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    if email:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, email))
    return x509.Name(attrs)


def _ca() -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("Invented Test CA"))
        .issuer_name(_name("Invented Test CA"))
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(NOW - dt.timedelta(days=1))
        .not_valid_after(NOW + dt.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _leaf(ca: tuple[rsa.RSAPrivateKey, x509.Certificate], email: str) -> core.OwnCert:
    ca_key, ca_cert = ca
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(email.split("@")[0].title(), email))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - dt.timedelta(days=1))
        .not_valid_after(NOW + dt.timedelta(days=300))
        .add_extension(x509.SubjectAlternativeName([x509.RFC822Name(email)]), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), critical=False
        )
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, False, False, False, False),
            critical=True,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    info = core.cert_info(cert)
    return core.OwnCert(cert, key, [ca_cert], info.emails, info.fingerprint)


@pytest.fixture(scope="module")
def pki() -> dict[str, object]:
    ca = _ca()
    return {"ca": ca, "ann": _leaf(ca, "ann@example.com"), "bo": _leaf(ca, "bo@example.org")}


def _store(own: core.OwnCert | None, trust_ca: x509.Certificate | None = None) -> core.CertStore:
    store = core.CertStore()
    if own:
        store.own.append(own)
        store.known[own.fingerprint] = own.cert
        store.trusted.add(own.fingerprint)
    if trust_ca is not None:
        fpr = trust_ca.fingerprint(hashes.SHA256()).hex()
        store.known[fpr] = trust_ca
        store.trusted.add(fpr)
    return store


def test_cert_info(pki: dict[str, object]) -> None:
    ann = pki["ann"]
    assert isinstance(ann, core.OwnCert)
    info = core.cert_info(ann.cert)
    assert info.emails == ["ann@example.com"] and info.subject == "Ann"
    assert info.issuer == "Invented Test CA" and info.can_encrypt and info.can_sign
    assert not info.self_signed
    (again,) = core.read_certs(core.pem(ann.cert).encode())
    assert again == ann.cert
    with pytest.raises(core.SmimeError):
        core.read_certs(b"nope")


def test_signed(pki: dict[str, object]) -> None:
    ann, bo, (_, ca_cert) = pki["ann"], pki["bo"], pki["ca"]  # type: ignore[misc]
    signed = core.protect(RAW, ann, [])
    assert b"multipart/signed" in signed and b"application/pkcs7-signature" in signed
    assert b"Subject: Hello" in signed
    trusted = core.unwrap(signed, _store(bo, ca_cert))
    assert trusted is not None and trusted.method == "smime" and not trusted.encrypted
    assert trusted.signature is not None and trusted.signature.status == "verified"
    assert trusted.signature.emails == ["ann@example.com"]
    assert trusted.signature.issuer == "Invented Test CA" and trusted.signer_cert
    # A CA nobody trusts: the signature is sound but the certificate can't be vouched for.
    untrusted = core.unwrap(signed, _store(bo))
    assert untrusted is not None and untrusted.signature
    assert untrusted.signature.status == "unknown"
    bad = core.unwrap(signed.replace(b"Hi Bo", b"Hi Bob"), _store(bo, ca_cert))
    assert bad is not None and bad.signature and bad.signature.status == "bad"
    lf = core.unwrap(signed.replace(b"\r\n", b"\n"), _store(bo, ca_cert))
    assert lf is not None and lf.signature and lf.signature.status == "verified"


def test_encrypted(pki: dict[str, object]) -> None:
    ann, bo, (_, ca_cert) = pki["ann"], pki["bo"], pki["ca"]  # type: ignore[misc]
    sealed = core.protect(RAW, ann, [bo.cert, ann.cert])
    assert b"enveloped-data" in sealed and b"Hi Bo" not in sealed
    opened = core.unwrap(sealed, _store(bo, ca_cert))
    assert opened is not None and opened.encrypted and opened.entity is not None
    assert b"Hi Bo =E2=9C=93" in opened.entity
    assert opened.signature and opened.signature.status == "verified"
    mine = core.unwrap(sealed, _store(ann, ca_cert))
    assert mine is not None and mine.entity is not None
    stranger = _leaf(pki["ca"], "eve@example.net")  # type: ignore[arg-type]
    denied = core.unwrap(sealed, _store(stranger, ca_cert))
    assert denied is not None and denied.error and denied.entity is None
    plain = core.unwrap(core.protect(RAW, None, [bo.cert]), _store(bo))
    assert plain is not None and plain.entity and plain.signature is None


def test_opaque_signed(pki: dict[str, object]) -> None:
    ann, bo, (_, ca_cert) = pki["ann"], pki["bo"], pki["ca"]  # type: ignore[misc]
    inner = b"Content-Type: text/plain\r\n\r\nOpaque hello"
    der = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(inner)
        .add_signer(ann.cert, ann.key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )
    import base64

    raw = (
        b"From: ann@example.com\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: application/pkcs7-mime; smime-type=signed-data; name=smime.p7m\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n" + base64.encodebytes(der)
    )
    got = core.unwrap(raw, _store(bo, ca_cert))
    assert got is not None and got.entity == inner
    assert got.signature and got.signature.status == "verified"


def test_p12_import(pki: dict[str, object]) -> None:
    ann = pki["ann"]
    assert isinstance(ann, core.OwnCert)
    blob = pkcs12.serialize_key_and_certificates(
        b"ann",
        ann.key,
        ann.cert,
        ann.chain,
        serialization.BestAvailableEncryption(b"invented-pass"),
    )
    key, cert, chain = core.load_p12(blob, "invented-pass")
    assert cert == ann.cert and chain == ann.chain
    assert core.load_key(core.key_pem(key)).private_numbers() == ann.key.private_numbers()
    with pytest.raises(core.SmimeError):
        core.load_p12(blob, "wrong")
