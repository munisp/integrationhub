# NAICOM returns simulator

A stand-in for NAICOM's statutory-returns e-filing API, so insurers on the dev platform (NextGen, the A&G demo) can file monthly and quarterly returns end to end without touching the real regulator. Its request shape comes from what nextgen-insr's `naicomReporting` router sends.

Nothing here is NAICOM's own API or branding. It is a test double for development only.

## What it does

- `POST /reports/{monthly-activity|quarterly-returns|annual-statistical|claims-notification|general}`
  - Needs the headers `X-API-Key`, `X-Institution-Code` and `X-Report-Version: 2.0`. The `institutionCode` in the body must match the key's institution.
  - Refuses a period that hasn't ended yet (422).
  - Filing the same period again makes a revision, with reference `…-R<n>`.
  - Raises queries on negative or inconsistent figures.
  - Returns 201 `{reference, acknowledgement, status, revision, queries}`.
- `GET /health` and `GET /metrics` (Prometheus).
- Test controls, behind `X-Admin-Token`:
  - `GET /__sim/submissions` and `GET /__sim/submissions/<ref>` read what was filed.
  - `POST /__sim/scenario` sets `unavailable`, `reject` or `slow`.

## Settings

| Variable | Meaning |
|---|---|
| `NAICOM_SIM_CLIENTS_FILE` | JSON list of `{apiKey, institutionCode, name}`, one per insurer. Default `/etc/naicom-sim/clients.json`. |
| `NAICOM_SIM_ADMIN_TOKEN` | Token for the `/__sim/*` controls. If it is unset, they are off. |
| `PORT` | Default 8080. |

Keys and the admin token live in a Kubernetes Secret, made by hand, and are never committed.

## Run and test

```sh
npm ci
npm test          # vitest, 9 tests
npm run build && node dist/server.js
```

## Deploy (newwave-dev)

`k8s/naicom-simulator.yaml` runs it in namespace `simulators` as `naicom-simulator` (image `localhost/naicom-simulator:n1`).

NextGen reaches it at `NAICOM_API_URL=http://naicom-simulator.simulators.svc.cluster.local`, with one key per tenant in `NAICOM_API_KEYS_JSON`.
