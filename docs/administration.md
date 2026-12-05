# Administration

The gear at the top right (administrators only) opens **Administration**: settings for
the whole server, such as domains, the mail server, AI and translation, and **Policies**,
which decide what the people on the server may change for themselves.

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
| Create their own addresses and aliases | On every domain (the default), only on domains you tick, or none |
| Create API tokens | No new tokens, and existing tokens of people who aren't administrators stop working |

Some limits hold whatever the policies say:

- Only administrators can import from an address on the server's own network, such as
  Proton Mail Bridge on another computer. Otherwise anyone could use the import to reach
  services that should only be reachable from the server.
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

Adding people and their roles from Administration, rules for one person or a group of
people, and letting people use their own AI provider.
