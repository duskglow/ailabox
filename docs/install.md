# Install

These steps install Ailabox with Docker Compose on one Linux server.

## 1. Get the deployment files

```bash
git clone https://github.com/duskglow/ailabox.git
cd ailabox/deploy
```

## 2. Generate the configuration

`ailabox setup` asks a few questions (domain, host names, which database) and writes
`.env`, `ailabox.toml` and `stalwart/config.json` with fresh secrets:

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/deploy" -w /deploy \
  ghcr.io/duskglow/ailabox-api setup
```

To use an existing PostgreSQL server, answer **No** to the bundled database question.
Create the databases first:

```sql
CREATE ROLE ailabox LOGIN PASSWORD '...';
CREATE DATABASE ailabox OWNER ailabox;
\c ailabox
CREATE EXTENSION IF NOT EXISTS vector;   -- needs a superuser
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE ROLE stalwart LOGIN PASSWORD '...';
CREATE DATABASE stalwart OWNER stalwart;
```

Setup checks that it can connect and that the extensions are installed.

## 3. Create the DNS records

Setup prints the A, MX, SPF and DMARC records to create. DKIM, MTA-STS and TLS
reporting records come later from the domain screen. Details are in
[DNS and deliverability](dns.md).

## 4. Start

```bash
docker compose up -d
docker compose logs api | grep "setup token"
```

Open `https://<web host>`, enter the setup token from the log, and create your
administrator account. Then turn on two-factor authentication under
**Security** (press <kbd>Ctrl</kbd>+<kbd>K</kbd> and type "security").

## 5. Create your mailbox

Ailabox comes with its own mail server, Stalwart, and your mail lives there. After you
sign in for the first time, Ailabox asks for the address you want, such as
`you@example.com`, and a password for mail apps. It then:

- gives the mail server the host name you chose during setup, if it has none yet,
- adds the domain to the mail server if it's new, with its DKIM signing keys, and
- creates the mailbox and connects your Ailabox account to it.

The mail-app password is what phones and programs such as Thunderbird use to sign in,
along with your address. It's separate from your Ailabox password.

If the mail server already has mailboxes, for example from an earlier installation,
choose **Use a mailbox that's already on this server** instead.

## 6. Finish the DNS records and bring your mail

- **Settings → Domains** lists every DNS record your domain needs, including DKIM,
  and checks them. The mail server's host name is at the top, if you need to change it.
  If your server can't send mail directly (many home and cloud connections can't), set up
  **Sending through a relay** on the same page; see
  [DNS and deliverability](dns.md#sending-through-a-relay).
- **Settings → Import** copies mail in from Gmail, Proton (through Proton Mail Bridge),
  any IMAP server, or mbox and Maildir files. See [Migrating](migration.md).

You don't need Stalwart's own admin pages for any of this. They're at
`http://<server>:8080/admin` for anything Ailabox doesn't cover; use them only from the
server or over an SSH tunnel, and sign in with the `STALWART_RECOVERY_ADMIN`
credentials from `.env`.

## Without Docker

The backend is a normal Python package (`pip install ailabox`, Python 3.12+),
and the web app is a static build served by any web server that proxies `/api/` to
the API. See `web/Caddyfile` for the routes and security headers to copy.
