# Upgrading

```bash
cd neutron/deploy
docker compose pull
docker compose up -d
```

Database migrations run automatically when the API starts. To run them yourself
instead, set `database.auto_migrate = false` and run `docker compose run --rm api migrate`.

Read the [changelog](https://github.com/duskglow/neutron/blob/main/CHANGELOG.md) before
upgrading across a minor version. Back up first.

Stalwart's version is pinned by `STALWART_VERSION` in `.env`. Upgrade it separately,
following Stalwart's upgrade notes.
