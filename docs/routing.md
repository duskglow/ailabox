# AI routing

Ailabox can suggest labels for new mail, learn from what you accept, and point out
mail that needs a reply. It works on *suggest, then learn*: nothing is filed for you
until you say so, label by label.

[Rules](rules.md) always run first. AI routing only looks at new inbox mail that's
still in the inbox after rules have run.

## Label suggestions

When new mail arrives, Ailabox compares it with mail you've already labelled. If its
closest labelled neighbours mostly share a label, and are close enough, that label is
suggested in a bar above the message:

> Label as **Receipts**? 86% · Add · No

- **Add** applies the label. **No** dismisses the suggestion. Both teach Ailabox
  which suggestions are useful, and the track record shows in settings.
- Hover over the suggestion to see why it was made.
- `has:suggestion` finds every message with a suggestion waiting.

This needs an [embedding model](ai.md) and nothing else. It compares your mail with
your own mail on your own server, so nothing is sent anywhere. A label needs at least
three labelled messages before it's suggested, and more examples make better
suggestions.

### Using the language model as well

If a [language model](ai.md) is configured, you can also turn on
`ai.llm_classification`. Each new inbox message is then sent to the model once, which:

- picks a label when similar mail doesn't settle it, giving its reason, and
- decides whether the message needs a reply from you. If it does, the message gets the
  tag `needs-reply` and a short note saying why.

!!! warning "Privacy"
    With `llm_classification` on, an excerpt of every new inbox message goes to the
    language model. Only turn it on with a provider you trust with your mail, such as
    a model running on your own hardware.

Models aren't good at judging their own confidence, so suggestions from the language
model are capped at 80%.

## Applying labels automatically

Open your account settings and scroll to **Label suggestions**. For each label you can:

- turn suggestions off, and
- choose **Apply automatically** at 95%, 90% or 80% confidence. Suggestions that clear
  the threshold are applied without asking. They still appear in the label's track
  record.

Automatic labelling is off for every label until you turn it on. Let a label build a
good track record first. Because language-model suggestions are capped at 80%, only
the 80% setting lets the model file mail on its own.

## From suggestions to rules

When you accept a suggestion, and at least three messages from that sender's domain
have now been given that label from suggestions (accepted or applied automatically),
Ailabox offers **Make a rule**. It opens the rule editor with the search (`from:example.com`) and the label
filled in, so you can make it permanent. It isn't offered if a rule already searches
for that domain.

## Other signals

- **First-time sender.** The reader notes when this is the first mail you've had from
  an address. This helps with phishing that pretends to be someone you know.
- **One-click unsubscribe.** For mailing lists that support it (RFC 8058),
  **Unsubscribe** sends the request from the server after you confirm, without opening
  the sender's web page. The request gets the same address checks as the image proxy,
  so it can't reach your internal network. Lists that don't support it show their
  unsubscribe link instead.

## Suggested views

**+ Add suggested views** under Views in the sidebar adds:

| View | Search | Needs |
|---|---|---|
| Needs reply | `tag:needs-reply in:inbox` | `llm_classification` |
| Waiting on others | `is:awaiting` | nothing |
| Suggestions | `has:suggestion` | an embedding model |

`is:awaiting` finds conversations where you sent the last message more than two days
ago and nobody has replied.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `ai.suggest_labels` | `true` | Suggest labels from similar mail. |
| `ai.llm_classification` | `false` | Also ask the language model about each new inbox message. |

See the [configuration reference](configuration.md) for all settings.
