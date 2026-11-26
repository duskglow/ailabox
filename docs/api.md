# API

Neutron's REST API lives under `/api/v1`. A running server serves:

- the OpenAPI schema at `/api/openapi.json`,
- interactive docs at `/api/docs`.

## Authentication

**Scripts** use an API token, created under **Security → API tokens**:

```bash
curl -H "Authorization: Bearer ntn_..." https://mail.example.com/api/v1/auth/me
```

Tokens can't manage tokens, change the password or change two-factor settings. Those
actions need an interactive login.

**Browsers** use the `neutron_session` cookie set by `POST /api/v1/auth/login`. Every
request other than GET, HEAD or OPTIONS must send the `X-CSRF-Token` header, with
the value of the `neutron_csrf` cookie.

## Errors

Errors use HTTP status codes and a JSON body with a `detail` field. A login that needs
a two-factor code returns `401` with `"detail": "totp_required"`.

## Versioning

Breaking changes go into a new prefix (`/api/v2`). Additive changes, such as new fields
or endpoints, can arrive in any release.
