# Senders

Most of a large mailbox comes from a few hundred senders: shops, newsletters,
notification systems, spam. **Senders** (in the sidebar, or "Senders" in the command bar)
lists everyone who sends you mail, biggest first, so you can deal with each one once
instead of message by message.

## The list

Each row is one sender. Mail is grouped by domain (`shop.example`), except from shared
providers such as Gmail, Outlook or Proton, where each address is its own sender.
**Each address separately** groups everything by address instead.

For each sender you see:

- how many messages they've sent, how many are unread, and the latest;
- **You've written to them**, if you've ever sent mail to them or their domain, a good
  sign they matter;
- **Mailing list**, if their mail comes through a list;
- a **category** from the language model, if you've asked for one (see below).

Choose what to see (senders without a decision, low priority, spam, kept, or everyone),
search by name or address, and order by most mail, most unread or latest. **Show more**
loads the next senders; nothing is split into pages you have to click through.

## Deciding

For each sender, or for every sender you've ticked:

- **Low priority**: their mail gets the label *Low priority* and leaves the inbox. It's
  still there, under that label and in search.
- **Spam**: their mail moves to the spam folder.
- **Keep**: they're fine. Nothing moves, and they leave the undecided list.

A decision covers the sender's mail that's already here and **new mail as it arrives**:
just after your rules run, new mail from a low-priority sender is filed the same way, so
it doesn't notify you either. A decision about an address overrides one about its domain,
so you can mark `shop.example` low priority and still keep `orders@shop.example`.

Large senders are filed a thousand messages at a time, with a progress bar. If something
interrupts it, decide again: it carries on with the mail that hasn't moved yet.

**Undo** clears a decision, so new mail is no longer filed. Mail already filed stays
where it is; move it back with a search such as `from:shop.example label:"Low priority"`.

**Unsubscribe** appears for senders that support one-click unsubscribe: Ailabox asks
their server to stop, after you confirm, without opening their web page.

## Categories from the language model

If a [language model](ai.md) is set up and `ai.llm_classification` is on, tick some
senders and choose **Suggest categories**. For each sender, the model reads the subjects
of their recent mail (not the messages themselves) and answers with a category:
personal, receipts and accounts, notifications, newsletter, marketing, or looks like
spam, with a short reason you can see by hovering over it. It's one request per sender,
so a few hundred senders take a few minutes, and the list fills in as answers arrive.

Categories are a hint; nothing is filed until you decide.

## With label suggestions

Senders handles the bulk by who sent it. [Sorting the mail you already
have](routing.md#sorting-the-mail-you-already-have) then suggests labels for what's
left, by what it's like, learning from the labels you have. The two work well in that
order.
