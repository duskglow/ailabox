# Ailabox web app

The browser client for Ailabox: a React + TypeScript single-page app that talks only
to the Ailabox REST API (`/api/v1`).

## Development

```bash
npm install
npm run dev          # http://localhost:5173, proxies /api to http://localhost:8000
npm run build        # type-check and build to dist/
npm run lint
```

Start the API first (`ailabox serve` in `../backend`). Point the dev proxy elsewhere
with `AILABOX_API_URL=http://host:8000 npm run dev`.

## API types

`src/api/schema.d.ts` is generated from the backend's OpenAPI schema. After changing
the API, run:

```bash
npm run gen:api
```

CI fails if the checked-in schema is out of date.
