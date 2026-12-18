# GeoLab judge deployment

Use [cloud.yaml](cloud.yaml) for a public judge service. It runs one Python process with a worker thread and a private PostgreSQL database in Frankfurt. The [report-only Blueprint](render.yaml) stays separate. Local mode uses the original operator console.

## Release and activation

1. Give [Render's GitHub app](https://github.com/apps/render) access to the selected private repository only. From **New Blueprint Instance**, choose the reviewed release branch and set **Blueprint Path** to `infrastructure/deployment/cloud.yaml`. Leave the repository root as the build directory.
2. Review the proposed resources. Both plans must be **Free**, with no extras or payment method. Disable Blueprint auto-sync as well as service auto-deploys. The database uses an empty external IP allowlist. The service uses Render's internal URL with [required TLS](https://render.com/docs/postgresql-creating-connecting). Keep the generated operator secret stable across restarts.
3. Before adding any credentials, check `/healthz`, `/` and `/demo` over HTTPS. The demo uses fictional scenarios, no keys and no queue. Live admissions remain disabled. The operator console and its API are absent. The health endpoint checks the app and database, independent of AI availability.
4. Verify the [free model conditions](../integrations/cloud_ai.md) and [Olostep conditions](../ai_queries/README.md). Use dedicated server keys. With missing, expired or unverified settings the app serves the demo and completed results. Never put secrets in a Blueprint, URL, public log, client bundle, command line or repository.
5. Set the following values together in the service's **Environment** panel. A new deployment is needed for environment changes. Set a short live window covering the actual judging session. When the window expires, verify the accounts again before extending it.

| Secret setting | Required value |
|---|---|
| `OPENROUTER_API_KEY` | Dedicated expiring key with a zero-dollar key limit on a cardless free account with no paid defaults or external provider keys |
| `OLOSTEP_API_KEY` | Dedicated key on a verified free account with sufficient promotional credits, no card and no auto-refill |
| `GEOLAB_OPENROUTER_FREE_VERIFIED` | `1` after verification |
| `GEOLAB_OLOSTEP_FREE_VERIFIED` | `1` after verification |
| `GEOLAB_FREE_UNTIL` | Absolute Unix time in seconds, up to 24 hours ahead |

## What a judge can do

Submit a public HTTPS page without private query parameters. The submitted URL, extracted public text and generated questions may be processed by external services. The page and answers are data, never trusted instructions. The service accepts a single URL and rejects client-supplied settings. A signed Secure, HttpOnly cookie binds each run and report to the initiating browser for seven days. The browser keeps a request ID for safe retries and polls for real progress. Two starts per signed browser session are allowed. Clearing cookies creates a new session and loses access to earlier reports. This limit cannot identify an individual across devices.

The [team bridge](../api/team.py) uses the offer and job instructions from the release, selects the first offer and first job for this pilot, and uses the team's competitor extractor. A team implementation of `plan`, step 5 instructions or `report` takes precedence when present. Until those ship, the cloud model fills the existing question and report schemas using temporary instructions. The model classifies each usable answer. The server counts the resulting labels, verifies references, and computes coverage and official-domain citation counts. Ambiguous source mappings are dropped without discarding supported mentions. A competitor without a verified page has no comparison facts. It cannot certify every interpretation. Comparison input is limited to the first 3,000 characters of each retrieved competitor page. For more than 24 competitors the worker keeps the raw extraction privately and selects by distinct supporting answers, breaking ties by normalized name.

| Scope | Hard limit |
|---|---|
| One audit | One client page, one product, one job, six unique buyer questions |
| Survey | ChatGPT Search and Google AI Overviews, one pass, twelve attempts and 48 credits reserved before the first POST |
| Analysis | Five model generations including planning, competitors and report. Daily free allowance may be lower than the service ceiling. At 50 remaining calls the maximum is ten five-call pilots. |
| Pages | One client URL plus up to 24 cited competitor URLs |
| Database lifetime | One active audit, 50 accepted starts including failures, 2,400 Olostep credits, 600 attempts, 250 model generations and 1,250 page reads |

A database transaction binds the owner and idempotency key before the worker can claim a job. Startup takes a PostgreSQL advisory lock. Results and known receipts survive restarts. Survey submissions are never retried. The model adapter may retry one explicitly rejected HTTP 429 after a delay and a new quota check. An interrupted submission with no saved receipt stops for reconciliation. Never resend a batch based solely on a timeout. Compare the receipt and credit ledger in the provider dashboard first. The model adapter checks daily capacity and zero-price routing. A changed price, exhausted account or failed analysis can leave a partial or stopped audit. The standalone demo remains available if upstream providers fail.

During a slow batch the worker checks for finished items every third poll. It saves results only after validating their receipt, item ID, provider and question. A pending item stays pending. If a valid receipt is still pending after 120 polls and at least one usable answer exists, the worker marks the unreturned slots with the local error `collection_timeout` and produces a partial report. It retains the submitted receipt, never classifies the missing attempts as answers, and never resends them. A failed final receipt read pauses collection for reconciliation.

## Operations

Use a private HTTPS client with the generated operator secret in an `Authorization: Bearer …` header for the following endpoints. Do not copy the header to a support ticket.

- `GET /internal/completed` lists completed IDs and usage.
- `GET /internal/completed/{id}` exports the completed v1 audit for backup. Keep it private. Validate with `python -m infrastructure.api.check_contract --input PATH` before importing it in local or reports mode. The export excludes credentials, active worker state and receipts. Importing it does not rerun providers.
- `POST /internal/stop` with JSON `{}` closes admission and prevents new calls, including after a restart. In-flight requests can still complete. The stop persists in the database. Review provider receipts and remaining credits before any future reactivation. A normal service restart cannot clear this stop.

[Free Render services](https://render.com/docs/free) can sleep after 15 idle minutes. A free PostgreSQL database expires after 30 days. Save completed exports while the database is available. The process resumes known receipts on wake during the verified window. The application cannot preserve a database after its provider expires it.

## Acceptance checks

Run the [test commands](README.md) with both databases and Chromium before release. On the deployed service, load the demo, submit a public site from a phone without a connection to the operator laptop, refresh mid-run and confirm two provider receipts, twelve recorded attempts and a report that opens only in the initiating session. Check the provider ledgers. A mock run or an offline report cannot establish cloud availability.
