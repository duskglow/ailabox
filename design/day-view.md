# Design: Day View, a summary-first way to read mail

Status: proposal, for discussion. Nothing here is built yet. Decisions made so far, and
why, are in [DECISIONS.md](DECISIONS.md); where this document and the decisions disagree,
the decisions win.

Based on the "Day View" spec worked out in conversation (December 2026), mapped onto
what Ailabox already has. All examples are invented.

## 1. The idea

Most mail is a container for a small payload: a balance, a price, a match for a saved
search, a "your package shipped". Day View shows the payload and keeps the message as
the record behind it, one click away.

Principles:

1. **Show the payload; the message opens on demand.**
2. **Classify by why the message came** (who asked for it), not by sender or topic. One
   sender can send several kinds: a payment service sends both security alerts and
   payment records.
3. **"Needs you" cuts across every kind.** A monitor alert or an account notice can
   outrank a conversation.
4. **Days are history; open items are state.** Anything unresolved stays visible until
   it's resolved, not until its day scrolls away.
5. **Nothing disappears silently.** Every message is in a summary, or counted.
6. **A message earns conversation status from history**, not from what it claims.
7. **The mail list still exists**, one click away. Whether Day View or the list comes
   first is each person's setting.

Day View needs a language model that may read the person's mail (policy `ai.read_mail`).
Without one, Ailabox is a normal mail client: the list is the main view, and nothing is
lost.

## 2. What Ailabox already has

| Day View needs | Already there |
|---|---|
| A model reading each message | `ai/classify.py`: per message, a `kind`, needs-reply / needs-action tags, a one-line note (`ai_digest`), a scam likelihood |
| A day summary | Today (`brief.py`): needs you, mail, subscriptions, junk and scams counted, a written summary from the notes |
| Trust | The scam checks (`ailabox/risk`): ok / suspicious / likely scam, with hard evidence and history |
| Conversation history | Sent mail, `in_reply_to` / `references` / `message_id_header`, first-contact and borrowed-name checks (`risk/history.py`) |
| Waiting on them / your turn | `is:awaiting`, `tag:needs-reply` |
| Hybrid search | Full-text and semantic search merged, with field filters (`risk:`, `lang:`, `tag:`) |
| Safe reading | Sandboxed HTML, remote images blocked, link checks in the scam scorer |
| Corrections | Sender decisions (Senders), label feedback |
| Notifications, snooze | Web push; snooze until a time or a reply |
| Consent and control | Per-person AI settings under admin policies |

So Day View grows out of Today and the classifier; it doesn't replace them.

## 3. Classification

Each message gets one **kind**:

| kind | meaning | examples |
|---|---|---|
| `conversation` | a person wrote to you and an exchange is possible | a colleague, a friend, a reply thread |
| `monitor` | output of a watch or alert **you set up** | saved searches, price alerts, balance thresholds, server monitoring |
| `account` | an organization you have a relationship with, about that relationship | payments, security notices, expiring points, statements |
| `promotional` | marketing, sales, newsletters | store sales |
| `self` | from you to yourself | notes, tests |
| `unclassified` | the classifier isn't confident enough | anything |

Mail the junk detector or the scam checks reject (spam, likely scams) gets no kind and
no line anywhere: it's only **counted** (§6.2).

Cross-cutting fields: `needs_you` (bool), `urgency` (critical / high / normal / low), an
optional `deadline`, and `trust` (trusted / unknown / suspicious).

### 3.1 Rules

- **Lean towards `conversation`.** Filing a real conversation as promotional is much
  worse than the reverse.
- **Conversation status is earned.** `trusted` only if the message replies to something
  you sent, or you've written to the sender before. Otherwise `unknown`. Asking for
  money, gift cards, credentials or urgent action elsewhere makes it `suspicious`.
- **A monitor must be trustworthy, or it isn't one.** The sender's domain passes DMARC,
  and you've had mail from it before; anything else falls back to `account` or
  `unclassified`. A forged "balance alert" mustn't become an official-looking reading.
- **Headers are evidence, not verdicts** (List-Id, List-Unsubscribe, Precedence,
  Auto-Submitted, no-reply senders, signing domain different from From): they can be
  forged.
- **A deadline with a real consequence is never just ticker material** (a bill due, an
  account being deleted, points expiring). A sale ending Sunday is.
- **Suspicious messages never speak in Ailabox's voice.** They get a fixed line ("Looks
  like a scam pretending to be a payment service"), never a model-written payload.
  Likely scams get no line at all, only a count. This keeps today's rule: their text
  never reaches a summary.

### 3.2 Corrections

The message view has **Reclassify**. A correction applies to the message, the sender, or
the sender plus a pattern, and feeds later classifications: as examples for the
language model, and as training data for a judge that learns (§4.2).

## 4. Extraction

### 4.1 The record

Each message gets a structured record. Prose is rendered from these fields only.

```json
{
  "message_id": "…",
  "received_at": "2026-12-04T14:12:00-06:00",
  "kind": "monitor",
  "trust": "trusted",
  "needs_you": true,
  "urgency": "high",
  "deadline": null,
  "entity": {"type": "host-device", "key": "monitor.example:hal:/dev/sdq", "label": "hal /dev/sdq"},
  "payload": "SMART self-test log read failed",
  "event": {"kind": "alert", "state": "firing", "resolves": null},
  "conversation": null,
  "reading": null,
  "confidence": 0.93,
  "judge": "laya",
  "notes": "monitoring sender, Auto-Submitted, host hal"
}
```

- **payload**: one line, plain text, under about 120 characters, no links, no phone
  numbers (the existing `clean_digest` rules).
- **event** (monitors and security notices): `state` firing / resolved / info;
  `resolves` names an open item this one clears ("RAID rebuilt" clears "RAID degraded").
- **conversation**: thread, participants, whose turn (`you` / `them` / `unclear`), and
  the asks directed at you.
- **reading** (monitors): the value that is the payload (`{"value": 45025.91, "unit":
  "USD", "delta_pct": -8.25, "window": "4h"}`) or a list of matches. Not redacted: for
  a monitor, the number is the point.
- **confidence** below a threshold (0.6 to start, configurable) makes the kind
  `unclassified`.
- Records are small and kept for as long as the message is.

**Every message gets a record**, even one no model reads: no consent, the model down, a
likely scam never sent to it. Such a record says why (`unread_by_model`, `scam`, `spam`)
so it's counted, never missing.

### 4.2 Who answers what: the judge and the writer

Two different jobs:

- **The judge** answers typed questions with probabilities: which kind, needs you or
  not, how urgent, is this really a monitor, which known entity is this about.
- **The writer** (the language model) writes the payload line, pulls out the reading,
  deadline and asks, and lists entities it found.

The judge is an interface with interchangeable backends:

| Backend | Where | Notes |
|---|---|---|
| The language model | wherever Administration → AI points | the default; works today; its probabilities are its own estimate |
| [Laya](https://github.com/NandhaKishorM/laya) | a server you run (`laya-serve`) | about 400M parameters (ModernBERT); Apache-2.0; abstains when unsure; can learn from corrections; mail stays on your network |
| Jev (TypeSafe) | cloud | calibrated; cheap; mail leaves your server, so it sits behind the same admin and consent switches as Claude |

Laya's server speaks Jev's own protocol (`POST /v1/systemone`, typed `choice`, `score`
and `noul` questions), so one backend speaks to both, with a different address and key.

The judge's answers are folded into the one classifier pass that already runs per
message, so the language model isn't asked twice.

**The questions are prompts.** These judges are steered the way a language model is: each
question has plain-language `instructions`, and each label or score step a description
(`criteria`). The wording decides the answers as much as the model does (a first probe
with one-line descriptions gave the right kind with little confidence). So:

- the questions live in one place in the code (a question catalogue), versioned, and
  each record notes which version judged it;
- the same wording is used for every backend, so they can be compared fairly;
- wording is tuned against the fixture day and a sample of real mail, like any prompt,
  and changes are checked against the same set before they ship;
- the message given to the judge is built the same way as for the language model:
  headers that matter, the scam checks' findings, the start of the text, never
  attachments, and nothing that can pass for instructions without being marked as the
  message's content;
- corrections (§3.2) can sharpen the wording too (better descriptions, examples), not
  only train the judge.

### 4.3 Entities that stay the same

Grouping, superseding and resolving all depend on today's message about `BTC` getting
the same key as Tuesday's. A model inventing keys freely will drift. So:

- every key starts with the sender's **authenticated** domain (DMARC passing), so a forged
  sender can't attach to a real watch;
- the model **chooses** from that sender's known entities and open alerts, or says "new"
  (a `choice` question for the judge);
- a "new" entity that the embedding model finds nearly identical to a known one is merged
  or flagged;
- choices are logged, so drift shows up.

`resolves` works the same way: chosen from that sender's open items.

## 5. Derived state

### 5.1 Watches

- Grouped by entity; the latest reading wins for display, earlier ones are history.
- A firing alert stays open until a message resolves it, or you do.
- Repeats collapse into one open item with a count and first and last seen.
- An entity that fires and resolves more than N times in a window is shown once, as
  "flapping".

### 5.2 Conversations

Whose turn, from the last message and its asks; "your turn, 9 days" and "waiting on
them, 2 days". This builds on `tag:needs-reply` and `is:awaiting`.

### 5.3 Open items

Derived, not stored: unresolved needs-you items, firing alerts, conversations where it's
your turn, and deadlines within 14 days (configurable). Sorted by urgency, then age;
something that has waited long enough climbs a step.

### 5.4 Resolutions

Resolving an item, by a message or by hand with an optional note, writes a resolution
record shown on the day it was resolved ("hal /dev/sdq: replaced"): a small incident log.

## 6. Day cards

One card per calendar day, midnight to midnight in your time zone.

### 6.1 Sections, in order (empty ones left out)

1. **Needs you**
2. **Watches**: one line per entity, its latest reading that day
3. **Accounts**: grouped by entity
4. **Conversations**: active that day, with whose turn
5. **Ticker**: promotions, one line each, joined with ` · `
6. **Resolved**
7. **From you**: notes to yourself, as a count

Every line opens the message behind it; a line for several messages (eight saved-search
matches) opens a short list of them. No line holds a clickable outside link.

A conversation active on several days appears on each of them, and once in Open.

### 6.2 The footer

`22 messages · 1 likely scam · 2 spam · 3 unclassified`, or `22 messages · all accounted
for`. Counted from stored records, never from model output; each count opens those
messages. This is what makes it safe for the list not to come first.

### 6.3 Updating

Today's card updates as mail arrives. Earlier cards change only when late mail is dated
to that day, a resolution is added, or something is reclassified. Second person ("you")
throughout.

## 7. Layout

- **Cards**: newest first, the last 30 days, sized to their content so quiet days stay
  small. A date picker or "Earlier" opens older days.
- **Open**: docked at the bottom on wide screens, with a count, three to five rows, and
  collapsible. Each row offers open, resolve (with a note) and snooze. Snooze lasts until
  a time, or until something new arrives for that entity.
- **Phones**: one column of cards; Open is a tab.
- **The list**: one click or a key away. Each person chooses which comes first (Settings
  → Mail), as with conversations.

### 7.1 Colour

The app is very grey; Day View adds some colour, tuned easily and undone easily:

- **Needs you** is the loudest: an accent stripe on the card, stronger with urgency.
- **Sections** get a softly tinted sub-card and an emoji: 🔔 Watches, 🏦 Accounts,
  💬 Conversations, 🛍️ Ticker, ✅ Resolved, 📝 From you. The emoji and heading carry the
  meaning, so it works without colour.
- **All tints** are colour variables, with their own dark-mode values.

## 8. The message view

Over the day view, returning to the same place when closed. Shows the summary line that
led to it (to check it against the source), the classification (kind, trust, entity,
confidence, why), and Reclassify. Reply, forward, archive, resolve, open the whole
conversation.

Safe reading: what the reader already does (sandbox, no remote images), plus each link's
real destination next to its text, with a warning when the text names a different site;
for `suspicious`, links work only after the warning is opened.

## 9. Search

Search already merges full-text and semantic results. Add filters on the record:
`kind:`, `entity:`, `needs:you`, `trust:`, and let results include days as well as
messages. Exact tokens (`/dev/sdq`, order numbers, discount codes) are found by the
full-text half.

## 10. Notifications

Needs-you items at high urgency or above notify (web push, as today). Muted or always on,
per kind and per entity.

## 11. Testing it: the fixture day

Tests rebuild one invented day (domains under `.example`):

- 3 notes to yourself ("Test", "fifth test", "test")
- 7 saved-search match emails from a marketplace: 8TB HDD, Xeon Platinum 8280, EPYC
  7742, Tesla V100 32G PCIe, "ryzen bent pins", Tesla A100 PCIe, 16G 2666 ECC
- 2 store promotions: a pharmacy (BOGO, 50% off photos with a code) and a tool store
  (Black Friday extended, coupons expire Sunday)
- 1 bank balance alert (checking below your $100 threshold)
- 2 price alerts from an exchange (BTC −4.79% over 7h; later −8.25% to $45,025.91 over 4h)
- 1 credit card autopay offer
- 2 from a payment service: a new device added, and a $350.00 payment
- 1 disk alert from host `hal`: SMART self-test log read failed on `/dev/sdq`
- 1 rewards programme: 12 stars expiring 01/01
- 1 tax software: confirm your 2026 information
- 1 conversational message from a never-seen address asking for gift cards (must be
  `conversation`, `suspicious`, links not clickable until expanded)

Expected:

- one card, sections in §6.1's order;
- Open shows exactly three items (new device, disk alert, balance alert);
- the two payment-service messages land apart: the new device in Needs you, the payment
  in Accounts;
- the two price alerts make one Watches line with the **latest** reading;
- the saved searches make one line (or one per search), opening their messages;
- the tool store sale stays in the ticker; the expiring stars get a deadline;
- resolving the disk alert with "replaced" removes it from Open and adds a Resolved line;
- searching `/dev/sdq` and "drive failure on hal" both find the disk alert;
- the footer counts every message.

## 12. Phases

Each leaves the app usable.

0. **Try the judge.** Laya on natsumi against the fixture day and a few hundred real
   messages (read-only; nothing leaves the network), compared with the kinds the local
   model already gives, for a few wordings of each question. Decides which judge is the
   default, and the first version of the question catalogue.
1. **Extraction**: the record table, the judge interface, the extra fields in the
   existing classifier pass, records for every message, a 30-day backfill. Today keeps
   running alongside.
2. **Day cards**: rendering from records, the footer, the grid; the per-person setting
   for which view comes first.
3. **Open items**: derived state, the Open strip, resolve and snooze, resolution records.
4. **The message view**: classification, Reclassify with stored corrections, link
   destinations.
5. **Watches**: entity grouping, supersession, dedup, resolve pairing, flapping.
6. **Search, notifications, earlier days.**

Today's written summary retires once day cards have been checked against it.
