# Backup, restore and moving

## What to back up

| What | Holds | If you lose it |
|---|---|---|
| **Stalwart's database** | Your mail, accounts, domains, aliases, DKIM keys and server settings | Your mail is gone |
| **Ailabox's database** | Rules, saved views, labels, AI suggestions and the search index. Also the instance secret key and everything encrypted with it: your OpenPGP and S/MIME private keys, saved import passwords and the notification key | Encrypted mail you received can no longer be read here, and your rules and settings are gone. The search index can be rebuilt; the rest can't |
| **Stalwart's data volume** (`stalwart_data`) | Anything Stalwart keeps on disk. With the default config, mail lives in Stalwart's database and the volume stays small | Back it up anyway: it's cheap |
| **`deploy/.env`, `deploy/ailabox.toml`, `deploy/stalwart/config.json`** | Database passwords, the setup choices, and `secret_key` if you set one | You can recreate them by hand, as long as you know the passwords and any `secret_key` |

Back up **both databases**. The Ailabox database can't be rebuilt from the mail alone,
because it holds keys that exist nowhere else.

Keep backups somewhere safe. The two databases hold your mail and your private keys,
and the config files hold the passwords that open them. Use a tool such as
[restic](https://restic.net) to keep encrypted copies off the server.

### The secret key

Ailabox encrypts the secrets it stores with an instance secret key. If `secret_key` is
empty in `ailabox.toml` (the default), Ailabox generates the key on first start and
keeps it in its database. Then backing up the database also backs up the key.

If you set `secret_key` yourself, keep a copy of it with your backups. **Never change it,
and never add one to an installation that already has stored secrets.** A configured
key replaces the stored one, and everything encrypted with the old key can no longer
be read.

## Backing up

Run these from the `deploy` directory.

### With the bundled database

```bash
docker compose exec -T db pg_dump -U postgres -Fc ailabox  > ailabox.dump
docker compose exec -T db pg_dump -U postgres -Fc stalwart > stalwart.dump
```

### With your own PostgreSQL

Use the database names and roles from your `ailabox.toml` and `stalwart/config.json`:

```bash
pg_dump -Fc -h db.example.com -U ailabox  ailabox  > ailabox.dump
pg_dump -Fc -h db.example.com -U stalwart stalwart > stalwart.dump
```

### The data volume

Docker prefixes the volume with the Compose project name. `docker volume ls` shows it
(`ailabox_stalwart_data` for a default install):

```bash
docker run --rm -v ailabox_stalwart_data:/data -v "$PWD:/backup" alpine \
  tar czf /backup/stalwart-data.tgz -C /data .
```

The dumps can be taken while everything runs. The two databases don't need to match
to the second: Ailabox catches up with Stalwart when it starts.

## Restoring

1. Stop the stack: `docker compose down`.
2. Put back `.env`, `ailabox.toml` and `stalwart/config.json`.
3. Restore the data volume (create it first with `docker volume create` if it's new):

    ```bash
    docker run --rm -v ailabox_stalwart_data:/data -v "$PWD:/backup" alpine \
      tar xzf /backup/stalwart-data.tgz -C /data
    ```

4. Restore both databases. With the bundled database, start it alone first. On an
   empty data directory it creates the databases, roles and extensions:

    ```bash
    docker compose up -d db
    docker compose exec -T db pg_restore -U postgres -d ailabox  --clean --if-exists < ailabox.dump
    docker compose exec -T db pg_restore -U postgres -d stalwart --clean --if-exists < stalwart.dump
    ```

    With your own PostgreSQL, create the two databases and roles as in
    [Install](install.md), then run `pg_restore` into each as its owner. Add
    `--no-owner` if the roles have different names.

5. Start everything: `docker compose up -d`. Ailabox runs any pending database
   migrations on start.

## Moving to another server

A move is a backup on the old server and a restore on the new one.

1. On the new server, install Docker and clone the repository. Check out the same
   release, or a newer one (see [Upgrading](upgrading.md)).
2. On the old server, stop the stack and take the backups above. Stopping first means
   no mail arrives after the copy is taken.
3. Copy the backups and the three config files to the new server's `deploy` directory,
   and restore.
4. If your databases are on a separate PostgreSQL server that stays where it is, skip
   the database steps: copy the config files, start the stack on the new server, and
   make sure that server is allowed to connect.
5. Keep the Compose project name. If the old server ran under a different name (the
   `name:` in `compose.yaml`, or `COMPOSE_PROJECT_NAME` in `.env`), either keep that
   name in `.env` or restore the volume under the new name.
6. Update DNS for the new address: the mail host's `A`/`AAAA` records, and the web
   address if it moved. The `MX`, SPF, DKIM and DMARC records point at names, so they
   stay the same unless an SPF record lists the old IP address. Set up reverse DNS for
   the new IP address, and check outgoing port 25 (see [DNS and deliverability](dns.md)).

Lower the DNS records' TTL a day before the move, so the switch takes effect quickly.
Sending servers keep retrying for days, so mail sent during the switch arrives late
rather than getting lost. TLS certificates are issued again on the new server
automatically.

If the web address stays the same, nothing changes for the people using it: they stay
signed in, the installed app and its notifications keep working, and mail apps
reconnect once DNS points at the new server. If the web address changes, everyone signs
in at the new address, reinstalls the app, and turns notifications on again.
