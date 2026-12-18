# Operation and recovery

## Choose a service

The [entry point](__main__.py) reads `GEOLAB_MODE`. Keep separate databases
and environment settings for these services.

| Mode | Who uses it | What runs |
|---|---|---|
| `local` (default) | Signed-in operator on loopback | Console, one worker, fictional examples and optional live integrations. |
| [`reports`](render.md) | Operator and people with a published link | Import, inspect, export, publish or revoke completed reports. No worker, provider credentials or demo. |
| [`cloud`](cloud.md) | Judges visiting the site | Session-bound URL submission, progress, private report and fictional demo. A worker handles approved live audits. There is no operator console. |

The local [research CLI](../ai_queries/research.md) runs separately. The
environment variables and operator routes below describe the local console.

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
| `GEOLAB_BUSINESS_MODULE` | Unset | Import path under `business_logic` with at least one callable among `plan`, `competitors` and `report`. Missing stages pause for JSON. |
| `GEOLAB_PAGE_LIMIT` | 60 | Maximum page reads, including failures. |
| `GEOLAB_ATTEMPT_LIMIT` | 120 | Maximum scheduled survey slots, including manual capture. |
| `GEOLAB_CODEX_CALLS` | 0 | Maximum internal generations. Requires a local business module or planning skills and a Codex CLI reporting ChatGPT login. |
| `GEOLAB_PLANNING_SKILLS` | Off | `3-4` runs offers and jobs with at least two budgeted Codex calls. `1` also runs prompts and requires at least three. Neither can coexist with a `plan` callback. |
| `GEOLAB_OLOSTEP_CREDITS` | 0 | Separate estimated batch budget, at most 1,000. See the approval conditions below. |
| `GEOLAB_OLOSTEP_READ_ONLY` | Off | `1` with a server key and a zero credit budget allows retrieval by saved receipt. |
| `GEOLAB_GROK_CALLS` | 0 | Separate Grok request ceiling, at most 120. Every request needs confirmation. |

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

### Optional survey adapters

The console defaults to manual evidence. For [Olostep batches](../ai_queries/README.md#optional-olostep-batches),
verify the account is free, cardless and has auto-refill disabled
before considering any submission. Without verification, keep the budget at
zero. An application counter cannot guarantee a provider's billing policy.

The local process additionally requires an externally supplied
`OLOSTEP_API_KEY`, `GEOLAB_OLOSTEP_FREE_VERIFIED=1` and a UTC Unix timestamp
in `GEOLAB_OLOSTEP_UNTIL` no more than two hours in the future. A positive
budget enables explicit submission until that time. The adapter checks the
reported plan, usage permission and credit balance before each batch. To
collect known receipts after restarting, keep the budget at zero and use
`GEOLAB_OLOSTEP_READ_ONLY=1` with the key.

Choose **Estimate** and confirm **Submit batch** for each provider and repeat.
While that audit is visible, the console can check each submitted receipt up
to 20 times. It waits longer between checks, up to 90 seconds, and pauses
while the tab is hidden or a dialog is open. Use **Collect** for another read.
The [cloud worker](cloud.md) handles its own submissions and receipt checks
after a judge starts an audit.

For Grok, use **Custom settings** and enter observations manually. To enable
the optional **Ask Grok API** action, first complete the [Grok billing checks](../integrations/grok.md).
The local server requires `XAI_API_KEY`, a positive `GEOLAB_GROK_CALLS`,
`GEOLAB_GROK_FREE_VERIFIED=1` and `GEOLAB_GROK_UNTIL` as a Unix timestamp
within the next two hours. **Send to Grok** authorizes one frozen question.
Grok Build access alone establishes no API allowance.

## API quick reference

All writes use JSON, the exact `Origin` and, after login, the session's
`X-CSRF-Token`. Send `POST /api/login` with `{"secret":"…"}`. The response
contains `csrf`. On loopback, send the returned `token` as a Bearer token.
HTTPS uses a Secure, HttpOnly, SameSite=Strict cookie. Sessions expire after
four hours or a restart. `GET /api/session` includes usage, limits and
capabilities. `olostep_enabled` allows submission, `olostep_read_only`
allows retrieval and `grok_enabled` controls single-question dispatch.
Check the remaining budget as well. `business_enabled` indicates a callable
`plan`, so a module providing only step 8 can leave it false.

| Route | Request or result |
|---|---|
| `POST /api/start` | `{"url":"https://kursraum.example/workshop"}` runs the fixture. A real URL uses manual mode. Optional `config` accepts `providers`, `repeats` and a matching preset `depth`. |
| `POST /api/import` | `{"audit": ...}` with validated v1 `done` or `partial` data. Limit 8 MiB including wrapper. Other writes allow 512 KiB. |
| `GET /api/audits` | Recent runs. Let `A` below mean `/api/audits/{audit_id}`. |
| `GET A` | Full private record, progress, `attempt_log`, pause reason and `can_resume`. Once a plan exists, `survey_estimate` gives unique `questions`, `attempts` and estimated Olostep `credits`. |
| `GET A/planning-input` | JSON input for the pending planning step, without internal IDs or unrelated audit data. |
| `GET A/handoff` | While `awaiting_competitors`, returns `audit_id`, `plan` and `answers` with aliases copied into `plan.offer` for linked plans. While `awaiting_report`, returns the stored plan and answers with `audit_id`, `competitors` and `pages`. Otherwise 409. |
| `POST A/inputs/{offers,jobs,prompts}` | `{"run_id":"<audit_id>","data": ...}` for the next step only. |
| `POST A/review-jobs` | While waiting for prompts, return to the saved jobs for manual revision. Available only before scheduling. |
| `POST A/inputs/offer` | Select one `{"offer_id":"o2"}` while paused at `awaiting_offer`. The stored page is reused. |
| `POST A/inputs/{plan,competitors,report}` | `{"data": ...}` for the currently awaited handoff. |
| `POST A/answers/{attempt_id}` | For example `{"status":"ok","text":"Original response","sources":[]}`, `{"status":"error","error_code":"timeout"}` or Google-only `{"status":"no_overview"}`. |
| `POST A/batches/{provider}/{repeat}/{operation}` | `estimate` with `{}`, then `submit` with the exact returned integer in `credits`. Explicit `collect` with `{}` reads a saved receipt. |
| `POST A/grok/{attempt_id}` | `{}` queues one pending Grok attempt when enabled. Inspect `grok_dispatches` on the private audit before taking any further action. |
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

For [depths 1–4](../README.md#choose-an-audit-depth), supply both
`chatgpt_search` and `google_ai_overviews` and the matching repeat count.
For example, `{"depth":1,"providers":["chatgpt_search","google_ai_overviews"],"repeats":1}`
is a valid `config`. Omit `depth` for custom settings. The demo and research
estimates are console choices outside the API's integer depth range.

## Planning checkpoints

| Pending state | Download | Submit in `data` |
|---|---|---|
| `awaiting_plan` | `url`, `page_text` | Step 3 output with `url`, `company`, `offers` to `inputs/offers`. Alternatively submit a combined result or complete v1 plan to `inputs/plan`. |
| `awaiting_jobs` | Stored step 3 output | Step 4 output with only `jobs` to `inputs/jobs`. |
| `awaiting_prompts` | `company`, `offers`, `jobs` from this audit | Step 5 output with only `prompts` to `inputs/prompts`. |

The [combined result](../api/steps-3-6.md) contains `company`, `offers`,
`jobs` and `prompts` together. The URL defaults to the current audit's URL
and must match it if present. Send the original fields without adding the
legacy `offer` or `questions`. The [two-offer test](../api/test_combined_plan.py)
checks that staged and combined inputs produce the same survey.

Each step 5 item carries `prompt_id`, `offer_id`, `job_id`, `type` (also
accepted as `prompt_type`) and `text`. The type names come from the supplied data.
Every job requires six distinct types and texts. Job IDs are unique in a run
and each offer may have at most three jobs. The plan supports up to 48 jobs.
Question matching ignores case, compatibility forms, invisible formatting and
whitespace differences. The first spelling is used verbatim for dispatch.
The limit is 24 distinct questions and 120 attempts per run, checked before
the separate database-wide reservation. Three providers and two repeats
allow up to 20 distinct questions. In **Review buyer jobs**, keep the IDs of
unchanged jobs and assign a fresh `job_id` to a changed job or offer.
Depth limits apply to the total jobs across all offers.

If a linked plan exceeds the remaining survey budget before any reservation
or dispatch, GeoLab sets `planning_error` to `quota_survey`. Staged plans
return to `awaiting_prompts`, where you can review the jobs. Combined plans
return to `awaiting_plan`. Reduce the scope and resubmit. Prior page reads
and generations still count. A legacy single-offer plan stays paused with
its original data.

Failed manual checks return HTTP 422 with an `error` code, for example
`{"error":"missing_language"}`. Other codes include `no_offers`, `missing_brand`,
`quote_mismatch`, `no_jobs`, `no_prompts`, `offer_job_mismatch`,
`invalid_prompt_types`, `job_id_reused`, `depth_exceeded`, `too_many_questions`
and `too_many_attempts`.
The audit stays at the same checkpoint. Incorrect run or checkpoint returns
409. A failed check on a planning skill's output leaves `planning_error`
and switches to manual input. No automatic repeat occurs.

For recognized local venues, the question must mention the matching city.
If the company lists several places, exactly one must be supported by that
offer's quotes. Unresolved location returns `ambiguous_geography`. Locality
detection uses German, English and Russian keywords. City matching does
not translate names. `feature_combination_review` indicates two or more
matching amounts with units or long phrases distinctive among the supplied
offers. This heuristic cannot determine uniqueness on the entire market.

Before enabling automatic planning, check for trusted `SKILL.md` files
under `business_logic/offer_identification` and `business_logic/jtbd_analysis`.
With `GEOLAB_PLANNING_SKILLS=3-4`, supply prompts manually. The full setting
`1` also needs `business_logic/prompt_generation/SKILL.md`. A missing or
empty required instruction prevents startup. Budget separate calls for
callbacks that use `generate`, such as the team's competitor extractor.
The local operator still controls survey submission.

At step 8 use **Download handoff JSON** to share the private analysis input.
Exclude the client and its aliases from the competitor list. At the report
checkpoint the same button includes the retrieved competitor pages.

The private attempt log uses `run_id` equal to the local `audit_id`, the
representative `prompt_id`, target service in `model`, repeat, exact text,
status and dispatch state. The provider's internal model version is unknown.
Manual, simulated and imported results are marked separately. Old records
without a captured question use the plan as fallback. Public report examples
use selected attempts with the usual private-data redaction.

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

Use the [report-only Render guide](render.md) for completed v1 imports.
Its [Blueprint](render.yaml) starts `python -m infrastructure.deployment.render`
directly. The shared entry point selects the same server with
`GEOLAB_MODE=reports`. Both require `GEOLAB_PUBLIC=1` and Render's HTTPS
origin and private PostgreSQL settings. Check the hosting and billing
conditions in the guide first. Keep a private local export and review the
selected snapshot before publication.

For URL submissions, use the separate [judge deployment](cloud.md).
Keep operator credentials, local records and raw JSON exports out of Git.

On older installations, `GEOLAB_PUBLIC=1` with the default entry point
and no `GEOLAB_MODE` still starts a worker. That path requires a fixed
HTTPS `GEOLAB_ORIGIN`, `GEOLAB_OPERATOR_SECRET`, a private PostgreSQL
`DATABASE_URL` with TLS and a proxy that preserves the Host header.
Select `reports` explicitly when you need the restricted report routes.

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

On a local or judge server, `GET /demo` runs both fictional scenarios in separate
in-memory stores. It does not read the operator database or accept inputs.
The report server returns 404 for this route. After changing sample data,
the demo template or its CSS, regenerate the offline copy from the repository root.

```sh
.venv/bin/python -m infrastructure.deployment.demo > infrastructure/demo.html
.venv/bin/python -m unittest infrastructure.deployment.test_demo
```
