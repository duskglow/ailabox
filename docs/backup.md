# Backup and restore

Back up three things:

1. **Stalwart's database**: the mail, accounts and server settings.
2. **Stalwart's data volume** (`stalwart_data`): message bodies and attachments.
3. **Neutron's database**: views, rules, labels, suggestions and the search index.
   It can be rebuilt from the mail, but rebuilding embeddings is slow.

Also keep a copy of `.env`, `neutron.toml` and `stalwart/config.json`. They hold the
secrets.

## Example with the bundled database

```bash
docker compose exec -T db pg_dump -U postgres -Fc neutron  > neutron.dump
docker compose exec -T db pg_dump -U postgres -Fc stalwart > stalwart.dump
docker run --rm -v neutron_stalwart_data:/data -v "$PWD:/backup" alpine \
  tar czf /backup/stalwart-data.tgz -C /data .
```

Use a tool such as [restic](https://restic.net) to keep encrypted copies off the
server.

## Restore

Stop the stack, restore the volume and both databases (`pg_restore --clean`), then
start it again.
