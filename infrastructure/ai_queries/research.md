# Research surveys for modes 5–14

Use the [local CLI](research.py) for a reviewed question bank covering one offer, country and language. This workflow covers steps 6 and 7. It leaves question generation and interpretation to the business module. The browser's v1 audits retain their original provider and volume limits.

## Try a full run offline

From the repository root, use the [project environment](../README.md#first-run). These commands use fictional data and no credentials. Each survey needs a unique ID. The example stops after one batch, then resumes from disk.

```sh
.venv/bin/python -m infrastructure.ai_queries.research simulate rehearsal --mode 14 --limit 1
.venv/bin/python -m infrastructure.ai_queries.research simulate rehearsal
.venv/bin/python -m infrastructure.ai_queries.research status rehearsal --details
.venv/bin/python -m infrastructure.ai_queries.research export rehearsal runs/rehearsal.json
```

Expect 14,688 fictional outcomes in 153 storage parts, 168 batches and zero spent credits. A simulation stays offline permanently. Use `--input runs/bank.json` with the first command to rehearse with reviewed questions.

The private registry defaults to `runs/research.sqlite`. Keep one registry for all surveys sharing an account. A different path goes before the command, as in `research --db runs/study.sqlite status rehearsal`. Keep backups private. Starting another database loses the protection of existing receipts and commitments.

## Prepare a bank

The [input schema](research_plan.py) takes the selected v1 `offer` and one to three `jobs`. Include any known aliases in `offer.aliases`. Record a local page snapshot ID, the sampling seed, the vocabulary version and each wording's origin before collection. Have the stage 5 owner review all supplier names, clues, buyer situations and language before setting `approved_blind`. Automated checks can only screen known names, domains and supplied product facts.

This excerpt illustrates a single row. A complete bank must include the pilot and main questions.

```json
{
  "approved_blind": true,
  "country": "AT",
  "language": "en",
  "snapshot_id": "page_001",
  "vocabulary_version": "v1",
  "seed": 42,
  "offer_id": "o1",
  "offer": {
    "brand": "PaperField",
    "url": "https://paperfield.example/",
    "product": "PaperField Starter",
    "market": "Austria",
    "audience": "Small teams",
    "features": []
  },
  "jobs": [
    {"id": "j1", "situation": "A shared inbox", "goal": "Track tasks", "criteria": ["Low setup time"]}
  ],
  "questions": [
    {
      "id": "q1",
      "job_id": "j1",
      "type": "selection",
      "text": "Which task tracker could a two-person team set up today?",
      "situation_id": "s1",
      "phase": "main",
      "variant": "A",
      "origin": "independent"
    }
  ]
}
```

- Supply six type names, four distinct `pilot` situations per type and at least one `main` situation per type. Each situation has one primary wording A. For up to a quarter of main situations per type, supply a B with the same situation, job and type. Each wording needs a unique ID.
- Mode 5 allows 16 primary situations per type. Add 16 per type for each step up to mode 14. The planner preserves the first verbatim text after Unicode, case and whitespace comparison, records duplicate links and rejects overlap between pilot and main. Review any orphaned B or imbalanced set after merging. Counts reflect the actual bank.
- Each wording goes to each service twice in separate waves. The planner shuffles the service order of questions with the saved seed. The first main block reviews up to 16 primary situations per type. Subsequent blocks mix A and B. Each storage part holds up to eight wordings or 96 attempts. A network batch spans storage parts but has one provider, one wave and at most 96 questions.

| Mode | Main A + B | Attempts including pilot | Survey credits | Allocation including headroom |
|---|---:|---:|---:|---:|
| 5 | 96 + 24 | 1,728 | 5,760 | 10,000 |
| 7 | 288 + 72 | 4,608 | 15,360 | 20,000 |
| 10 | 576 + 144 | 8,928 | 29,760 | 40,000 |
| 14 | 960 + 240 | 14,688 | 48,960 | 60,000 |

```sh
.venv/bin/python -m infrastructure.ai_queries.research plan study --mode 14 --input runs/bank.json
.venv/bin/python -m infrastructure.ai_queries.research status study --details
```

Planning and status checks stay offline. The [research adapter](../integrations/research_olostep.py) uses the [documented GEO parsers and estimates](https://docs.olostep.com/examples/geo) for `chatgpt_search`, `google_ai_overviews`, `perplexity`, `gemini`, `google_ai_mode` and `microsoft_copilot`. Only the verbatim question, an opaque custom ID, parser and country go into the provider batch. The language is recorded locally and depends on the submitted wording.

## Check time and promotional credits

Before any submission, confirm the Free plan, absence of payment methods, auto-refill, postpaid billing and upgrades, and coverage for the selected country on all six parsers. Record the results locally in `runs/approval.json`. The safe defaults below block dispatch. Use Unix timestamps in seconds for the actual verification expiry (at most two hours ahead), promotional lot expiry and completion deadline. Set the credit cap to the approved allocation. Include other users' outstanding work, v1 calls and future commitments outside this registry when estimating available capacity.

```json
{
  "free_no_billing": false,
  "countries_verified": false,
  "verified_until": 0,
  "promo_expiry": 0,
  "deadline": 0,
  "credit_cap": 60000,
  "other_commitments": 0,
  "other_outstanding": 0,
  "items_per_minute": 20,
  "retrievals_per_minute": 60,
  "analysis_seconds": 1800,
  "pilot_only": true,
  "pilot_reviewed": false,
  "first_block_reviewed": false
}
```

```sh
.venv/bin/python -m infrastructure.ai_queries.research forecast study runs/approval.json
```

The [scheduler](research_dispatch.py) reserves the full allocation on first submission, even for a pilot-only time forecast. It checks the [Olostep balance and lot breakdown](https://docs.olostep.com/api-reference/billing/credits-info.md) before every POST. It requires a single matching million-credit lot, leaves 500,000 promotional credits untouched and excludes perpetual credits. It reconciles the preceding debit before accepting another batch. The allocation includes 1,000 credits for preparation and 20% headroom, rounded up to 5,000. Only the survey itself runs here.

The team limit is 20 items per minute and 2,000 outstanding. Reduce the rate for shared usage. The time check retains 20% of the remaining window for delays and accounts for [batch latency](https://docs.olostep.com/features/batches), observed throughput, retrieval and the supplied analysis estimate. At 20 items per minute the largest plan needs at least 12 hours and 14 minutes for throughput alone. Use the pilot when the full study cannot finish in time.

## Run only the authorized range

`submit` and `run` can spend promotional credits. Supply `OLOSTEP_API_KEY` through the local environment only. The following examples show two alternative ways to start. One dispatches batch 1. The other processes the first six batches, preserving any existing progress.

```sh
.venv/bin/python -m infrastructure.ai_queries.research submit study 1 runs/approval.json
.venv/bin/python -m infrastructure.ai_queries.research collect study 1
.venv/bin/python -m infrastructure.ai_queries.research run study 1 6 runs/approval.json
```

`run` checks receipts at 15-second intervals and stops on errors or expired approval. Rerun the same range after resolving the cause. It skips completed batches and collects submitted ones. The full mode 14 bank has five review windows. Check the actual ranges in `status study --details` for smaller banks.

| Batches | Scope | Before continuing |
|---|---|---|
| 1–6 | Pilot wave 1 | Finish retrieval and confirm charges. |
| 7–12 | Pilot wave 2 | Review parser results, latency, costs and analysis feasibility. Set `pilot_only` to false and `pilot_reviewed` to true only after approval. |
| 13–18 | First 96 primary situations | Review throughput and backlog. Confirm `first_block_reviewed`. |
| 19–90 | Rest of wave 1 | Collect all remaining outcomes. |
| 91–168 | Wave 2 | Reconcile the final debit and check coverage. |

- `pause study` stops new submissions. Submitted provider work can continue. `resume study` clears the pause without sending anything.
- `collect study 1` makes a single read-only collection pass. A pending batch stays submitted. Each completed answer is saved immediately, so another pass skips saved outcomes.
- The registry commits an uncertain submission before the POST. On a lost receipt, find the batch on the provider dashboard and use `recover study 1 RECEIPT`. Only a completed response with matching item IDs and URLs can bind a lost receipt. An unverified submission blocks further dispatch. Never recreate the same survey to retry it.
- `reconcile study 1` checks an outstanding debit with a read-only balance request. Wait for delayed charges. Use `--unrelated N` for documented external charges and `--actual N` for a verified reduced charge after collection. A higher price or unexplained change blocks submissions.

## Handoff for Federal

```sh
.venv/bin/python -m infrastructure.ai_queries.research export study runs/study-private.json
```

The private `geolab-research-v1` JSON includes the frozen `plan`, recorded `answers` and `progress` by phase, service, variant, wave and question type. Each answer has a globally unique `id`, a part-level `audit_id`, a `local_answer_id`, the original `question_id`, provider, repeat, status, text and cited sources. The registry retains parser envelopes and remote receipts locally. The export can be partial. Check `source` and the unfinished count before analysis.

Exclude simulations and pilot results from conclusions. Use the first wave of main A questions for primary coverage. Keep repeats and B variants paired via `situation_id`. Only `ok` answers enter the recommendation denominator. Missing overviews, unconfirmed searches, other errors and unfinished work stay separate. Combine counts across parts before calculating a percentage. The research export is separate from the public v1 report importer.

## Offline verification

```sh
.venv/bin/python -m unittest infrastructure.ai_queries.test_research infrastructure.integrations.test_research_olostep
```

The tests use synthetic data and mocked HTTP responses. Live country availability, account eligibility, parser output, actual charges and throughput still need an approved technical pilot.
