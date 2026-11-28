# Encryption (OpenPGP and S/MIME)

Ailabox signs and encrypts mail with OpenPGP, the standard used by Proton, Thunderbird,
GnuPG, Mailvelope, FairEmail and many others, and with S/MIME, the one built into
Outlook, Apple Mail and many company mail systems. Mail you sign proves it came from you and
wasn't changed. Mail you encrypt can only be read by the people you sent it to, and by you.

Open **Settings → Encryption**.

## How Ailabox holds your key

Ailabox keeps your secret key on your server, encrypted with the instance's secret key
(as it does the passwords of imports). That's what lets it decrypt and sign for you on
every device, search your encrypted mail's metadata, and show it like any other mail.

It also means your server can read your encrypted mail, just as it can read the rest of
your mail. The protection is for mail *in transit* and in other people's mailboxes: the
servers your mail passes through, and the provider of the person you write to, can't
read it. If you need mail that even your own server can't read, keep a separate key in a
desktop app and use that instead.

Drafts aren't encrypted: a draft is saved as you write it, and only the sent message is
encrypted. Encrypted messages aren't included in full-text search.

## Your key

- **Make key** creates a key for one of your addresses (Ed25519 and X25519, valid for
  three years).
- **Import a key** takes a secret key you already use, as an armored `.asc` file, with its
  passphrase if it has one. Ailabox keeps the passphrase encrypted too.
- **Public key** downloads the part you give to others.
- **Export secret key…** downloads your secret key for another app, such as Thunderbird or
  your phone. It asks for your Ailabox password first.
- **Delete** removes the key. Mail encrypted to it can't be read here any more, unless you
  import the key again.

## Other people's keys

You need someone's public key to encrypt to them. Ailabox gets them three ways:

- **From their mail.** Many apps attach the sender's key to every message in an
  `Autocrypt` header. Ailabox collects those as mail arrives, keeping the newest key for
  each address.
- **From their domain.** **Find key** asks the person's domain for its Web Key Directory
  (WKD). Proton publishes keys this way, as do many companies and self-hosted servers.
  Only the person's own domain is asked.
- **By importing it**, pasted or as a file.

These keys are taken on trust. For something sensitive, check the fingerprint with its
owner by another channel.

## Writing

The composer shows **Encrypt** and **Sign** once you have a key for the address you're
sending from.

- **Encrypt** needs a key for every recipient, Cc and Bcc included. Ailabox names anyone
  missing, with a **find key** link. The message is also encrypted to your own key, so
  your Sent copy stays readable.
- **Sign** follows **Sign messages by default** until you switch it.
- A reply to an encrypted message starts with **Encrypt** on.

Messages go out as PGP/MIME (RFC 3156), so attachments and formatting are encrypted along
with the text. The subject line isn't encrypted.

**Attach my public key to outgoing mail** (on by default) adds an Autocrypt header to
everything you send, so people whose apps support it can write back encrypted.

## Reading

Signed and encrypted mail shows a line above the message:

- **🔒 Encrypted** — it was encrypted to you, and Ailabox decrypted it.
- **✓ Signed by …** — the signature checks out with a key you hold, and it's the
  sender's key.
- **? Signed with a key you don't have** — add the sender's key to check it.
- **⚠ The signature doesn't match** — the message changed after it was signed.

Inline PGP (an armored block in a plain-text message) is read too.

## Compatibility notes

- Ailabox makes version 4 keys, which every current OpenPGP app reads.
- Mail GnuPG signs *and* encrypts is compressed by default. Ailabox decrypts it but can't
  yet check the signature inside. It says **"Signed by …; Ailabox can't check this kind
  of signature yet"**. This is a limit of the OpenPGP library Ailabox uses
  (pysequoia 0.1.36). Signed-only mail from GnuPG checks fine.
- GnuPG 2.4 can encrypt in its own OCB format, but only to keys GnuPG 2.4 made itself. If
  you import such a key, mail encrypted to it in that format can't be read here, and
  Ailabox says so. Keys made in Ailabox don't have this problem.
- Messages Ailabox encrypts only to Ailabox-made keys (to yourself, or between Ailabox
  users) use the newer RFC 9580 format. Older apps such as GnuPG 2.4 can't open those.
  Anything sent to someone with an older key uses the classic format, which every app reads.

## S/MIME

S/MIME works like OpenPGP, but its keys are **certificates** issued by a certificate
authority (CA), which vouches that the address is yours. Ailabox doesn't issue them: get
one from a CA (some issue free personal certificates), then import it.

- **Your certificate:** in **Settings → Encryption → S/MIME certificates**, import the
  `.p12` or `.pfx` file the CA gave you, with its password. Ailabox keeps the private key
  encrypted on your server, as it does OpenPGP keys. The certificate must be for one of
  your addresses.
- **Other people's certificates** arrive with their signed mail: open a message someone
  signed, and Ailabox keeps their certificate so you can write back encrypted. You can
  also import a certificate file (`.pem`, `.cer`, `.crt`, `.p7b`).
- **Trust:** a signature is shown as checked when the signer's certificate leads to a
  certificate authority in Mozilla's trusted set, or to a certificate you imported
  yourself. To trust a company's own CA, import its certificate.

When you have both an OpenPGP key and an S/MIME certificate for an address, the composer
lets you choose between them. Otherwise it uses whichever you have. A reply to an
encrypted message uses the method it came with.

Messages go out as standard S/MIME: `multipart/signed` with a detached signature, and
`application/pkcs7-mime` for encryption (AES-256), signed inside when you sign too. They
were tested against OpenSSL in both directions. Ailabox encrypts only to RSA
certificates, which is what nearly all CAs issue.
