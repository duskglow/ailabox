# The mail server

Ailabox's mail server is [Stalwart](https://stalw.art/). **Administration → Mail server**
(administrators only) shows how it's doing and lets you fix the common problems
without going into Stalwart itself:

- **Problems** at the top, each with its fix. Administrators also see a red banner in
  the app while a serious one lasts.
- **Mail flow**: whether mail is arriving, whether Ailabox keeps up, and whether the AI
  models answer.
- **Test connections** to every mail port.
- **Relay in front**: which relays each port trusts, and adding port 587.
- **Blocked addresses**, **Never banned**, and **When to ban**.
- **Log**: Stalwart's own log, searchable.

## Ports

| Port | For | Open to the internet? |
|---|---|---|
| 25 | Other mail servers delivering to you | Yes, always |
| 465 | Mail apps sending (encrypted from the start) | Only if you use mail apps away from home |
| 587 | Mail apps sending (STARTTLS) | Only if an app insists on it |
| 993 | Mail apps reading (IMAP) | Only if you use mail apps away from home |

Ailabox's own web app needs none of these: it reads and sends through Ailabox. Stalwart's
first setup has no listener on 587; **Add port 587** creates one (Stalwart opens it when
it next starts).

## Mail flow

Things that stop mail quietly, checked every minute while the page is open:

- **Newest mail in Stalwart**, for each mailbox, asked of Stalwart itself (Sent and
  Drafts left out). When nothing has arrived for a while, it's marked *Quiet* and the
  banner says so. Set how long under the table (**Warn when no mail has arrived for …
  hours**; 0 never warns). Pick something a little longer than your quietest normal
  stretch: a few hours for a busy mailbox, a day or more for a quiet one. Until it's set
  there, `stalwart.quiet_hours` in the configuration file applies (12 by default). Stalwart and
  Ailabox can both be fine while mail stops before it reaches them: a relay or tunnel
  in front that went down, port forwarding, or DNS. Compare the time with when mail
  stopped, and check those first.
- **Ailabox**: *In step* when Ailabox has synced everything Stalwart has. *Behind* means
  Stalwart has mail more than ten minutes old that Ailabox doesn't; check that the
  worker is running (`docker compose ps`).
- **AI models**: whether the embedding and language models answer, from the API's side
  of the network. *Unreachable* names the host and the error. A model server that only
  listens on its own machine (`127.0.0.1`) is refused from everywhere else. Cloud
  services aren't checked.
- **Waiting to be processed**: how many messages each background step still has to do
  (search indexing, scam checks, classification, Day View records), and when the
  oldest arrived. While a model is unreachable its work waits and catches up once it
  answers, so nothing is lost; a queue that only grows means a step is stuck.

Everything here is counts and dates, never what's in the mail.

## Testing connections

**Test all ports** connects to each mail port twice:

- **Mail server**: straight to Stalwart's container. If this fails, Stalwart itself
  isn't answering on that port.
- **Through your public name**: to the mail server name in Administration → Domains, the way
  the internet reaches you, through your relay or router. This test starts from your
  own server, and some home routers can't loop a connection back in (no "hairpin NAT"),
  so a failure here isn't always a failure for everyone else.

Each test greets, switches to encryption and hangs up. It never signs in and never sends
mail. For SMTP it also looks the connection up in the log and shows the address Stalwart
saw it come from (**Seen as**).

Common results:

- **Connection refused**: nothing listens on that port at that address.
- **Closed straight away, before any greeting**: Stalwart has blocked the address it
  sees the connection come from; or it expects a PROXY header from that address and
  didn't get one; or it got one from an address it doesn't trust; or Docker publishes
  the port but Stalwart has no listener behind it.
- **The TLS handshake failed** on 465 or 993 through a relay: the relay sends a PROXY
  header that the port doesn't trust.
- **Seen as an internal address**: something in front hides the senders' addresses.
  See below.

## A relay in front

If mail reaches your server through a relay (a VPS running nginx or HAProxy, see
[Running at home](home-server.md)), the relay opens its own connections. Without the
PROXY protocol, Stalwart sees the relay's address for every message:

- SPF and DMARC are checked against the relay's address, so genuine mail fails them.
- Spam checks lose the sender's address.
- Stalwart's automatic bans hit the relay, and one ban shuts out everyone.

The fix has two halves, done in this order:

1. In **Relay in front**, add the address the relay's connections arrive from to each
   port the relay forwards, and restart Stalwart (`docker compose restart stalwart`).
2. Turn on the PROXY header in the relay (nginx: `proxy_protocol on;` in each mail
   `server` block; HAProxy: `send-proxy-v2`).

A trusted address must start every connection with a PROXY header; anything else from
it is closed. An address that isn't trusted mustn't send one: Stalwart reads the header
as a garbled command, and enough of those in a day get the address banned for "port
scanning".

### The address Stalwart sees

The address to trust is the one Stalwart sees, which isn't always the relay's own:

- Connections that Docker passes on with its port proxy instead of its firewall rules
  arrive from the Docker network's gateway, such as `172.18.0.1`. On some hosts this
  happens to everything coming in over a VPN such as Tailscale.
- Run **Test all ports** and look at **Seen as**, or search the **Log** for
  `smtp.ehlo`: the `remoteIp` of mail arriving through the relay is the address to
  trust.

When Ailabox notices most mail on port 25 arriving from one internal address, it says so
under Problems.

## Bans

Stalwart bans an address by itself when, within a day, it sees too many:

- failed sign-ins (100 by default),
- rejected recipients, i.e. guessing addresses (35),
- SMTP sessions that time out (150),
- garbled input or probing for web exploits (30).

A banned address is refused on every port before Stalwart says anything. Bans last for
good unless you choose a length under **When to ban**. A day is a reasonable choice: an
attacker gets one go a day, and a mistake fixes itself.

If Stalwart bans an internal address (a relay, Docker's gateway), Ailabox shows it as a
problem with an **Unblock** button: everyone behind that address is shut out.

**Never banned** is for your own networks. Don't put a relay there: failed sign-ins
through it would never be stopped. Trust it under Relay in front instead, so bans apply
to the real senders.

## Your own systems

Alerts from your own servers (a RAID controller, a backup job, a router) are often sent
without the DKIM signature and DMARC record that prove who sent a message. Ailabox then
treats them like mail from any unknown sender: the scam checks are stricter, and Today
won't treat them as alerts that need you.

**Your own systems** lists where they come from:

- **Networks**: mail that reaches this server from one of these addresses counts as
  authenticated, whatever its From says. The address is the one Stalwart saw, read
  from the Received header Stalwart itself adds, so a sender can't fake it. A single
  address (your home's internet address, if the alerts go out through it) or a range
  (`192.168.1.0/24`) both work; ranges broader than /8 (/32 for IPv6) are refused.
  Anything on those networks can send trusted mail, so keep them narrow, and update a
  home address when your provider changes it.

  Mail from these networks comes through even if it looks like junk: if Stalwart's
  spam filter put it in Junk, Ailabox moves it to the inbox, and Today doesn't count it
  as junk. One of your machines sending junk is worth knowing about. If you move such a
  message back to Junk yourself, it stays there.
- **Domains you run**: mail from these domains (and their subdomains) that passes DMARC
  counts as from your own systems, even if you've never written to that address.

If a relay sits in front of Stalwart without passing on senders' addresses (see A relay
in front), Stalwart sees every message as coming from the relay: never list the relay's
address here, or all mail would be trusted.

Saving checks the last 30 days of mail again, so the change shows there too.

## The log

Stalwart writes a log file a day into a folder shared with Ailabox (the `stalwart_logs`
volume in Ailabox's Compose file). The **Log** section shows it newest first:

- **Kind**: security and bans, connections, delivery, or everything.
- **Level**: info and up, warnings and errors, or errors only.
- **Search**: any text, such as an address, a domain or an event name like
  `security.ip-blocked`.
- Click an IP address to see only that address; click a line for the whole entry.

Ailabox keeps 14 days of log files (`stalwart.log_days` in the
[configuration](configuration.md)). The log holds mail addresses and IP addresses, and
only administrators can see it.
