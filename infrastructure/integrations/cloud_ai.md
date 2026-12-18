# Cloud analysis on the OpenRouter free tier

The [worker adapter](./cloud_ai.py) performs internal analysis using
[`z-ai/glm-5.3:free`](https://openrouter.ai/api/v1/models/z-ai/glm-5.3:free/endpoints).
It receives trusted stage instructions separately from the input JSON.
It never runs a local command, calls tools, or answers buyer survey questions.

## Before enabling the worker

Use a dedicated free account with no purchased credits, payment method,
auto top-up, invoicing, or external provider keys (BYOK). Use a standard
[API key](https://openrouter.ai/docs/api_reference/authentication). Disable
prompt logging and all default plugins. Verify the workspace has no forced
plugin settings, since [workspace policy](https://openrouter.ai/docs/guides/features/plugins)
can override request settings. The adapter cannot verify those settings.
Leave analysis disabled whenever the checks are uncertain.

Submit only data approved for sharing with OpenRouter and Decart.
[Decart](https://openrouter.ai/provider/decart) is restricted to zero data retention for this route.
Its public endpoints currently exclude training on requests made with
OpenRouter credentials. [Provider filtering](https://openrouter.ai/docs/guides/routing/provider-selection)
restricts requests to Decart with `data_collection=deny`. The separate `zdr` filter requires a [zero data retention endpoint](https://openrouter.ai/api/v1/endpoints/zdr). This does not establish EU data residency.

| Worker environment | Value |
|---|---|
| `OPENROUTER_API_KEY` | Server secret. Keep it out of Git, logs, exports and browser storage. |
| `GEOLAB_OPENROUTER_FREE_VERIFIED` | Set to `1` after the checks above. |
| `GEOLAB_FREE_UNTIL` | Unix expiry in seconds, up to 24 hours ahead. |

Pass the key, `model=cloud_ai.MODEL`, verification boolean, integer expiry and
`halted=services.halted.is_set` to `cloud_ai.create_generator`. Invalid
configuration raises `ValueError` without network access. The worker rechecks
expiry and the emergency stop before each HTTPS request.

## Quota and failure handling

Call `generate.check_allowance()` before scheduling a new survey. It checks for
five available generations by default and returns the remaining count.
[Key metadata](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key)
must confirm a free account, a standard key, zero cumulative spend and zero
BYOK usage. The three daily request counters must agree. Each
`generate(task, payload)` repeats this check for one request before it sends
data. The check cannot reserve remote capacity or guarantee the model is online.

OpenRouter currently [lists](https://openrouter.ai/docs/api_reference/limits)
20 requests per minute and 50 per UTC day for an account with no purchased
credits. Quota is shared. The worker's own analysis limit still applies.

Each [Chat Completions](https://openrouter.ai/docs/api_reference/overview)
request uses a fixed free model, zero price limits for input, output and the
request itself, and no fallback providers. The adapter requests
[JSON mode](https://openrouter.ai/docs/api_reference/parameters) with strict
schemas for jobs, six prompts for a single job, competitor mentions and the
report. Each mention must reference a supplied answer ID and include a source
index or `null`. The output limit is 4,096 tokens for planning or 8,192 for
answer analysis. Temperature zero and a fixed seed reduce variation.
Outputs can still vary. It accepts a single complete JSON object from the
requested model only when the response reports zero cost. Stage validators
still check the object's fields and supporting evidence.

The request body is capped at 160,000 bytes. Quota checks use an 8-second
timeout and 64,000-byte response limit. Generation uses a 240-second timeout,
a 512,000-byte response limit and a 256,000-byte limit for the answer itself.
Unavailable quota, network errors, refusals, malformed output and unexpected
costs raise `AnalysisUnavailable`. The adapter never follows redirects.

Only an explicit HTTP 429 on a generation POST permits a single retry of the
same request. The worker waits at least 15 seconds, honors a numeric
`Retry-After` up to 30 seconds and waits 30 seconds if the header is absent.
A longer or unrecognized delay stops the run. The worker checks free quota,
expiry and the emergency stop again before resending. A second 429, a failed
quota GET or a timeout stops the run. A timed-out POST may have consumed
quota. Review the provider activity before
resuming. A cost check after generation can detect a discrepancy but cannot
reverse a charge.

Run `python -m unittest infrastructure.integrations.test_cloud_ai` offline.
