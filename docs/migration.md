# Migrate from Proton or another IMAP provider

!!! note "Planned"
    The built-in importer is on the roadmap. This page describes how it will work.

Neutron imports from any IMAP server, and from mbox or Maildir files.

## Proton Mail

Proton doesn't offer IMAP directly. Run [Proton Mail Bridge](https://proton.me/mail/bridge)
on a machine Neutron can reach and let it finish its first sync. Bridge then serves
IMAP on `127.0.0.1:1143`, with a Bridge-specific password.

Proton labels appear in IMAP as folders under `Labels/`, and a message with several
labels appears in several folders. The Proton preset turns those folders into
Neutron labels and keeps one copy of each message, matched by `Message-ID`.

## Cutover checklist

1. Import a copy and compare message counts per folder and label.
2. Lower the TTL on your MX records to 300 seconds a day ahead.
3. Point MX at Neutron's mail server.
4. Keep the old provider running for a week, and import again to pick up anything
   that arrived there during the switch.
