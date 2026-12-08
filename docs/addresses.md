# Addresses and domains

Ailabox has no limit on domains or addresses. Use as many as you like: a different
address for each site you sign up to makes it obvious who shared or leaked it, and
lets you shut that one address off without changing any others.

## Addresses

**Settings → Addresses** lists your main address and every alias, with how much mail
each has received and when it last did.

- **New address → Random** makes an address like `shop-example.k3m9qa@example.com`.
  Say who it's for and that starts the address and becomes its note. Leave it empty
  for a fully random one.
- **New address → Choose a name** makes exactly the address you type: letters,
  digits, dots, dashes and underscores. A `+` isn't allowed, because the mail server
  already treats `you+anything@` as `you@`.
- In the composer, **From → + New address…** makes a random address and sends from it
  straight away.
- **Turn off** makes the server refuse new mail to that address, which is the thing to
  do when an address starts getting spam. Mail you already have is untouched. **Turn
  on** reverses it.
- **Remove** deletes the alias. Mail you already have stays.

You can send from any address. When you reply, Ailabox sends from the address the
message was sent to. Each address has its own display name and signature under
**Settings → Mail**.

Anyone can create and change their own addresses, on every domain unless an
administrator limited it to some domains or none (see [Administration](administration.md)).
Addresses are claimed on the whole mail server, so one already in use can't be taken, and
role addresses such as `postmaster@`, `abuse@` and `admin@` are kept for
administrators.

## Domains

**Administration → Domains** (administrators only):

- **Add a domain** to receive and send mail for it. Ailabox creates its DKIM signing
  keys and lists the DNS records to publish. See [DNS and deliverability](dns.md) for
  what each record does. The copy buttons next to each record's name and value put
  them on the clipboard, over HTTPS or plain HTTP. Most DNS providers want the name
  without your domain (`_dmarc`, or `@` for the domain itself).
- **Check DNS** looks up every record from the Ailabox server and marks each one
  **Published**, **Different** (something is there, but not what's expected), or
  **Missing**, with what was found instead and a short hint on what to change. It
  notices common slips: more than one SPF record, extra MX hosts, and a name
  published with the domain added twice (`_dmarc.example.com.example.com`), which
  happens when a provider adds the domain to a full name. Lookups give up after five
  seconds each. The optional records only help mail apps find your server.
- **Catch-all** delivers mail for any address at the domain, including addresses that
  don't exist, to your mailbox. It's convenient for making up addresses on the spot,
  but it attracts spam. Turn it off if that happens.
- **Remove** deletes a domain and its signing keys. It's refused while any address
  still uses the domain.

### Mail server name

The DNS records name your mail server (in MX, autoconfig and other records). Set it
under **Mail server name** to the host name your server is reachable by, for example
`mx.example.com`. Until it's set, the records show an internal name and Ailabox warns
you. The box starts with `stalwart.mail_hostname` from Ailabox's configuration.
