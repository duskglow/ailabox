# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed
- Administration → Mail server lists your own systems: networks whose mail is trusted
  whatever it says it's from, and domains you run. Alerts from your own servers (RAID,
  backups) that can't pass DMARC are then treated as real alerts, not unknown senders.
  Mail from those networks is moved out of Junk and never counted as junk unless you
  put it there yourself.
- Administration → AI has a Test button for each model, to see that it's reachable
  and answering (for example after restarting the machine it runs on). The language
  model test shows a one-sentence saying from the model; `ailabox ai-check` shows it too.
- Today asks less of you: updated terms, renewals and payments that go ahead by
  themselves, statements and "this happened" notices no longer count as needing action.
- Conversations in the mail list include your replies and messages filed elsewhere:
  the count, the senders ("me" for you) and the preview cover the whole conversation,
  as when it's opened. The list is also much faster on big mailboxes. Settings → Mail can
  turn conversations off, for one row per message.
- A bar across the top holds Help, Administration and your account. Settings for your
  own mail (Mail, Addresses, Encryption, Sign-in and security) and settings for the
  whole server (Domains, Mail server, AI, Translation, Import) are now separate dialogs.
  Help has the documentation, keyboard shortcuts (also <kbd>?</kbd>), a link to report
  problems and the version. On phones, the bar has a search button too.
- What AI may do with mail (the language model reading it, label suggestions, the Today
  summary, hiding likely scams) and the languages you read are each person's own choice
  now, in Settings → AI and translation. Values saved before become everyone's default.
- Anyone can import their own mail and create their own addresses, unless an
  administrator turns that off. Importing from addresses on the server's own network
  needs an administrator or their permission, and role addresses such as `postmaster@`
  are kept for administrators.

### Added
- **Mail flow** in Administration → Mail server: when each mailbox last got mail
  (asked of Stalwart), whether Ailabox has synced it, whether the AI models answer, and
  how much work waits for each background step. Administrators get a banner when no
  mail has arrived for a while (set on the same page; 12 hours until then, from
  `stalwart.quiet_hours`), when sync falls behind, or when an AI model can't be reached.
- **It's a scam / It's not a scam** on a message's scam warning, and **Report scam** on
  mail without one. Your answer decides the warning from then on (a scam also goes to
  Junk), and `ailabox risk-report` sets your answers beside what the checks said.
- **Days**, in the sidebar: a card for each day's mail, newest first, for the last 30
  days. Each card has what needs you first, then alerts (one line per thing watched,
  with its latest reading), accounts, conversations, a one-line ticker for marketing and
  notes to yourself, and a footer that counts every message, spam and likely scams
  included. Every line opens its messages. Settings → Mail → Open on chooses whether the
  app starts on the mail list, Today or Days.
- The groundwork for Day View (design/day-view.md): the classifier now also records,
  for every received message, why it came (conversation, monitor, account,
  promotional), whether it needs you, how urgent it is, any deadline, the thing it's
  about and its one-line payload; spam, likely scams, mail from yourself and mail no
  model read are recorded as such. The last 30 days are filled in after upgrading.
  `ailabox day-report` prints a day from these records, and `ailabox day-backfill` has
  them made again (after the questions change, or with another model; each record
  notes the model that made it). Nothing in the app shows them
  yet. Scam checks now keep whether the sender's domain passed DMARC.
- Administration → People: add people with a new or existing mailbox and a temporary
  password (they choose their own at their first sign-in), make or remove
  administrators, reset passwords, two-step sign-in and mail-app passwords, disable and
  enable people, make exceptions to policies for one person, import mail into someone's
  mailbox, and remove people, keeping their mailbox or deleting it.
- Administration → Policies: for each personal choice, leave it to each person (with a
  default) or set it for everyone; and turn importing, creating addresses (per domain)
  and API tokens on or off. Two-step sign-in can be required for everyone: people
  without it see a setup screen and can do nothing else until it's set up. See
  [Administration](docs/administration.md).
- Administration → Mail server: problems with the mail server and their
  fixes, a test of every mail port (straight to the mail server and through its public
  name, showing the address the mail server saw), relay trust (PROXY protocol) for each
  port, adding port 587, blocked and never-banned addresses, when to ban and for how
  long, and the mail server's log. A banner warns administrators when the mail server
  blocks an internal address or mail arrives without the senders' addresses.
- Stalwart writes its log to a volume shared with Ailabox, which keeps 14 days of it
  (`stalwart.log_dir`, `stalwart.log_days`).
- Scam checks read the text in pictures attached to recent mail that has almost no text
  of its own (Tesseract, now in the API image; `risk.ocr_languages`, `risk.ocr_days`),
  and show it to the language model.
- New scam checks: mail sent openly to a crowd of unrelated addresses, "Re:" that replies
  to nothing, almost no text besides a picture or PDF, order and payment talk from free
  mail, and a brand's invoice with a number to call from somewhere that isn't the brand.
  Mail claiming to be from your own domain that fails its DMARC check is a likely scam.

### Fixed
- The Copy links in Administration → Domains and Addresses did nothing when Ailabox
  was opened over plain HTTP. They're now copy icon buttons that work over HTTP and
  HTTPS and say "Copied". Each DNS record's name has one too, and Check DNS gives a
  short hint per record: what to change, more than one SPF record, extra MX hosts, or
  a name published with the domain added twice.
- Scam checks misread DMARC results whenever the sender's domain publishes a DMARC
  policy, so forged mail wasn't caught and genuine mail wasn't recognised as authentic.
  Mail claiming to be from your own address wasn't checked at all. All mail is scored
  again, and mail from the last three days goes back to the language model once.
- Today's summary leaves out promotions, newsletters and surveys that have no List-Id
  header. The language model's view of what kind of mail each message is is now kept,
  and that mail is listed under Subscriptions instead, unless you keep its sender.
  Mail from the last three days is classified again once, to get its kind.
- Today's summary no longer names message numbers in its text ("in message 23").
- Classifying mail again never re-applies a label suggestion made before.

## [0.1.0-alpha.3] - 2026-11-30

The same code as 0.1.0-alpha.2, whose release didn't finish: its arm64 web image never
built, so no GitHub release was made for it.

### Fixed
- The web image builds its static files on the build machine's own platform instead of
  under emulation, which crashed for arm64. Image builds now time out after an hour.

## [0.1.0-alpha.2] - 2026-11-30

### Fixed
- Scam checks treat your own domains (your address, and the ones you send from) as
  domains you know, so a link that names your domain but goes somewhere else counts
  against a message, as it already did for your regular senders and big brands.
- Mail the scam checks find suspicious is no longer tagged as needing a reply or an
  action, and doesn't appear under Needs you in Today, even if it was tagged earlier.
- Today's summary no longer shows the model's note numbers ("(ref 3)") in its text, no
  longer repeats today's mail in a "Still waiting on you" paragraph when nothing is
  carried over from earlier days, and an empty first summary no longer holds back the
  first real one for ten minutes.

## [0.1.0-alpha.1] - 2026-11-30

The first public release: an alpha. Ailabox works end to end, but expect bugs, and
don't rely on it for important mail yet.

The project was developed as "Neutron" and renamed **Ailabox** before its first release.
Commands, settings (`AILABOX_*`), the config file (`ailabox.toml`), images and cookies
use the new name.

### Security
- Hardened the handling of untrusted mail throughout: values are cleaned and size-limited
  before they're stored, every stage that processes mail (sync, indexing, rules, contacts,
  imports, AI) isolates failures per message so one message can't stop the rest, CPU-heavy
  parsing runs in linear time or off the main event loop, decryption runs in a separate
  process with a memory limit, and keys and certificates learned from mail are trusted
  only for the address they came from. Migration 0014 removes previously learned keys
  bound more widely; they're learned again from mail.

### Changed
- When the AI models are unreachable (down, restarting, overloaded), new mail waits for
  them instead of going without label suggestions and needs-reply tags; sorting passes
  and sender categories pause too. A request a model rejects is still skipped.
- Indexing runs text and AI work side by side, so the full-text index keeps up with a
  large import while embeddings follow at the model's pace.

### Added
- **Certificates from Let's Encrypt** through Cloudflare DNS, set up in Settings → Domains
  → Advanced: paste a Cloudflare token and the domain gets a certificate for itself and
  every name under it, renewed automatically, with no open ports needed. Nothing else in
  the DNS zone is changed. New guide: running Ailabox at home, receiving mail through a
  VPS with the PROXY protocol.
- **Translation**: each message's language is detected (search with lang:). Mail in a
  language you don't read offers "Translate"; the original stays on screen until you
  ask. Translate built in (open Argos models on the server's CPU, language packs
  installed from Settings → Translation, nothing to install by hand), with the
  language model from Settings → AI, or with a LibreTranslate server such as its CUDA
  build on a GPU machine. Japanese, Korean and Chinese (adjustable) go to the
  language model, which handles them far better than small translation models.
  Translations are plain text and kept once made.
- **Today**: a briefing on the day's mail at the top of the sidebar: a short written
  summary whose every sentence links to its messages, what needs you (needs-reply, the
  new needs-action tag and starred mail, carried for up to 14 days), the day's
  subscriptions with unsubscribe and sender decisions, and junk and likely scams
  counted rather than shown. A disclaimer says plainly that no check is perfect. See
  docs/today.md.
- **Scam checks** on every message, including imported mail: deceptive and look-alike
  links, failed sender authentication (trusting only the topmost result), borrowed
  brand and display names, your own history with the sender, dangerous attachments and
  fake phone numbers. The language model's view can raise a score but never lower it.
  Flagged messages show a warning with the reasons; search with `risk:`.
  `ailabox risk-report` measures the checks against your own mailbox.
- A junk detector learned from your own spam and kept mail, over the existing
  embeddings.
- Settings → AI: choose the embedding model and the language model, check them, and
  decide what AI may do with your mail, all from the app. Saved settings are stored
  in the database (keys encrypted), take precedence over `ailabox.toml`, and apply
  within seconds without a restart.
- Project skeleton: FastAPI backend, React web app, Docker Compose deployment,
  documentation site and CI.
- Typed configuration from environment variables and `ailabox.toml`.
- First-run setup (setup token, admin account), password login, TOTP two-factor
  authentication, personal API tokens.
- `ailabox` command-line tool: `serve`, `migrate`, `setup`, `create-admin`,
  `setup-token`, `openapi`, `config-docs`.
- Dual licensing (AGPL-3.0-or-later or commercial), Contributor License Agreement and
  CLA bot, code of conduct, AI use policy.
- First run: after signing in, create your mailbox (and add its domain, with DKIM keys,
  if it's new) without touching the mail server's own admin, or use one that's already
  on the server. Next steps point to the DNS records and to importing mail.
- Mail reading: link an account to a Stalwart mailbox; a sync worker
  (`ailabox worker`) indexes mailboxes and message metadata over JMAP and keeps them
  current; conversation list, threads, and a reader that renders sanitised HTML in a
  sandboxed frame, with remote images blocked by default and loaded on request through
  a signed proxy that refuses internal addresses; inline images and attachments;
  archive, trash, spam, read and unread, star, labels, move; keyboard shortcuts; live
  updates over server-sent events; phone layout.
- Writing mail: a rich-text composer with address suggestions from your mail, Cc and
  Bcc, choosing which address to send from, attachments, pasted and dropped inline
  images, reply, reply all (from the address the message was sent to) and forward
  (with attachments), drafts that save automatically and reopen from Drafts, send
  with Ctrl+Enter, and a 10-second undo that holds the message on the server
  (Stalwart's FUTURERELEASE) so cancelling really stops it. Display name and
  signature for each sending address. Outgoing HTML is cleaned and gets a plain-text
  alternative; Bcc recipients are never exposed in headers.
- Search: a query language (from:, to:, subject:, label:, in:, is:, has:, filename:,
  dates, sizes, list:, phrases, OR, NOT, grouping) shown back as chips with warnings
  for parts it can't read; full-text search over subjects, people, attachment names
  and message text, ranked; optional search by meaning with an embedding model
  (pgvector, combined by reciprocal rank fusion); highlighted snippets; background
  indexing with progress; `ailabox reindex`.
- AI: pluggable providers (Ollama, OpenAI-compatible, Claude). With a language model,
  "Describe it" turns plain language into a search, and Ask answers questions from
  your mail with cited sources.
- Views and rules: saved searches in the sidebar with unread counts; selecting
  conversations (checkboxes, x, shift-click ranges, select all matching) with bulk
  archive, read, unread, star, label and trash, up to 10,000 messages per action;
  rules that act on newly arrived inbox mail matching a search (add label, mark read,
  star, skip the inbox, Spam or Trash; ordered, with stop), run once the text is
  indexed, never on older or imported mail, with apply-now, match counts and a
  per-message "filed by" note.
- AI routing: label suggestions for new inbox mail, learned from mail you've already
  labelled (an embedding model; nothing leaves the server) and optionally from the
  language model (`ai.llm_classification`); accept or dismiss in the reader, per-label
  suggestion switches and automatic labelling at a confidence you choose, with a track
  record; an offer to make a rule after repeated accepts from one sender domain; a
  `needs-reply` tag with a reason from the language model; first-time sender notes;
  one-click unsubscribe (RFC 8058) sent from the server with the proxy's address checks;
  `tag:`, `is:awaiting` and `has:suggestion` in search; suggested views.
- Sending through a relay: set up an authenticated SMTP relay (smarthost) in
  Settings → Domains, with Cloudflare Email Service, Amazon SES, SMTP2GO and Forward
  Email filled in; a check that signs in without sending; local mail stays local;
  the relay's SPF entry, if it has one, is added to each domain's SPF record. The password is kept by Stalwart. Relay and
  server-name changes reload Stalwart's settings, so they apply at once (before,
  a new server name only reached the DNS records after a restart).
- Import: each folder remembers the messages that failed, and running the import again
  retries them first; labelling a message the mail server has since given a new id (it
  does when it merges conversations) finds it again by its Message-ID; folders of any
  size can be read; errors say what went wrong.
- Import: the preview measures how much space the mail will need, from the sizes the
  source reports, and estimates Ailabox's index; a clearer error, form note and guide
  for reaching Proton Mail Bridge, which only listens on its own computer.
- Senders: everyone who sends you mail, grouped by domain (by address for shared
  providers) and biggest first, with counts, unread, whether you've written to them and
  whether it's list mail. Decide per sender: low priority (labelled, out of the inbox),
  spam or keep, for their existing mail (filed a thousand messages at a time, safe to
  repeat) and for new mail, just after rules; an address's decision overrides its
  domain's. Optional categories from the language model, one request per sender, from
  subject lines. One-click unsubscribe. Migration 0013 (sender columns on messages;
  rewrites the message table once).
- Import: Proton Mail Bridge's escaped slashes in label names ("Business\/Amazon")
  become nested labels instead of names ending in a backslash.
- Sorting the mail you already have: a background pass over existing mail (the inbox
  or everything without a label, as far back as you choose) that suggests labels,
  following the indexer and resuming after restarts; suggestions reviewed in groups
  of one label and one sender, labelled or dismissed a group at a time, with an offer
  to make a rule. The language model can be used too, for a slower, fuller pass.
- Snooze: hide conversations until a time (presets or your own), in a Snoozed folder
  that other mail apps see too; they return to the inbox unread, or sooner when someone
  replies; <kbd>b</kbd>, bulk snooze, unsnooze.
- Send later: schedule a message up to 30 days ahead, held by the mail server
  (FUTURERELEASE) in a Scheduled folder; cancel and edit, and deleting it cancels it;
  moved to Sent once sent. The undo-send window is now a setting (off to 30 seconds).
- Addresses: random or named aliases on any domain (also from the composer's From
  list), with notes and per-address mail counts; turn an address off so the server
  refuses mail to it, or remove it.
- Domains (administrators): add and remove domains, DNS records from Stalwart with a
  live check of what's published, catch-all, and the mail server's name.
- Settings are split into Mail, Addresses, Domains and Security tabs.
- Import: copy mail from any IMAP server, with a Proton Mail Bridge preset, keeping
  folders, labels, flags and dates. Proton's Folders/ and Labels/ become labels, and a
  message with several labels is stored once (matched by Message-ID, including mail
  already in the mailbox). A preview shows where each folder's mail goes; the worker
  runs the import in the background with per-folder counts to compare with the source,
  and it can be cancelled, resumed and run again for new mail. The source password is
  stored encrypted. `ailabox import-file` imports mbox files and Maildirs.
- Contacts: an address book kept on the mail server (JMAP for Contacts), with search,
  editing that keeps details added in other apps, vCard import and export, and "Add to
  contacts" from a message. Recipient suggestions put contacts first and match any part
  of a name or address. `ailabox enable-dav` lets phone and desktop apps sync contacts
  and calendars over CardDAV and CalDAV through the web proxy, with the client's real
  address passed to the mail server so its login throttling still applies.
- Calendar: week, month and agenda views of calendars kept on the mail server (JMAP for
  Calendars, CalDAV). Events with time zones, all-day events and repeats (expanded by
  Ailabox, following each event's own time zone), with changes to one occurrence or the
  whole series. Guests are invited by email and their answers show on the event.
  Invitations, replies and cancellations in mail show as cards with Yes, Maybe and No.
- OpenPGP: make or import your key (kept encrypted on the server), sign and encrypt
  outgoing mail as PGP/MIME, and read signed and encrypted mail (PGP/MIME and inline),
  with the result shown above each message. Other people's keys come from Autocrypt
  headers in their mail, their domain's Web Key Directory, or an import. Outgoing mail
  carries your public key in an Autocrypt header. The secret key can be exported after
  re-entering your password.
- S/MIME: import your certificate (.p12/.pfx, key kept encrypted on the server), sign and
  encrypt outgoing mail, and read S/MIME signed (detached or opaque) and encrypted mail.
  Signatures are checked against Mozilla's certificate authorities and the certificates
  you import; senders' certificates are kept from their signed mail. The composer
  chooses between OpenPGP and S/MIME when both are available.
- Installable app (PWA): a web app manifest, icons and a service worker that lets the
  app start offline (it caches only the app itself, never mail). Notifications for new
  inbox mail by Web Push, sent after rules have run, encrypted to each device and signed
  with the server's VAPID key; an option hides sender and subject. Tapping one opens the
  conversation. The app icon shows the unread count, an offline banner appears when the
  connection drops, and shortcuts open a new message or the calendar.
