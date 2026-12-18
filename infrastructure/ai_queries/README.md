# Stage 6 · Survey attempts

| Workflow | Who sends the questions | How results arrive |
|---|---|---|
| [Local operator](../deployment/README.md#optional-survey-adapters) | Enter observations manually or approve each Olostep batch or Grok API question. | The active audit screen checks submitted receipts. You can also choose **Collect**. |
| [Cloud judge](../deployment/cloud.md) | Starting an enabled audit authorizes six questions for ChatGPT Search and Google AI Overviews, once each. | The [worker](cloud.py) submits two batches and checks saved receipts. The browser reads progress and opens the private report. |
| [Research CLI](research.md) | Separate approval and pilot checks apply to reviewed question banks for depths 5–14. | The local registry saves results across batches and exports private research JSON. |

## Estimate the survey

The [planning bridge](../api/steps-3-6.md) accepts staged outputs or one
combined result with `company`, `offers`, `jobs`, `prompts` and an optional
`url`. Linked plans retain every source offer, job, prompt and type. Questions
that differ only in case, whitespace, Unicode compatibility forms or invisible
formatting share one survey question. The first spelling is sent verbatim.
Review the links on merged questions before dispatch.

In an authenticated in-app chat, **Grok Build** proposed a pure function for
deduplicating questions and estimating survey cost, along with edge cases.
GeoLab adapted it in [`estimate` in planning.py](../api/planning.py#L36)
using the scheduler's limits and the adapter's credit estimates. The
[browser test](../api/test_operator_survey.py) shows 12 wordings from two
jobs merging into six questions. With two services and two repeats, that
means 24 attempts and an estimated 96 Olostep credits. Computing the estimate
makes no provider request. Grok API usage has its own budget.

The [operator depth slider](../README.md#choose-an-audit-depth) starts with
an upper bound. After planning, `GET /api/audits/{audit_id}` returns
`survey_estimate` for the distinct questions. Attempts equal questions
multiplied by services and repeats. Credits assume every eligible batch is
submitted. Manual entry consumes no provider credits through GeoLab.

## Schedule and capture

For v1 audits, `build_attempts(questions, providers, repeats)` assigns IDs
in question, provider, then repeat order. The optional `depth` keyword
selects preset limits. Custom audits allow up to 24 questions, 5 repeats
and 120 attempts.
The [worker](../api/runner.py) reserves the full count before dispatch.
Stage 7 keeps a separate result for each completed attempt, including failures.

An adapter passed to `run_attempt` receives only the current question text.
`normalize_answer(attempt, result)` accepts a manual observation or an adapter
result. Any supplied identity fields must match the scheduled attempt.
For manual observations, copy the exact question into a fresh conversation.
Save the original answer and only its cited sources. An optional `cited`
flag must be the JSON boolean `true`.

| Status | Evidence |
|---|---|
| `ok` | Original nonblank text and a list of cited HTTPS links with titles. |
| `error` | A short `error_code`. Some failures retain text for diagnosis. Exclude these from the visibility denominator. |
| `no_overview` | Google only. Text is null and citations are empty. A transport failure cannot produce this status. |

## Optional Olostep batches

The [GEO adapter](../integrations/olostep.py) uses these estimates per
question for its two supported parsers. See the [GEO guide](https://docs.olostep.com/examples/geo)
and verify the account before enabling submissions.

| Provider | Parser | Estimated credits |
|---|---|---|
| `chatgpt_search` | `@olostep/chatgpt-results` | 5 |
| `google_ai_overviews` | `@olostep/google-ai-overview-results` | 3 |

1. Keep live requests disabled until the operator verifies **Free, no payment method, auto-refill off**. The [balance endpoint](https://docs.olostep.com/api-reference/billing/credits-info) confirms the plan, available credits and permission to use them. It cannot verify the absence of cards or auto-refill. Keep credentials out of Git, the browser and the report server.
2. Group `(attempt, question_text)` pairs by provider and repeat. Each group contains distinct questions. Separate batches avoid relying on duplicate URL handling. Six questions and two repeats across the two supported providers cost an estimated 96 credits in four batches. Independent, uncached engine responses are not guaranteed.
3. After atomic reservation, `submit` checks the balance and sends one batch with webhooks disabled. Save the batch ID. `SubmissionBlocked` means the POST never started, so the operator can still enter observations manually. For any other `ProviderPaused` the POST outcome may be unknown. Stop and inspect the provider dashboard. Never resubmit automatically.
4. `collect` takes the batch ID and **all** original pairs. It only issues GETs. A pending batch returns `None`. A completed batch calls `on_answer` for each result, so the callback must be idempotent. Repeat collection after a partial read with the same ID. [Processing can take 20–25 minutes](https://docs.olostep.com/features/batches). Interrupting a read does not cancel a submitted job. Both functions call `before_request` ahead of each HTTP request.

On the local console, **Estimate** shows the credit cost before you select
**Submit batch**. Entering a manual answer keeps that provider and repeat manual.
For a submitted batch, the console queues up to 20 automatic receipt checks
while the audit screen is active. The local `collect` route uses POST to
queue the check. The provider receives only reads during collection.
If automatic checks stop, use **Collect** for the saved receipt.

Results are matched by batch, parser, custom ID and original query. ChatGPT
must show evidence of a web search or it receives `search_unconfirmed`. Use
only inline references and explicitly cited drawer entries. Google uses
overview citations only. An explicit empty overview with empty blocks, empty
sources and organic results is treated as `no_overview`. Other empty or failed
responses are errors. Never count advertisements or organic results as citations.

## Optional Grok request

Use **Custom settings** and select Grok for a manual observation. If the
operator has separately enabled the [Grok API](../integrations/grok.md),
**Ask Grok API** opens a confirmation for one pending question. Selecting
**Send to Grok** dispatches only that attempt. Grok has no batch mode here.

The private audit records `grok_dispatches` by attempt ID. Treat `sending`
or `unknown` as a potentially billed call. Keep the slot locked and inspect
provider records. A received API answer has origin `grok_api`. Grok Build
access and offline tests do not establish live API entitlement.

## Offline verification

From the repository root, run the focused checks.

```sh
.venv/bin/python -m unittest infrastructure.ai_queries.test_queries \
  infrastructure.api.test_combined_plan infrastructure.api.test_batches \
  infrastructure.api.test_grok_dispatch infrastructure.integrations.test_grok \
  infrastructure.integrations.test_olostep infrastructure.ai_queries.test_cloud
```

These tests replace the HTTP transport and use synthetic responses. They do
not verify live parser output, current prices, country availability or entitlement.
