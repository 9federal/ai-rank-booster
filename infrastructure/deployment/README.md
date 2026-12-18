# Operation and recovery

## Local profiles

Start in the [repository root](../../) with `.venv/bin/python -m infrastructure.deployment`.
One Waitress process runs the HTTP API and a single worker. SQLite uses a
file lock. PostgreSQL uses a session advisory lock. Stop the old process
before starting another one on the same database. Check `GET /healthz` for
a ready worker and database.

| Environment variable | Default | Effect |
|---|---|---|
| `PORT` | `8766` | Local host is fixed to `127.0.0.1`. |
| `GEOLAB_DSN` | `runs/geolab.sqlite` | Local file or PostgreSQL DSN, e.g. `service=geolab`. |
| `GEOLAB_OPERATOR_SECRET` | Generated locally | Use a random secret of at least 24 characters. |
| `GEOLAB_FETCH` | Off | `1` permits public HTTPS page reads on the operator's machine. |
| `GEOLAB_BUSINESS_MODULE` | Unset | Local Python import path under `business_logic` with the three callbacks. |
| `GEOLAB_PAGE_LIMIT` | 60 | Maximum page reads, including failures. |
| `GEOLAB_ATTEMPT_LIMIT` | 120 | Maximum scheduled survey slots, including manual capture. |
| `GEOLAB_CODEX_CALLS` | 0 | Maximum internal generations. Requires a local business module and a Codex CLI reporting ChatGPT login. |
| `GEOLAB_OLOSTEP_CREDITS` | 0 | Separate estimated batch budget. See the approval conditions below. |

Limits are **cumulative per database**, including across restarts. A new
database has separate counters. The console displays reservations. Fixture
runs, imports and report reads leave the ledger untouched. Local page reads
allow HTTPS on port 443, check DNS and pin a public destination at each hop.
They allow three redirects, 2 MiB response data and 12 seconds per page.
JavaScript-only content may be unavailable.

Codex CLI runs in a temporary directory, uses the signed-in account and
receives the selected input remotely. This consumes account quota. Keep
analysis off for a fully offline run. Never send secrets in prompts.
The application passes no API key fallback.

### Optional survey adapter

The console defaults to manual evidence. The [Olostep adapter](../ai_queries/)
is API-only. Verify the account is free, cardless and has auto-refill disabled
before considering any submission. Without verification, keep the budget at
zero. An application counter cannot guarantee a provider's billing policy.

The local process additionally requires an externally supplied
`OLOSTEP_API_KEY`, `GEOLAB_OLOSTEP_FREE_VERIFIED=1` and a UTC Unix timestamp
in `GEOLAB_OLOSTEP_UNTIL` no more than two hours in the future. A positive
budget enables explicit submission until that time. The adapter checks the
reported plan, usage permission and credit balance before each batch. To
collect known receipts after restarting, keep the budget at zero and use
`GEOLAB_OLOSTEP_READ_ONLY=1` with the key. No automatic polling occurs.

## API quick reference

All writes use JSON, the exact `Origin` and, after login, the session's
`X-CSRF-Token`. Send `POST /api/login` with `{"secret":"…"}`. The response
contains `csrf`. On loopback, send the returned `token` as a Bearer token.
HTTPS uses a Secure, HttpOnly, SameSite=Strict cookie. Sessions expire after
four hours or a restart. Read `GET /api/session` for current usage and limits.

| Route | Request or result |
|---|---|
| `POST /api/start` | `{"url":"https://kursraum.example/workshop"}` runs the fixture. A real URL uses manual mode. Optional `config` contains `providers` and `repeats`. |
| `POST /api/import` | `{"audit": ...}` with validated v1 `done` or `partial` data. Limit 8 MiB including wrapper. Other writes allow 512 KiB. |
| `GET /api/audits` | Recent runs. Let `A` below mean `/api/audits/{audit_id}`. |
| `GET A` | Full private record, progress, pause reason and `can_resume`. |
| `POST A/inputs/{plan,competitors,report}` | `{"data": ...}` for the currently awaited handoff. |
| `POST A/answers/{attempt_id}` | For example `{"status":"ok","text":"Original response","sources":[]}`, `{"status":"error","error_code":"timeout"}` or Google-only `{"status":"no_overview"}`. |
| `POST A/batches/{provider}/{repeat}/{operation}` | `estimate` with `{}`, then `submit` with the exact returned integer in `credits`. Explicit `collect` with `{}` reads a saved receipt. |
| `POST A/stop`, `POST A/resume` | `{}` pauses a run or resumes manually at a safe checkpoint. |
| `POST /api/live/stop` | `{}` blocks new live calls for the process and freezes queued live work. Already dispatched jobs may complete. |
| `POST A/export`, `POST A/publish` | `{"answer_ids":["a2","a3"]}` returns standalone HTML in `html` or an expiring URL. Publishing accepts optional `ttl` seconds, default 3600, maximum 86400. |
| `GET /r/{share_id}` | Public, frozen report. No API session required. |
| `POST /api/shares/{share_id}/revoke`, `POST A/unpublish` | `{}` revokes one link or all links for the run. |
| `POST /api/logout` | `{}` invalidates the session. |

Send a fresh `Idempotency-Key` on start and import. Reuse it for a transport
retry of the same request. Conflicting reuse returns 409. Every attempt is
immutable. Public reports include aggregate metrics and comparisons, only
the selected evidence, and actions supported entirely by that evidence.
Review all public text, including comparisons, before sharing.

## Recovery

- A pause with `awaiting_*` accepts the missing input. The final observation
  atomically schedules the next stage. A failed product page or zero usable
  responses ends the run. Missing competitor data or failed observations
  yield a partial report when usable evidence remains.
- A restart freezes unfinished live jobs. If `can_resume` is true, manual
  recovery reuses saved results, clears pending dispatch commands and bypasses
  automated analysis. Remaining public pages may still need fetching. Check
  the remaining budget first. Increasing a ceiling is an explicit decision.
- When preflight proves no batch POST occurred, the local reservation is
  released. An uncertain submission keeps its reservation and blocks replay.
  Check the provider's records before further action. A stop cannot undo a
  request already sent. Preserve private exports before discarding a database.

## Public report deployment

The safe default is an offline HTML handoff. For an optional public instance,
first confirm a free workspace without a payment method, overages or auto-upgrades.
Use a single free web service and private free PostgreSQL in the same region.
Disable external database access and auto-deploy. If these conditions cannot
be met, stay local. Keep a private local export.

Build with `python -m pip install -r infrastructure/deployment/requirements.txt`.
Start with `python -m infrastructure.deployment`. Configure `GEOLAB_PUBLIC=1`,
an exact HTTPS `GEOLAB_ORIGIN` without trailing slash, a generated
`GEOLAB_OPERATOR_SECRET`, and the internal PostgreSQL `DATABASE_URL` with
`sslmode=require` or stronger. The TLS proxy must preserve the Host header.
Use the platform's `PORT`. This profile refuses live fetch, business modules,
Codex and Olostep. Import a completed JSON audit as operator, inspect it and
publish just the chosen snapshot. Keep secrets and raw files off Git.

## Verification

```sh
.venv/bin/python -m unittest discover -s infrastructure -t . -q
.venv/bin/python -m infrastructure.api.check_contract --example |
  .venv/bin/python -m infrastructure.api.check_contract --input -
```

Optional `GEOLAB_TEST_LOCAL_PG=1` uses temporary schemas on the local
`service=geolab` Unix socket. Optional `GEOLAB_TEST_UI=1` requires Playwright
and Chromium. Set `GEOLAB_CHROMIUM_PATH` to use an existing executable.
Provider tests use synthetic responses and a simulated delayed receipt.

## English walkthrough

On a local server, `GET /demo` runs both fictional scenarios in separate
in-memory stores. It does not read the operator database or accept inputs.
The public server returns 404 for this route. After changing sample data,
the demo template or its CSS, regenerate the offline copy from the repository root.

```sh
.venv/bin/python -m infrastructure.deployment.demo > infrastructure/demo.html
.venv/bin/python -m unittest infrastructure.deployment.test_demo
```
