# Today and scam checks

**Today**, at the top of the sidebar, is a briefing on the day's mail. It doesn't replace
your inbox: nothing is moved or hidden from your mail by it, and everything it mentions
links to the message itself.

> Ailabox takes common-sense steps to filter out spam and scams, but no check is
> completely accurate. Being in this summary doesn't mean a message is legitimate. If in
> doubt, check the original message.

That note is always at the top of Today, and it means it.

## What Today shows

- **A written summary** of the day's mail: a paragraph or two, grouped by topic and
  person, most important first. The small numbers after each sentence open the messages
  it's about.
- **Needs you**: mail the language model tagged as needing a reply or an action (a bill
  due, an appointment to confirm, a form to sign), and starred mail, while it's still in
  the inbox and unanswered. Items stay for up to **14 days** until you deal with them;
  **Done** takes one off (it clears the tag and the star). Older open items are counted,
  with a link to them. The summary ends with a "Still waiting on you" paragraph about
  open items from earlier days.
- **Everything else today**: the rest of the day's mail from people and services.
- **Subscriptions**: the day's newsletters, mailing lists and marketing, by sender, with
  **Unsubscribe**, **Low priority** and **Spam** (the same decisions as in
  [Senders](senders.md), which also apply to future mail).
- **Junk** and **likely scams**: counted, not shown. **View** opens a search for them.
- Unread mail from **earlier days**: counted, with a link. A briefing covers today only
  (your local calendar day); it never summarises a backlog, which would bury today in it.

A dot marks mail that arrived since you last opened Today.

## How the summary is written

The summary needs a language model that's allowed to read your mail (**Administration → AI**,
"Let the language model read my mail"). As each new message arrives, the model writes a
one- or two-line note about it, crediting claims to the sender ("Acme says the invoice
is overdue"). The summary is written from those notes, never from the mail itself:

- every sentence must point at the messages it's about; sentences that don't are
  dropped, and the links are made by Ailabox, not taken from the model;
- links and phone numbers are removed from notes and summaries, so a message can't use
  the summary to hand you a link in Ailabox's voice;
- mail that scores as a likely scam never gets a note, so its text never reaches the
  summary at all.

The summary is rewritten in the background when new notes come in (at most every ten
minutes). If the model is unavailable, Today still shows everything else and says the
summary is waiting.

Turn the summary off, or choose to show likely scams in Today instead of leaving them
out, under **Administration → AI**.

## Scam checks

Every message, including mail you imported, is checked when it arrives. Most checks are
plain code, which a message can't talk its way past:

- **Links**: link text that names one site but goes to another (`paypal.com` leading to
  `paypal-verify.top`), addresses that imitate a site you know or a well-known brand
  (`paypa1.com`, letters from other alphabets that look Latin), a brand's name worn as a
  subdomain (`paypal.com.account-check.top`), bare IP addresses and link shorteners.
  Click-tracking services that legitimate newsletters use are allowed for.
- **Authentication**: whether the sender's domain says the message really came from it
  (DMARC, SPF and DKIM), as recorded by this server or by the provider your mail was
  imported from. Only the topmost result counts, so a sender can't forge a passing one.
  Mail claiming to be from your own domain that your domain's DMARC disowns is a likely
  scam ("your mailbox is full", "messages failed to deliver").
- **The sender**: a display name that names a brand or a domain the mail isn't from, and
  replies that would go somewhere else.
- **The shape of the message**: sent openly to a crowd of addresses at unrelated domains;
  titled "Re:" without replying to anything; almost no text, only a picture or PDF
  (especially one called "invoice" or "receipt"); talk of orders, invoices or payments
  from a free mail address.
- **Fake invoices with a number to call**: a brand's invoice or receipt ("PayPal: you paid
  $499, call us if this wasn't you") with a phone number, from somewhere that isn't the
  brand. From a free mail address, that's a likely scam.
- **Your own history**: the first message from an address, and a name that has always
  written from one domain suddenly writing from another ("Chase" has written 214 times
  from chase.com; this is the first from somewhere else).
- **Attachments**: programs, disk images, web pages and macro documents, and files
  pretending to be documents (`invoice.pdf.exe`).
- **Phone numbers** a message asks you to call that aren't real numbers, or are premium
  rate.
- **Text in pictures**: when recent mail has almost no text but has pictures attached,
  Ailabox reads the text in them (with Tesseract, on your server) and checks it like the
  message's own text. The language model is shown it too. The Docker image reads
  English; see `risk.ocr_languages` and `risk.ocr_days` in the
  [configuration](configuration.md), and [Install](install.md#without-docker) when
  running without Docker.

For new mail, the language model's view is added too: it's shown what the checks found
and asked how likely a scam this is. Its opinion can make a message look **more**
suspicious, never less, and on its own it can't mark anything as a scam: that takes
hard evidence from the checks.

Each message ends up **ok**, **suspicious** (shown, with a warning) or a **likely scam**
(left out of Today, and shown with a warning when you open it). The warning lists what
was found. Search with `risk:scam`, `risk:suspicious` or `risk:any`.

### Telling Ailabox it's wrong (or right)

The warning has two buttons: **It's a scam** and **It's not a scam**. Mail with no
warning has a **Report scam** link beside Reply and Forward. What you say decides
the message's warning from then on, in Today, Days and `risk:` searches, even when the
checks look at it again. A scam also goes to Junk. **Undo** takes your answer back.

Your answers are kept beside what the checks found, so `ailabox risk-report` (below)
shows where you and the checks disagree: the examples the checks are tuned against.

### A junk detector that learns from you

Ailabox also learns what junk looks like in your mailbox: mail in your spam folder
(including what your old provider put there) and senders you called spam, against mail
you kept. It's a small model over the embeddings search already uses, retrained daily;
it runs in milliseconds and nothing leaves your server. Today counts mail it's very sure
about as junk. It needs a few hundred messages of each kind before it starts.

### How well does it work on my mail?

Administrators can run, read-only:

```sh
docker compose exec api ailabox risk-report
```

It compares the checks with what your mailbox already says: how often mail you kept is
flagged (false alarms, which matter most), how much of your junk is caught, which checks
fire how often, and a few kept messages called scams, with the reasons, so you can see
what's going wrong. It also counts your own answers (It's a scam, It's not a scam)
against what the checks said, and lists the latest ones where you disagree.
