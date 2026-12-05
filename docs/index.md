# Ailabox

Ailabox is self-hosted mail that helps you deal with your mail, not just store it. It
runs your own mail server and adds a fast, keyboard-first web app on top of it:

- **Today.** A short written summary of the day's mail, what needs a reply or an action,
  and the day's subscriptions, with every sentence linking to its messages.
- **Search that understands you.** Field filters (`from:`, `has:attachment`,
  `before:`), full-text and semantic search together, plain-language questions
  ("invoices from the plumber last spring"), and **Ask**, which answers from your mail.
- **Scam checks** on every message, with a warning that says what was found.
- **Cleaning up a big mailbox.** **Senders** deals with each sender once, for thousands
  of messages at a time; **Sort** suggests labels for mail you already have.
- **Views, rules and labels.** Saved searches in a sidebar, labels instead of a folder
  tree, rules, and label suggestions that learn from how you file mail.
- **Translation** of mail in languages you don't read, on your own server.
- **Unlimited domains and aliases**, catch-alls, and an outgoing relay for servers at
  home.
- **Standard protocols.** IMAP, SMTP and JMAP for any other mail app, with DKIM, SPF and
  DMARC handled by the bundled [Stalwart](https://stalw.art) mail server.
- **A real API.** The web app uses the same documented REST API you can script
  against.

AI is optional throughout, and can run entirely on your own hardware
([AI providers](ai.md)).

!!! warning "Alpha"
    Ailabox works, but it's new: expect bugs and rough edges, and don't rely on it for
    important mail yet. Keep your current provider running while you try it, and keep
    backups. Please report problems on
    [GitHub](https://github.com/duskglow/ailabox/issues).

## How it fits together

Stalwart stores and delivers the mail. Ailabox keeps an index of it in PostgreSQL
for search, views, rules and AI features, and makes every change back through JMAP, so
phone and desktop mail apps see the same labels and flags.

Start with [Requirements](requirements.md), then [Install](install.md).

## Finding your way around

The bar across the top has three menus on the right:

- **Help** (?): this documentation, keyboard shortcuts (or press <kbd>?</kbd>), a place
  to report problems, and the version you're running.
- **Administration** (the gear, administrators only): settings for the whole server:
  **Domains**, **Mail server**, **AI**, **Translation** and **Policies** (what people may
  change; see [Administration](administration.md)). A red dot on it means the mail
  server has a problem.
- **Your account** (your initial): **Settings** for your own mail: **Mail**,
  **Addresses**, **Encryption**, **AI and translation**, **Import** and **Sign-in and
  security**, and signing out.

Everything in them can also be found by name with <kbd>Ctrl</kbd> <kbd>K</kbd>.

## Conversations

The mail list groups a message and its replies, yours included, into one conversation.
It's listed once, where its latest message is, with how many messages it has, and the
latest message gives the preview. Opening it shows every message in it, wherever each
is filed (your replies in Sent too; Trash and Spam only when you're looking there).

To see each message as its own row instead, turn off **Group messages into
conversations** in **Settings → Mail**. A message opened that way offers **Show the
whole conversation**.
