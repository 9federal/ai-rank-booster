# Grok API survey

The [Grok adapter](./grok.py) sends one frozen buyer question to the
[Responses API](https://docs.grok.com/developers/rest-api-reference/inference/responses)
using `grok-4.7` and [web search](https://docs.grok.com/developers/tools/web-search).
It sends no offer, analysis instructions or chat history. It sets `store=false`,
requests at most two tool turns and limits visible output to 2,048 tokens.
[Tool turns and token counts](https://docs.grok.com/developers/tools/tool-usage-details)
cannot guarantee a fixed cost per question.

## Local activation

Keep calls disabled until the operator verifies an active API promotion covering
the model and web search on the correct team. Check [API billing](https://docs.grok.com/console/billing)
for a zero invoiced limit, no payment method, monthly invoicing off and auto
top-up off. Grok Build access alone does not establish API credit. GeoLab
relies on the operator for these checks and cannot verify billing itself.

| Local variable | Purpose |
|---|---|
| `XAI_API_KEY` | Server credential. Keep it outside Git, public hosting and browser storage. |
| `GEOLAB_GROK_CALLS` | Cumulative request ceiling for this database. Defaults to zero. |
| `GEOLAB_GROK_FREE_VERIFIED=1` | Operator confirmation of the billing checks. |
| `GEOLAB_GROK_UNTIL` | Unix expiry in seconds, within two hours. |

Use the authenticated console to dispatch a pending Grok attempt. The
corresponding API request is `POST /api/audits/{audit_id}/grok/{attempt_id}`
with JSON `{}`. A preflight block means no POST reached Grok. A timeout,
connection failure or invalid response may follow a billed request. Inspect
the provider records and keep the attempt locked against replay.

Only a completed search with usable text counts. A response without confirmed
search retains its text under `search_unconfirmed`. GeoLab checks
[inline citations](https://docs.grok.com/developers/tools/citations) against
the exact answer text, keeps valid HTTPS sources once and excludes pages
merely encountered during research.

Run `python -m unittest infrastructure.integrations.test_grok` offline.
