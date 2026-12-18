# Publish completed GeoLab reports on Render

The [Blueprint](./render.yaml) creates a Free web service and a Free PostgreSQL
database in Frankfurt. The [entry point](./render.py) accepts authenticated
imports, exports, publication and revocation. It never starts an audit worker.
Reader links expose only the selected snapshot. Keep the full audit and an
offline HTML report on the operator's computer.

## Before deployment

1. Check that the Render workspace has no payment method, paid overages or
   automatic upgrades. Confirm available build minutes, bandwidth, web service
   hours and a free database slot. Stay local if any condition is unclear.
   The [Free plan](https://render.com/docs/free) allows one active Free
   database per workspace, expires it after 30 days and offers no backups.
   Web services can take time to wake after 15 idle minutes.
2. Verify the chosen branch contains the reviewed public code and excludes
   credentials, local records and private reports. Use a new database dedicated
   to this service. Check for existing resources named `geolab-reports` or
   `geolab-reports-db` before applying the Blueprint.
3. Run the [offline tests](./test_render.py) from the repository root with
   `python -m unittest infrastructure.deployment.test_render`. They exercise
   startup and shutdown with a simulated server and validate the publishing
   flow against temporary SQLite storage. Set `GEOLAB_TEST_LOCAL_PG=1` to
   repeat with a temporary schema on the local `service=geolab` Unix socket.
   These tests cannot verify a Render account.

## Deploy after approval

1. In [Render Blueprints](https://render.com/docs/infrastructure-as-code),
   select the approved repository and branch. Set **Blueprint Path** to
   `infrastructure/deployment/render.yaml`. Keep the working directory at
   the repository root.
2. Review the proposed changes before applying them. Expect exactly two
   new Free resources, in the same region, with no paid additions. The
   [service configuration](https://render.com/docs/blueprint-spec) disables
   automatic deploys, generates an operator secret and blocks all external
   database addresses with `ipAllowList: []`. Set Blueprint **Auto Sync** to
   **No** separately to keep future infrastructure changes manual.
3. Leave the generated `GEOLAB_OPERATOR_SECRET` and internal `DATABASE_URL`
   in Render. The service uses [Render's HTTPS URL and port](https://render.com/docs/environment-variables).
   It accepts only the assigned `onrender.com` origin and a private database
   hostname. The startup code adds [`sslmode=require`](https://render.com/docs/postgresql-creating-connecting)
   to prevent plaintext fallback on the internal network. Keep all model
   credentials and local audit settings off this service.
4. Confirm `GET /healthz` returns HTTP 200 and `{"status":"ready"}`. This
   checks PostgreSQL. [Rolling deployments](https://render.com/docs/deploys)
   can overlap briefly because neither instance acquires the audit worker lock.
   Sign in again after a restart.

## Check a shared report

Sign in at the generated HTTPS origin with the operator secret. Import a
completed v1 audit from a trusted source. The full file, including private
page text and answers, goes to the server. Review the report and publish only
the selected evidence. Check the link in a signed-out window. The link
expires after one hour by default. Revoke the test link and confirm it returns
404. Link revocation leaves the private import in the database.
