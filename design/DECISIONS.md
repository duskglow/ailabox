# Day View: decisions

Decisions on [the Day View design](day-view.md), newest last. Each says what was decided
and why. Change a decision by adding a new entry that replaces it, not by editing.

## 2026-12-04

1. **Without a language model, Ailabox is a normal mail client.** Day View needs a model
   that may read the person's mail (`ai.read_mail`). Without one, the mail list is the
   main view and nothing is lost; there's no reduced Day View built from headers.

2. **Likely scams and spam get no line anywhere, only a count** at the end of the day
   card (`1 likely scam · 2 spam`). The classifiers must be good enough for that count
   to be trusted. Suspicious messages that aren't likely scams get a fixed line, never a
   model-written payload, so hostile text never speaks in Ailabox's voice.

3. **Unclassified messages are counted, not listed.** The count opens them, and the mail
   list is always one click away.

4. **Every message gets a stored record**, even one no model read (no consent, model
   down, likely scam), saying why. The footer is counted from records, never from model
   output, so it can't silently lose a message.

5. **A monitor must be trustworthy, or it isn't one.** Its sender passes DMARC and has
   written before; otherwise it falls back to account or unclassified. Admins and people
   help it classify properly through corrections.

6. **Entity keys are chosen, not invented.** They start with the sender's authenticated
   domain; the model or judge picks from that sender's known entities and open alerts
   (or says "new"); near-duplicates are caught with the embedding model; choices are
   logged. A dedicated extraction model only if the logs show drift.

7. **Classification goes through a judge interface** with interchangeable backends: the
   language model (default), Laya (self-hosted, Jev-compatible protocol), Jev (cloud,
   behind the same admin and consent switches as other cloud AI). The language model
   still writes payloads and extracts readings. Phase 0 tests Laya on real mail before
   it's relied on.

8. **Judge questions are prompts.** Plain-language instructions and label descriptions,
   kept in one versioned catalogue, the same for every backend, tuned against the
   fixture day and real mail.

9. **Which view comes first is a per-person setting** (Settings → Mail). Day View is a
   differentiator, not a requirement.

10. **Phones get one column of cards**, with Open as a tab. The grid is presentation;
    the records are what matter.

11. **Days run midnight to midnight, local time.**

12. **A conversation active on several days shows on each**, and once in Open.

13. **Snooze lasts until a time, or until something new arrives** for that entity, like
    snoozing today.

14. **The confidence threshold for `unclassified` starts at 0.6 and is configurable**
    (likely a managed preference). The distribution is logged to tune it.

15. **No week view for now.** Cards sized to their content keep quiet days short.

16. **Some colour.** Needs-you keeps the loudest accent; sections get soft tinted
    sub-cards with emojis. All of it is colour variables, easy to tune or undo.

17. **Fixtures are invented.** The sample day is rebuilt with `.example` domains and
    made-up hosts and amounts, never copied from real mail.

## 2026-12-05: phase 0, trying Laya

Laya (convaiinnovations/laya, the three encoder checkpoints, on natsumi's GPU) and the
local language model (Qwen3-14B) on the invented sample day (19 messages, notes to
yourself left out) and 97 recent real inbox messages, read-only. Three wordings of the
kind question.

| | Laya, best wording | Qwen3-14B |
|---|---|---|
| Kind, invented day | 8 / 19 | 19 / 19 |
| Kind, real mail, agreeing with the local model's earlier kinds | 61% | (the reference) |
| Needs you, invented day | 3 / 19 | 12 / 19 (all 4 real ones found; says yes too often) |
| Time per message | 0.17 s for 5 questions | about 1 s |

Laya without teaching calls saved-search matches promotional, misses security notices,
and is unsure of nearly everything (almost every answer below 0.6). A line naming the
recipient at the top of the message made it answer "self" for most mail; whether a
message is from yourself is decided in code instead. The longer, described wording did
worse than the short one: wording matters, and not always in the expected direction.

18. **The language model is the default judge.** It already classifies kinds well
    enough. Its weakness is saying "needs you" too often, which is for the question
    catalogue to fix (sharper criteria, examples, a score instead of yes or no).

19. **Laya stays a possible backend, not used for now.** Its strength is supposed to be
    learning from examples; once Reclassify gives us corrections, test it again taught
    with them. Its server here only answers questions; teaching it needs the library.

20. **"Self" is decided in code**: From is one of your own addresses and the message
    wasn't received from outside. Questions don't name the recipient.

21. **The evaluation is kept, not the data.** The scripts belong in the repository as a
    tool (with the invented day); results from real mail are summarised here and never
    stored.

## 2026-12-05: phase 1, records

22. **A record per received message, with a status**: classified, unclassified, spam,
    scam, self, or unread (no model read it). Received means not a draft and not only
    in Sent or Drafts, wherever it's filed, so mail a rule files past the inbox counts.
    Spam and scam records keep nothing the model wrote.

23. **Spam is decided the way Today decides junk**: the junk mailbox, marked junk, a
    sender you called spam, or the learned junk detector at its threshold.

24. **The questions ride along with the classifier's one call** (`ai/questions.py`,
    version 1): no second model pass for new mail. Mail the classifier doesn't see
    (filed elsewhere, the backfill) gets the same call from the record step, which
    changes nothing but the record.

25. **The DMARC result is kept** on the scam score (`authenticated`), so a monitor's
    and an account's trust can be checked later. Scoring mail again keeps the language
    model's earlier view of it.

26. **A monitor needs DMARC and a known sender domain** (three or more messages, as the
    scam checks count it). Anything else the model calls a monitor becomes an account,
    with a note saying why.

27. **Entity keys are `{sender's registrable domain}:{slug of the label}`**, or a key
    already listed for that sender. A choice that isn't listed becomes a new key under
    the sender's own domain, so a message can't attach itself to another sender's
    entity.

28. **Backfill: the last 30 days, newest first, after new mail.** New mail older than
    30 days when it arrives (an import) gets no record; the record window and the
    backfill are the same constant.

29. **Checking before showing**: `ailabox day-report` prints a day as a card would
    group it, with the footer, counted from records. Phase 2 starts once it reads
    sensibly against Today on real days.

## 2026-12-05: question catalogue v2

What the backfill showed (2,271 records over 30 days of real mail, summarised only):
every message got a record, none unclassified or unread; with thinking on, about 17 s
a message (p90 21 s), about 230 an hour. The kinds read sensibly. The problems were
entities that stuck to the wrong thing (a statement filed under an earlier security
notice's entity, one saved search's matches under another's), payloads that repeated
the entity's name, deadlines for terms taking effect, renewals and fundraising goals,
needs-you for terms updates and renewals, and alert states that varied between
identical alerts.

v1 against v2 on invented mail (the invented day plus cases built from those
patterns, 32 messages): entity reuse right 4/10 → 8/10, payloads repeating the label
17/32 → 3/32, deadlines 4/7 → 7/7, needs-you 26/29 → 28–29/29, alert state 5/6 →
6/6. Kind stayed at 28–31/32: a "below the alert you set" balance mail is still often
called an account (it still shows as needs-you and firing), and a holiday greeting from
a bank still counts as an account.

30. **Rules in code where wording isn't reliable.** Marketing never needs you, never
    has a deadline and has no entity (it's grouped by sender), whatever the model says.
    The model's choice of key is its first word (it sometimes copies the type after it).
    A chosen key keeps the label it already has, so one thing keeps one name.

31. **Known entities are listed with their type**, marketing ones left out, and the
    question asks for the same thing exactly (the same search words, account number,
    host and device), not the same company.

32. **Payloads don't repeat the entity's name**; the card shows the two side by side.

33. **A deadline is a date by which something is lost** (a fee, expiring points, a
    cancellation). Terms taking effect, renewals that go ahead by themselves and sales
    ending are not deadlines.

34. **Firing means something is wrong until a later message says otherwise**; price
    moves and search matches are info.

35. **The classifier's needs-action wording changed too** (it also feeds Today): not
    for terms updates, renewals or payments that happen by themselves, statements, or
    notices that something happened when nothing is wrong.

36. **A firing alert from a sender that checks out needs you** (a trusted monitor or
    account), whatever the model said about acting on it. Unverified mail can't put
    itself on your list this way. A record with no line from the model shows the
    subject.

37. **Records note the model that made them**, and `ailabox day-backfill` remakes them
    (those with older questions, or all with `--all`), so two models can be compared
    on the same mail.

38. **Qwen4-35B-A3B, thinking off, for the version 2 backfill.** On 60 real messages
    against Qwen3-14B with thinking on: 6.5 s a message against 17.4 s, no failures,
    the same needs-you and deadlines in 59 of 60, and right in most of the 15 kinds
    they disagreed on (newsletters, follower notices and deliveries that Qwen3 called
    conversations or monitors). With thinking on, Qwen4 ran past the answer limit in 4
    of 32. Either model is good enough; which one runs is a setting.

## 2026-12-06: your own systems

The RAID controller's alerts (about 14 a day) never became monitors: they carry no DKIM
and their domain has no DMARC record, so they never count as authenticated. Looking at
the topmost Received header of recent mail showed that Stalwart records the real
connecting address of internet mail (no forwarder in front hides it), and that the
RAID mail arrives over the internet from the home connection's address, not from the
local network.

39. **Administrators list their own networks and domains** (Administration → Mail
    server → Your own systems). Mail from a listed network counts as authenticated
    whatever its From says; mail from a listed domain counts as from your own systems
    only when it passes DMARC (a domain alone proves nothing).
40. **The address comes only from the topmost Received header, and only if Stalwart
    wrote it** (its "by" names this server and "(Stalwart SMTP)"). The HELO name is
    the sender's choice and is ignored; imported mail, whose topmost header is the old
    provider's, never matches. Networks broader than /8 (/32 for IPv6) and loopback are
    refused.
41. **Own systems are authenticated and known**: the scam checks treat them as
    authenticated, and Day View lets them be monitors even from an address you've
    never written to. Saving rescores the last 30 days; a record whose trust changed is
    made again, others are left alone.
42. **Mail from a trusted network is never junk unless you say so.** Stalwart's spam
    filter put every RAID alert in Junk (unsigned mail from a home address), and an
    internal machine sending junk is itself worth knowing about. The first time a
    message is seen as from a trusted network it is moved out of Junk (through JMAP,
    labels kept, `$notjunk` set); the learned junk filter and sender categories don't
    apply to it in Today or Day View. Only the first time, so a message you put back in
    Junk stays there. The DMARC and "forged own domain" findings don't apply to it
    either: where it came from vouches for it. Trusted domains aren't moved: DMARC
    proves who sent it, not that it isn't junk.

## 2026-12-08: phase 2, day cards

43. **Days is its own view, beside Today**, not a replacement yet: Today retires once
    the cards have been checked against it. Each person chooses what the app opens on
    (mail list, Today or Days), stored with their other preferences.
44. **Cards are built on request from the records**, one query for the days shown, and
    nothing is stored about the cards themselves. The browser asks again every minute
    and when mail changes; records arrive after the model has read the mail.
45. **Needs you, watches and accounts are already grouped by entity**: the latest
    record's line and reading win, and the line opens every message behind it. On real
    mail one RAID array fired 24 times in two days; one line each would bury the rest. Full supersession,
    resolve pairing and flapping remain phase 5.
46. **A "Not sorted" section** lists unclassified, unread and not-yet-recorded mail by
    subject. The design only counts them in the footer, but then they'd be reachable
    only through it; spam and likely scams stay footer-only.
47. **Empty days get a small card** ("No mail"), so the grid has no gaps.
