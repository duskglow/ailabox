# Neutron backend

The Neutron API server and command-line tool (`neutron`). See the
[project README](../README.md) and the documentation in [`docs/`](../docs/) for
installation and use.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy neutron
```

Tests need PostgreSQL. Set `NEUTRON_TEST_DATABASE_URL` to a database the tests may
wipe, or leave it unset to start a throwaway server through `pgserver` (installed with
the `dev` extra).
