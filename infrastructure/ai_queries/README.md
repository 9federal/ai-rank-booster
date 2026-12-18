# Stage 6 · Survey attempts

`build_attempts(questions, providers, repeats)` assigns IDs in question, provider,
then repeat order. There are at most 24 questions, 5 repeats, and 120 attempts.
The [worker](../api/runner.py) reserves the full count before dispatch.
Stage 7 keeps a separate result for every attempt, including failures.

An adapter passed to `run_attempt` receives only the current question text.
`normalize_answer(attempt, result)` accepts a manual observation or an adapter
result. Any supplied identity fields must match the scheduled attempt.
For manual observations include only cited sources. An optional `cited` flag
must be the JSON boolean `true`.

| Status | Evidence |
|---|---|
| `ok` | Original nonblank text and a list of cited HTTPS links with titles. |
| `error` | A short `error_code`. Some failures retain text for diagnosis. Exclude these from the visibility denominator. |
| `no_overview` | Google only. Text is null and citations are empty. A transport failure cannot produce this status. |

## Optional Olostep batches

The [GEO adapter](../integrations/olostep.py) supports two engines. Grok requires
a separate operator observation. The [GEO guide](https://docs.olostep.com/examples/geo)
lists the following parsers and costs per question.

| Provider | Parser | Estimated credits |
|---|---|---|
| `chatgpt_search` | `@olostep/chatgpt-results` | 5 |
| `google_ai_overviews` | `@olostep/google-ai-overview-results` | 3 |

1. Keep live requests disabled until the operator verifies **Free, no payment method, auto-refill off**. The [balance endpoint](https://docs.olostep.com/api-reference/billing/credits-info) confirms the plan, available credits and permission to use them. It cannot verify the absence of cards or auto-refill. Keep credentials outside the repository and public deployment.
2. Group `(attempt, question_text)` pairs by provider and repeat. Each group contains distinct questions. Separate batches avoid relying on duplicate URL handling. Six questions and two repeats across the two supported providers cost an estimated 96 credits in four batches. Independent, uncached engine responses are not guaranteed.
3. After atomic reservation, `submit` checks the balance and sends one batch with webhooks disabled. Save the batch ID. `SubmissionBlocked` means the POST never started, so the operator can still enter observations manually. For any other `ProviderPaused` the POST outcome may be unknown. Stop and inspect the provider dashboard. Never resubmit automatically.
4. `collect` takes the batch ID and **all** original pairs. It only issues GETs. A pending batch returns `None`. A completed batch calls `on_answer` for each result, so the callback must be idempotent. Repeat collection after a partial read with the same ID. [Processing can take 20–25 minutes](https://docs.olostep.com/features/batches). Interrupting a read does not cancel a submitted job. Both functions call `before_request` ahead of each HTTP request.

Results are matched by batch, parser, custom ID and original query. ChatGPT
must show evidence of a web search or it receives `search_unconfirmed`. Use
only inline references and explicitly cited drawer entries. Google uses
overview citations only. An explicit empty overview with empty blocks, empty
sources and organic results is treated as `no_overview`. Other empty or failed
responses are errors. Never count advertisements or organic results as citations.

## Offline verification

From the repository root, run
`python -m unittest infrastructure.ai_queries.test_queries infrastructure.integrations.test_olostep`.
These tests replace the HTTP transport and use synthetic responses. They do
not verify live parser output, current prices, country availability or entitlement.
