"""OpenPGP core: keys, PGP/MIME signing and encryption, inline PGP, Autocrypt (invented keys)."""

from __future__ import annotations

import base64

import pytest

from ailabox.pgp import core

RAW = (
    b"From: Ann <ann@example.com>\r\n"
    b"To: <bo@example.org>\r\n"
    b"Subject: Hello\r\n"
    b"Message-ID: <x1@example.com>\r\n"
    b"MIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="b1"\r\n'
    b"\r\n"
    b"--b1\r\n"
    b'Content-Type: text/html; charset="utf-8"\r\n'
    b"Content-Transfer-Encoding: quoted-printable\r\n"
    b"\r\n"
    b'<p>Hi Bo =E2=9C=93</p><img src=3D"cid:pic1">\r\n'
    b"--b1\r\n"
    b"Content-Type: image/png\r\n"
    b"Content-Disposition: inline\r\n"
    b"Content-ID: <pic1>\r\n"
    b"Content-Transfer-Encoding: base64\r\n"
    b"\r\n"
    b"iVBORw0KGgo=\r\n"
    b"--b1\r\n"
    b'Content-Type: application/pdf; name="plan.pdf"\r\n'
    b'Content-Disposition: attachment; filename="plan.pdf"\r\n'
    b"Content-Transfer-Encoding: base64\r\n"
    b"\r\n"
    b"JVBERi0xLjQK\r\n"
    b"--b1--\r\n"
)


@pytest.fixture(scope="module")
def people() -> dict[str, core.OwnKey]:
    out = {}
    for name in ("ann", "bo"):
        tsk = core.generate(name.title(), f"{name}@example.{'com' if name == 'ann' else 'org'}")
        info = core.key_info(core.public_part(tsk))
        out[name] = core.OwnKey(tsk, None, info.emails, info.fingerprint)
    return out


def _ring(own: core.OwnKey | None, *others: core.OwnKey) -> core.Keyring:
    ring = core.Keyring()
    if own:
        ring.own.append(own)
        ring.add_cert(core.public_part(own.tsk))
    for o in others:
        ring.add_cert(core.public_part(o.tsk))
    return ring


def test_key_info(people: dict[str, core.OwnKey]) -> None:
    info = core.key_info(core.public_part(people["ann"].tsk))
    assert info.emails == ["ann@example.com"] and info.user_ids == ["Ann <ann@example.com>"]
    assert info.can_encrypt and not info.revoked and info.expires_at is not None
    assert len(info.subkeys) >= 2 and info.subkeys[0] == info.fingerprint
    armored = core.armor_public(core.public_part(people["ann"].tsk))
    assert "PRIVATE" not in armored
    # A secret key pasted as someone else's key is kept public only.
    (only_public,) = core.read_public(core.armor_secret(people["ann"].tsk).encode())
    assert "PRIVATE" not in core.armor_public(only_public)
    with pytest.raises(core.PgpError):
        core.read_public(b"not a key")


def test_signed_message(people: dict[str, core.OwnKey]) -> None:
    ann, bo = people["ann"], people["bo"]
    signed = core.protect(RAW, ann, [])
    assert b"multipart/signed" in signed and b"Subject: Hello" in signed
    assert b"From: Ann <ann@example.com>" in signed
    result = core.unwrap(signed, _ring(bo, ann))
    assert result is not None and not result.encrypted
    assert result.signature is not None and result.signature.status == "verified"
    assert result.signature.fingerprint == ann.fingerprint
    assert result.signature.emails == ["ann@example.com"]
    # Without Ann's key: unknown. Changed in transit: bad.
    unknown = core.unwrap(signed, _ring(bo))
    assert unknown is not None and unknown.signature and unknown.signature.status == "unknown"
    tampered = signed.replace(b"Hi Bo", b"Hi Bob")
    bad = core.unwrap(tampered, _ring(bo, ann))
    assert bad is not None and bad.signature and bad.signature.status == "bad"
    # LF line endings (as some stores keep them) still verify.
    lf = core.unwrap(signed.replace(b"\r\n", b"\n"), _ring(bo, ann))
    assert lf is not None and lf.signature and lf.signature.status == "verified"


def test_encrypted_message(people: dict[str, core.OwnKey]) -> None:
    ann, bo = people["ann"], people["bo"]
    bo_pub, ann_pub = core.public_part(bo.tsk), core.public_part(ann.tsk)
    sealed = core.protect(RAW, ann, [bo_pub, ann_pub])
    assert b"multipart/encrypted" in sealed and b"Hi Bo" not in sealed
    result = core.unwrap(sealed, _ring(bo, ann))
    assert result is not None and result.encrypted and result.entity is not None
    assert result.signature is not None and result.signature.status == "verified"
    rendered = core.render_entity(result.entity)
    assert rendered.html is not None and "Hi Bo ✓" in rendered.html
    assert [(p.name, p.type, p.cid, p.inline) for p in rendered.parts] == [
        ("image", "image/png", "pic1", True),
        ("plan.pdf", "application/pdf", None, False),
    ]
    data, ctype, name = core.entity_part(result.entity, rendered.parts[1].index)
    assert (data, ctype, name) == (b"%PDF-1.4\n", "application/pdf", "plan.pdf")
    # The sender can read their own copy; a stranger can't; unknown signer still decrypts.
    assert core.unwrap(sealed, _ring(ann)).entity is not None  # type: ignore[union-attr]
    stranger = core.OwnKey(core.generate("Eve", "eve@example.net"), None, [], "")
    denied = core.unwrap(sealed, _ring(stranger))
    assert denied is not None and denied.error and denied.entity is None
    no_signer_key = core.unwrap(sealed, _ring(bo))
    assert no_signer_key is not None and no_signer_key.entity is not None
    assert no_signer_key.signature and no_signer_key.signature.status == "unknown"
    plain = core.unwrap(core.protect(RAW, None, [bo_pub]), _ring(bo))
    assert plain is not None and plain.entity is not None and plain.signature is None


def test_inline_pgp(people: dict[str, core.OwnKey]) -> None:
    import pysequoia as sq

    ann, bo = people["ann"], people["bo"]
    block = sq.encrypt(
        "Meet at 6 ✓".encode(),
        recipients=[core.public_part(bo.tsk)],
        signer=ann.tsk.signer(),
        armor=True,
    )
    raw = (
        b"From: ann@example.com\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Hello\r\n\r\n" + bytes(block)
    )
    result = core.unwrap(raw, _ring(bo, ann))
    assert result is not None and result.encrypted and result.text == "Meet at 6 ✓"
    assert result.signature and result.signature.status == "verified"
    clear = sq.sign(ann.tsk.signer(), b"Signed note\r\n", mode=sq.SignatureMode.CLEAR)
    raw = b"From: ann@example.com\r\nContent-Type: text/plain\r\n\r\n" + bytes(clear)
    result = core.unwrap(raw, _ring(bo, ann))
    assert result is not None and not result.encrypted and "Signed note" in (result.text or "")
    assert result.signature and result.signature.status == "verified"
    assert core.unwrap(b"Content-Type: text/plain\r\n\r\nNothing here\r\n", _ring(bo)) is None


def test_autocrypt(people: dict[str, core.OwnKey]) -> None:
    cert = core.public_part(people["ann"].tsk)
    value = core.autocrypt_header("ann@example.com", cert, prefer_encrypt=True)
    assert all(len(line) < 78 for line in value.split("\r\n"))
    found = core.parse_autocrypt(value.replace("\r\n", ""))
    assert found is not None and found.address == "ann@example.com" and found.prefer_encrypt
    assert core.key_info(found.cert).fingerprint == people["ann"].fingerprint
    keydata = base64.b64encode(bytes(cert)).decode()
    assert core.parse_autocrypt(f"addr=a@example.com; foo=1; keydata={keydata}") is None
    assert core.parse_autocrypt(f"addr=a@example.com; _foo=1; keydata={keydata}") is not None
    assert core.parse_autocrypt("addr=a@example.com; keydata=!!!") is None


def test_reads_gnupg_mail() -> None:
    """GnuPG signs, compresses and encrypts by default. pysequoia 0.1.36 can't check a
    signature under compression inside encryption, so it's decrypted and marked
    unchecked; once that's fixed upstream it verifies."""
    from tests import pgp_gnupg_vector as v

    reader = core.read_secret(v.READER_SECRET.encode(), None)
    info = core.key_info(core.public_part(reader))
    ring = core.Keyring(own=[core.OwnKey(reader, None, info.emails, info.fingerprint)])
    (writer,) = core.read_public(v.WRITER_PUBLIC.encode())
    ring.add_cert(writer)
    plain, signature = core.decrypt(v.SIGNED_AND_ENCRYPTED.encode(), ring)
    assert b"Hello from GnuPG, invented." in plain
    assert signature is not None and signature.status in ("verified", "unchecked")
    assert signature.fingerprint == core.key_info(writer).fingerprint
    assert signature.emails == ["writer@example.org"]

    # GnuPG's OCB format (to a GnuPG-made key) can't be read; the reason is explained.
    ocb = core.read_secret(v.OCB_READER_SECRET.encode(), None)
    ocb_info = core.key_info(core.public_part(ocb))
    ocb_ring = core.Keyring(own=[core.OwnKey(ocb, None, ocb_info.emails, ocb_info.fingerprint)])
    with pytest.raises(core.PgpError, match="OCB"):
        core.decrypt(v.OCB_MESSAGE.encode(), ocb_ring)


def test_wkd_urls() -> None:
    from ailabox.mail.proxy import wkd_urls

    # The example from draft-koch-openpgp-webkey-service.
    advanced, direct = wkd_urls("Joe.Doe@Example.ORG")
    assert advanced == (
        "https://openpgpkey.example.org/.well-known/openpgpkey/example.org/hu/"
        "iy9q119eutrkn8s1mk4r39qejnbu3n5q?l=Joe.Doe"
    )
    assert (
        direct
        == "https://example.org/.well-known/openpgpkey/hu/iy9q119eutrkn8s1mk4r39qejnbu3n5q?l=Joe.Doe"
    )
