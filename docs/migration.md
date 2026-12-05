# Migrate from Proton or another provider

Ailabox copies your mail from any IMAP server, Proton Mail Bridge included, and from
mbox or Maildir files. It keeps folders, labels, read and starred state, and the
original dates. The other provider is only read, never changed.

Open **Import mail** in your account menu (your initial, top right), or **Settings →
Import**. Anyone can import their own mail unless an administrator turned it off (see
[Administration](administration.md)). Importing from an address on the server's own
network, such as Proton Mail Bridge on another computer, needs an administrator, or their
permission. Administrators can also import into someone else's mailbox from
**Administration → People**. Mail is imported into your
Ailabox mailbox, so [create it](install.md#5-create-your-mailbox) first.

## Proton Mail

Proton doesn't offer IMAP directly. Run [Proton Mail Bridge](https://proton.me/mail/bridge)
and let it finish its first sync, which can take hours for a large mailbox. Bridge then
serves IMAP, by default on port 1143 with STARTTLS, using a password of its own: copy it
from Bridge's account settings. It's not your Proton password.

### Letting Ailabox reach Bridge

Bridge only listens on its own computer's loopback address, `127.0.0.1`. Ailabox can't
use that address, even when Bridge runs on the same server: the import runs inside
Ailabox's worker container, and there `127.0.0.1` means the container itself. Run a
small forwarder on the computer running Bridge, listening on an address Ailabox can
reach, and give Ailabox that address and port.

**Bridge on another computer**, such as a desktop or a virtual machine on your network:

```bash
socat TCP-LISTEN:1144,bind=192.0.2.10,fork,reuseaddr TCP:127.0.0.1:1143
```

Replace `192.0.2.10` with that computer's address on your network. In Ailabox, enter the
same address as the server and `1144` as the port. To check that the Ailabox server can
reach it, run `nc -vz 192.0.2.10 1144` there.

**Bridge on the Ailabox server itself:** listen on the gateway address of Ailabox's
Docker network, which the containers can reach and the rest of your network can't.
Find it with:

```bash
docker network inspect ailabox_internal --format '{{(index .IPAM.Config 0).Gateway}}'
```

The network is named after the Compose project (`ailabox_internal` for a standard
install; `docker network ls` lists them). Use the gateway, usually ending in `.1`, not
one of the container addresses a plain `docker network inspect` also lists: those
belong to the containers, and the server can't listen on them. Then forward from the
gateway address:

```bash
socat TCP-LISTEN:1144,bind=172.18.0.1,fork,reuseaddr TCP:127.0.0.1:1143
```

and enter the gateway address and port `1144` in Ailabox. A firewall on the server may
need to allow the containers to connect to that port.

Anyone who can reach the forwarder can try Bridge's password, so bind it to the
narrowest address that works rather than `0.0.0.0`, and stop it when the migration is
done. An SSH tunnel from the Ailabox server to the Bridge computer works too.

Then in **Settings → Import**:

1. Choose **Proton Mail Bridge**. Port 1143, STARTTLS and "don't check the certificate"
   are filled in, because Bridge uses a certificate of its own.
2. Enter the server (the machine running Bridge, or your tunnel), and the user name
   and password Bridge shows.
3. Choose **Check**. Ailabox signs in and lists each folder, its message count, and
   where its mail will go. Nothing is copied yet. It then measures how much space the
   mail will need, from the sizes the source reports, without downloading anything: the
   mail itself, stored by the mail server, and a rough size for Ailabox's search index
   (about 10 to 20 KB a message with embeddings). With an All Mail folder, as Proton and
   Gmail have, each message is counted once; otherwise mail in several folders is
   counted once per folder, and the figure is an upper bound. A large mailbox takes a
   minute or two to measure, and you can start the import meanwhile.
4. Choose **Start import**.

Proton shows your folders under `Folders/` and your labels under `Labels/`. Both become
Ailabox labels without the prefix, and nested ones stay nested (`Folders/Work/Projects`
becomes **Work/Projects**). A message with several labels appears in several folders
over IMAP; Ailabox stores it once and gives it all its labels, matching copies by
`Message-ID`. **All Mail** and **Starred** aren't imported separately: stars come from
each message's flags.

## Other providers

Choose **Another IMAP server** and enter the server, port (usually 993 with TLS) and
your sign-in. Many providers (Gmail, Fastmail, iCloud, Outlook.com) need an app password
instead of your normal one.

- Sent, Drafts, Spam/Junk, Trash and Archive go to Ailabox's folders of the same kind,
  whether the server marks them or they're named that way (English names, plus any the
  server marks).
- Every other folder becomes a label.
- **All Mail** is read last, and only mail not found in another folder is stored, in
  Archive. That's where Gmail keeps archived mail.

## Following an import

The import runs in the background, so you can keep using Ailabox or close the browser.
**Settings → Import** shows each import's progress. **Details** lists every folder with
its count at the source, how many messages were read, stored, labelled (already
there, so only the label was added) and failed. Compare the "There" and "Read" columns
to check nothing was missed. Problems with individual messages are listed underneath.
The import skips those messages and carries on.

- **Cancel** stops after the current batch. Mail imported so far stays.
- **Run again** continues an import that was stopped or failed, and later picks up mail
  that arrived at the source since. Nothing is stored twice.
- **Forget** deletes the import's record and its stored password. Imported mail stays.

The source password is stored encrypted with the instance's secret key, so an import
can be run again without asking. If the secret key changes, enter the password again.

Mail more than a day old doesn't run through your rules or AI suggestions as it
arrives. To sort imported mail, use [Sort](routing.md#sorting-the-mail-you-already-have)
once the import is done; rules can be applied to existing mail with **Apply now**.

## mbox and Maildir files

Exports from Thunderbird, Apple Mail, Google Takeout and many other tools are mbox
files. Copy the file where Ailabox's api container can read it (for Docker Compose,
mount a directory into the `api` service), then run:

```sh
docker compose exec api ailabox import-file /import/Takeout.mbox --into "Old Gmail"
```

- An mbox goes into one folder or label: `--into`, or the file's name (`Sent.mbox` goes
  to Sent).
- A Maildir directory keeps its subfolders as labels, and its top level goes to the
  inbox.
- Running it again only adds what's new. If more than one mailbox is linked, choose one
  with `--address`.

The import also appears in **Settings → Import**.

## Cutover checklist

1. Import everything, and compare the per-folder counts.
2. Lower the TTL on your MX records to 300 seconds a day ahead.
3. Point MX at Ailabox's mail server (see [DNS and deliverability](dns.md)).
4. Keep the old provider and Bridge running for a week. Use **Run again** to pick up
   anything that still arrives there, then **Forget** the import.
