# Install

These steps install Neutron with Docker Compose on one Linux server.

## 1. Get the deployment files

```bash
git clone https://github.com/duskglow/neutron.git
cd neutron/deploy
```

## 2. Generate the configuration

`neutron setup` asks a few questions (domain, host names, which database) and writes
`.env`, `neutron.toml` and `stalwart/config.json` with fresh secrets:

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/deploy" -w /deploy \
  ghcr.io/duskglow/neutron-api setup
```

To use an existing PostgreSQL server, answer **No** to the bundled database question.
Create the databases first:

```sql
CREATE ROLE neutron LOGIN PASSWORD '...';
CREATE DATABASE neutron OWNER neutron;
\c neutron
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

## 5. Configure the mail server

!!! note "Being automated"
    Neutron will configure Stalwart's domain, listeners and certificates for you.
    Until then, use Stalwart's own admin at `http://<server>:8080/admin`, only from
    the server or over an SSH tunnel. Sign in with the `STALWART_RECOVERY_ADMIN`
    credentials from `.env`.

## Without Docker

The backend is a normal Python package (`pip install neutron-mail`, Python 3.12+),
and the web app is a static build served by any web server that proxies `/api/` to
the API. See `web/Caddyfile` for the routes and security headers to copy.
