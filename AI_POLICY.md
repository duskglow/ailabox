# AI use policy

This policy covers AI tools used to *build* Ailabox. For the AI features *inside*
Ailabox (semantic search, Ask mode, routing suggestions), see [docs/ai.md](https://github.com/duskglow/ailabox/blob/main/docs/ai.md).

## How this project was made

Ailabox was written with [Claude Code](https://claude.com/claude-code), using Anthropic's
Claude Opus 5.5 model, under the direction of a human maintainer. The maintainer:

* set the goals;
* made the design decisions;
* tested it against a real Stalwart mail server and PostgreSQL;
* reviewed the results.

Commits co-written with AI carry a `Co-Authored-By` trailer that says so.

## AI-assisted contributions are welcome

You may use AI tools to write code, tests or documentation for Ailabox. We care about the
quality of a contribution, not about which tools produced it. [CLAUDE.md](https://github.com/duskglow/ailabox/blob/main/CLAUDE.md) gives
AI assistants the context they need.

## Your contribution is your responsibility

* **You are the author.** Whatever you submit, you are accountable for it: its correctness,
  its licensing, and its consequences. "The AI wrote it" doesn't explain a bug, a
  hallucinated API, or a broken test. Low-quality contributions are treated as low-quality
  contributions, whatever tool produced them. Under the [CLA](https://github.com/duskglow/ailabox/blob/main/CLA.md), AI-assisted code is
  your Contribution like any other.
* **Test it and review it yourself before you submit it.** Run the test suites (`pytest`,
  `npm run build`, `npm run lint`). Try the change for real, against a running Ailabox and
  Stalwart where that makes sense. Read every line. If you can't explain what a change
  does and why it's correct, it isn't ready.
* **Check the facts.** Anything that claims something about mail formats or protocols must
  be checked against the specification, not a model's memory. That covers MIME (RFC
  5322, RFC 2045–2049), IMAP (RFC 9051), JMAP (RFC 8620, RFC 8621), SMTP submission,
  DKIM (RFC 6376), SPF (RFC 7208), DMARC (RFC 7489), MTA-STS (RFC 8461), one-click
  unsubscribe (RFC 8058), OpenPGP (RFC 9580) and S/MIME. Stalwart's behaviour must be
  checked against [Stalwart's documentation](https://stalw.art/docs/) or a running server.
  Mail software that acts on invented facts loses mail, leaks it, or gets it rejected as
  spam.
* **Security code gets extra care.** Authentication, sessions, HTML sanitising, the
  remote-image proxy and anything touching keys or credentials must be reviewed line by
  line and have tests. A model's confident explanation of why something is secure proves
  nothing.

## Commit messages and pull requests

* **Descriptive and to the point.** Say what changed and why. Skip boilerplate, filler and
  marketing tone.
* **Free of hallucinations.** Describe only what the change actually does, how you actually
  tested it, and what you actually observed. Don't claim tests pass that you didn't run,
  cite issues that don't exist, or describe behaviour you didn't verify.
* **Disclose substantial AI help.** Add a trailer such as
  `Co-Authored-By: <model or tool>` or `Assisted-by: <tool>` to the commit message. It isn't
  a penalty. It helps reviewers know where to look harder.

## This project's own rules still apply

AI assistance changes nothing in [CONTRIBUTING.md](https://github.com/duskglow/ailabox/blob/main/CONTRIBUTING.md). In particular:

* **Never paste real mail, addresses, passwords, API tokens, DKIM or PGP private keys, or
  database dumps into an AI service** you don't control. Mail is other people's private
  correspondence too. Use made-up test messages, with `example.com` addresses.
* Test fixtures contain only invented messages and addresses, never real ones, even
  redacted.
* Ailabox's own AI features never send message content to a cloud provider unless the
  user has turned that provider on for that feature. Don't add a path that does.
* Don't copy code from projects whose licenses aren't compatible with both the AGPL and
  Ailabox's commercial licensing (see the CLA, section 6).

Maintainers may ask how a change was produced and tested. They may decline contributions
that show signs of unreviewed generation, such as code that doesn't match its description,
tests that don't test anything, or confidently wrong explanations.
