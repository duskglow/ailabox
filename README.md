# Neutron

Self-hosted mail built for finding and organising things: hybrid full-text and
semantic search, saved views instead of folders, rules plus AI routing that learns
from you, unlimited domains and aliases, and a documented REST API. It runs on the
[Stalwart](https://stalw.art) mail server, so IMAP, SMTP and JMAP clients keep working.

> **Status: early development.** Not ready for daily use yet. See the
> [roadmap](docs/architecture.md#roadmap).

## Quick start

```bash
git clone https://github.com/duskglow/neutron.git
cd neutron/deploy
docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/deploy" -w /deploy \
  ghcr.io/duskglow/neutron-api setup
docker compose up -d
```

Then open the web host you chose and follow the setup screen. The full guide is in
[docs/install.md](docs/install.md).

## Repository

| Path | What |
|---|---|
| [`backend/`](backend/) | Python API server and `neutron` CLI (FastAPI, SQLAlchemy, Alembic) |
| [`web/`](web/) | Web app (React, TypeScript, Vite) |
| [`deploy/`](deploy/) | Docker Compose stack, Caddy and Stalwart configuration |
| [`docs/`](docs/) | Documentation site (MkDocs) |

## Documentation

- [Requirements](docs/requirements.md)
- [Install](docs/install.md)
- [DNS and deliverability](docs/dns.md)
- [Configuration reference](docs/configuration.md)
- [AI providers](docs/ai.md)
- [API](docs/api.md)
- [Architecture](docs/architecture.md)

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Contributors sign the
[Contributor License Agreement](CLA.md) once, and follow the
[code of conduct](CODE_OF_CONDUCT.md) and the [AI use policy](AI_POLICY.md). Please
report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## Licensing

Neutron is created and maintained by Russell Miller
([@duskglow](https://github.com/duskglow)) and is dual-licensed:

- **Open source:** the [GNU Affero General Public License v3.0 or later](LICENSE). You
  may use, modify and self-host Neutron freely. If you offer a modified version to
  users over a network, you must make your modified source available to them under the
  same license.
- **Commercial:** for uses where the AGPL's terms don't work for you, such as
  proprietary products or hosted services that can't publish their changes, a
  commercial license is available from the copyright holder.

See [NOTICE](NOTICE).
