# Contacts

Ailabox keeps your address book on the mail server, so the contacts you see in Ailabox
are the same ones your phone and desktop apps sync over CardDAV.

Open **Contacts** at the bottom of the sidebar, or search for it in the command bar
(<kbd>Ctrl</kbd>+<kbd>K</kbd>).

## Adding and editing

- **New** adds a contact with a name, email addresses, phone numbers, organization,
  job title and notes. It needs at least a name, an email address or an organization.
- In a message, **Add to contacts** after the sender's address starts a new contact
  with their name and address filled in. It only shows for senders who aren't in your
  contacts yet.
- Choose an email address on a contact to write to it.

A card made in another app can hold more than Ailabox edits: postal addresses, dates,
photos and so on. Ailabox lists them under "Also on this card", and keeps them when you
save, because it only writes the fields you changed.

## Suggestions when writing

When you type in To, Cc or Bcc, Ailabox suggests your contacts first, marked
**Contact**, then people you've exchanged mail with, most frequent first. Any part of
a name or address matches.

## Import and export

- **Import vCard** adds the contacts in a `.vcf` file, the format most apps export:
  Google Contacts, Apple Contacts, Outlook, Thunderbird and Proton. Contacts with an
  email address you already have are skipped, so importing the same file twice is safe.
- **Export** downloads every contact as one `.vcf` file. It holds the fields Ailabox
  edits. For a complete copy, use a CardDAV app or a [backup](backup.md).

To move your contacts from Proton, export them from Proton's contacts as a vCard
file, then choose **Import vCard**.

## Phone and desktop apps (CardDAV)

Contacts sync to any CardDAV app: iOS and macOS Contacts, DAVx⁵ on Android,
Thunderbird, Evolution. The same setup also gives apps your calendars over CalDAV.

The administrator turns this on once:

```sh
docker compose exec api ailabox enable-dav
docker compose restart stalwart
```

That adds a Stalwart listener used only by the web proxy. It isn't published outside
Docker. The proxy passes on each app's real address, so the mail server's login
throttling and bans still work per device.

Then, in the app, add a CardDAV account:

- **Server:** your Ailabox address, for example `mail.example.com`. Apps that ask for a
  full URL can use `https://mail.example.com/dav/card/`.
- **User name and password:** your mailbox's sign-in, the same as for IMAP.

Most apps find the address book themselves from the server name.
