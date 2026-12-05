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
