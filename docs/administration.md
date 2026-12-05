# Administration

The gear at the top right (administrators only) opens **Administration**: **People**,
settings for the whole server, such as domains, the mail server, AI and translation, and
**Policies**, which decide what the people on the server may change for themselves.

## People

**Administration → People** lists everyone with an account here: their mailbox, whether
they're an administrator, and when they were last active.

**Add a person** gives them a name, a mailbox and a sign-in name:

- **A new mailbox**: an address on one of your domains, and the password their mail apps
  (phones, Thunderbird) use. **One already on the mail server** links a mailbox that
  nobody uses yet, and **None yet** leaves it for later.
- Ailabox makes a **temporary password** and shows it once. Give it to them in person, or
  another way you trust: Ailabox sends no mail on its own. At their first sign-in they
  choose their own password before anything else.

Each person's page:

- **Administrator**: an administrator can manage the server and everyone on it. The last
  administrator stays one; nobody can demote, disable or remove themselves.
- **Reset password**: a new temporary password. It signs them out everywhere.
- **Reset two-step sign-in**, for a lost phone: it's off until they set it up again, which
  they must at their next sign-in if it's required.
- **Set mail-app password**: the password their mail apps sign in with.
- **Disable**: they can't sign in, and their sessions and API tokens stop working at
  once. Mail to them still arrives, and their mail apps keep working until you change
  the mail-app password. **Enable** reverses it.
- **Exceptions**: a different policy for this person only, for example letting one
  person import from Proton Mail Bridge on your network.
- **Import mail for them**, into their mailbox, for example when moving a company over.
- **Remove**: they can't sign in, and Ailabox forgets their settings, rules, views and
  search index. Choose whether to **keep the mailbox** (its mail stays on the mail server
  and can be linked to someone again) or **delete it with all its mail**, which can't be
  undone. You type their sign-in name to confirm.

## Policies

People can do anything unless an administrator turns it off. A family server can leave
every policy alone; a company can lock down what it must.

There are two kinds of setting.

**Personal choices that you may want to manage.** Each person decides in their own
**Settings**, unless you decide for them. For each one, choose:

- **Each person chooses**, with a default for people who haven't chosen yet; or
- **Set for everyone**: everyone gets your value and can't change it. Their settings
  show it with "Set by your administrator".

| Setting | Where people find it |
|---|---|
| Let the language model read my mail | Settings → AI and translation |
| Suggest labels for new mail | Settings → AI and translation |
| Write a summary of the day's mail on Today | Settings → AI and translation |
| Leave likely scams out of Today | Settings → AI and translation |
| Languages I read | Settings → AI and translation (each person chooses) |

**Permissions:** things people may or may not do. Administrators are never restricted.

| Permission | When it's off |
|---|---|
| Import their own mail | **Import mail** disappears from the account menu, and the import API refuses |
| Import from the server's own network (off by default) | People can import only from servers on the internet |
| Create their own addresses and aliases | On every domain (the default), only on domains you tick, or none |
| Create API tokens | No new tokens, and existing tokens of people who aren't administrators stop working |

Two more things to know:

- Importing from an address on the server's own network, such as Proton Mail Bridge on
  another computer, is off for everyone but administrators unless you allow it (for
  everyone, or one person as an exception). The server makes the connection, so it could
  otherwise reach services that should only be reachable from the server.
- Role addresses such as `postmaster@`, `abuse@`, `hostmaster@` and `admin@` are kept for
  administrators.

## Two-step sign-in

**Require two-step sign-in** makes everyone, administrators included, use an
authenticator app. People who haven't set one up see a setup screen at their next
sign-in, or at their next action if they're signed in already, and can do nothing else
until they have. While it's required, nobody can turn their own two-step sign-in off.
API tokens of people without it stop working until they set it up.

## What the configuration file still decides

The `[ai]` switches in `ailabox.toml` (`llm_classification`, `suggest_labels`,
`today_briefing`, `today_hide_scams`) are the defaults while no policy is set. When a
server is upgraded to a version with policies, the values saved in Administration → AI
become each person's default, so nothing changes until someone chooses otherwise.

## Coming later

Policies for groups of people, and letting people use their own AI provider.
