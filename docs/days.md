# Days

**Days**, under Today in the sidebar, shows a card for each day's mail, newest first,
for the last 30 days. Like Today, it only reads: nothing is moved or hidden, and every
line opens the messages behind it.

> Ailabox takes common-sense steps to filter out spam and scams, but no check is
> completely accurate. Being on a card doesn't mean a message is legitimate. If in
> doubt, check the original message.

## Where the cards come from

When mail arrives, Ailabox keeps a short record of what each message is: a
conversation, an alert from something you watch (a server, a price, a saved search), an
account notice (a bank, a payment service), or marketing; whether it needs you and how
urgently; and a one-line summary. The language model writes the record when it reads
the message (see [AI](ai.md)); spam, likely scams and mail from yourself are recorded
without it. The cards are built from these records, so they appear a little after the
mail does, once the model has read it.

## What a card shows

Sections, in this order, with empty ones left out:

- **Needs you**: what asks something of you, most urgent first: a firing alert, a new
  device on an account, a deadline.
- **🔔 Watches**: alerts, one line for each thing they're about, with its latest reading
  ("BTC is down 8.25% over 4h"). Seven matches for a saved search make one line; click it
  to see all seven.
- **🏦 Accounts**: notices from banks, shops and services, one line for each account.
- **💬 Conversations**: mail from people, with the first thing they ask. A message from
  someone pretending to be someone else shows a warning, never the model's summary.
- **🛍️ Ticker**: marketing, one short item each.
- **📝 From you**: how many notes you sent yourself.
- **❔ Not sorted**: mail no model has sorted yet (unsure, not allowed to read it, or
  still waiting), listed by subject so nothing is out of reach.

The footer counts every message that arrived that day, from the records, never from what
a model says: `22 messages · 1 likely scam · 2 spam · 3 unclassified`, or `22 messages ·
all accounted for`. The buttons beside it list the likely scams, spam and the rest.

## Opening on Days

**Settings → Mail → Open on** chooses what the app shows when it starts: the mail list,
Today or Days. The others stay one click away in the sidebar.

## What's coming

Days is new. Resolving and snoozing what needs you, an incident log of what was
resolved, reclassifying a message, and searching by what a message is are planned.
