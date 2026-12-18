# AI Rank Booster · Architecture

**Design for implementation.** Given a product or service URL, the agent measures how often AI search services recommend it alongside alternatives. The report links each suggested change to the buyer questions, answers and citations behind it.

The design uses one Python service and one database. [Infrastructure](../infrastructure/) owns network requests, scheduling, persistence and delivery. [Business logic](../business_logic/) owns the meaning of the questions and results. The modules exchange data in memory so either side can run against synthetic inputs.

## Data flow

```mermaid
flowchart TD
    Operator["Operator"] -->|"URL over HTTPS"| API["Audit API"]
    API -->|"Create or reuse audit"| Store[("Audit store")]
    Store <-->|"Claim work and save results"| Worker["Audit worker"]
    Worker <-->|"Page, plan, answers and report"| Logic["Business logic"]
    Worker -->|"Public HTTPS URLs"| Pages["Product and competitor pages"]
    Worker -->|"Question text only"| Search["ChatGPT Search · Grok · Google AI Overviews"]
    Logic -->|"Task and selected fields"| Model["Analysis client"]
    API -->|"Explicit publish request"| Snapshot["Read-only snapshot"]
    Store -->|"Approved report fields"| Snapshot
    Reader["Reader"] -->|"Shared link"| Snapshot
```

The planning step knows the product. Each survey attempt starts with a fresh context and receives only the current buyer question. Keep the product URL, brand names, competitor list, earlier answers and analysis instructions out of that context. The three search services are integration targets. Record the actual source for each response and never silently substitute another provider.

## Stage ownership

The stage numbers stay stable across the two directories. Stage 9 splits page retrieval from feature extraction. Stage 14 splits report content from delivery.

| Stage | Infrastructure | Business logic | Output |
|---|---|---|---|
| 1 · Accept URL | [URL intake](../infrastructure/url_intake/) | | `audit_id`, `url` |
| 2 · Read product page | [Site scraping](../infrastructure/site_scraping/) | | `page` |
| 3 · Describe offer | | [Offer identification](../business_logic/offer_identification/) | `plan.offer` |
| 4 · Understand buyer needs | | [Jobs to be done](../business_logic/jtbd_analysis/) | `plan.jobs` |
| 5 · Generate six types of brand-free questions | | [Prompt generation](../business_logic/prompt_generation/) | `plan.questions` |
| 6 · Repeat each question across providers | [AI queries](../infrastructure/ai_queries/) | | Scheduled attempts |
| 7 · Preserve responses | [Answer storage](../infrastructure/answer_storage/) | | `answers` with citations and statuses |
| 8 · Identify competitors | | [Competitor extraction](../business_logic/competitor_extraction/) | `competitors` with `answer_ids` |
| 9 · Compare offers | [Competitor pages](../infrastructure/competitor_site_fetching/) | [Features and pricing](../business_logic/features_and_pricing/) | `pages`, `report.comparison` |
| 11 · Interpret each answer | | [Answer analysis](../business_logic/answer_analysis/) | Mentions, recommendations, first places and citations |
| 13 · Calculate visibility | | [Metrics](../business_logic/metrics/) | `report.coverage`, `report.metrics` |
| 13a · Suggest improvements | | [Recommendations](../business_logic/recommendations/) | `report.actions` |
| 14 · Deliver report | [Storage and delivery](../infrastructure/report_storage_and_delivery/) | [Report content](../business_logic/report_content/) | Saved report and optional snapshot |

Only the collected answers can introduce competitors. If an answer names a competitor without a known URL, keep the name and skip the fetch. If no competitors appear, return an empty list. A competitor here means an alternative mentioned by a service. The design omits a separate suitability check (10) and a second evidence-review pass (12).

The last analysis request labels each successful answer and proposes up to three page edits. Python checks the answer quotes and competitor page excerpts, then counts unique supporting answer IDs for each brand. The private Flow view uses those IDs for filtering. When no edit has sufficient evidence, the report contains an empty action list.

## Module contracts

The worker calls three business functions. The injected `generate(task, payload)` client returns parsed JSON for internal analysis. The survey adapters use a separate request path.

```python
plan = business.plan(page, generate)
competitors = business.competitors(plan["offer"], answers, generate)
report = business.report(plan, answers, competitors, pages, generate)
```

| Record | Required data and relationships |
|---|---|
| `page` | Product URL, retrieval status and extracted text on success. |
| `plan` | The offer contains brand, URL, product, market, features and audience. Each job has an ID, situation, goal and criteria. Each question has `id`, `job_id`, `type` and `text`. |
| `answers[]` | Each attempt has `id`, `question_id`, `provider`, `repeat`, `status`, original `text` and `sources`. Each source has `url` and `title`. Store a short `error_code` on failure. |
| `competitors[]` | Each record has `id`, `name`, nullable `url` and the originating `answer_ids`. Competitor pages reference `competitor_id`. |
| `report` | `coverage` counts attempts by status. `comparison` contains features, prices and terms. `metrics` holds counts per brand. Each action has `observation`, `target_url`, `action` and `answer_ids`. |

Persist each attempt immediately. The unique key is `(audit_id, question_id, provider, repeat)`. Store the parent `audit_id` once at the top level of the version 1 JSON export. Keep links cited in the answer separate from search results, catalog records and pages fetched later. Only the original answer and its citations contribute to visibility.

## API and operations

| Proposed route | Access | Behaviour |
|---|---|---|
| `POST /api/start` | Operator | Accept a URL and an `Idempotency-Key`. Return `202` with `audit_id` and `status`. Reusing the key with the same input returns the same audit. A different input returns `409`. |
| `GET /api/audits/{audit_id}` | Operator | Read stage, progress, saved attempts and the report when available. |
| `POST /api/audits/{audit_id}/publish` | Operator | Create an expiring, revocable snapshot from explicitly selected report fields. |
| `GET /r/{share_id}` | Reader with link | Read the snapshot without starting work or contacting providers. |

- **[API](../infrastructure/api/)** authenticates operators. Keep credentials, raw page bodies and internal logs out of public snapshots. Escape external text when rendering.
- **[Database](../infrastructure/database/)** stores the plan, attempt keys, responses, competitor pages, report and snapshots. Use SQLite for a local run or private PostgreSQL for a shared deployment.
- **[Integrations](../infrastructure/integrations/)** handle provider calls and page retrieval. Allow public HTTPS destinations only. Check the actual destination at connection time and after each redirect. Bound response size and request time.
- **[Rate limits](../infrastructure/rate_limits/)** reserve capacity before dispatch. Six questions across three providers with two repeats require 36 attempts. Count page reads and analysis separately. Pause on exhausted quota and preserve completed work. Avoid automatic retries when the outcome is unknown.
- **[Deployment](../infrastructure/deployment/)** serves the UI and API from one origin. Keep the database and provider credentials on the server side.

An audit moves from `queued` to `running`. It finishes as `done` or `partial`. A failed product fetch or zero usable answers yields `failed`. A quota stop yields `paused`. A missing competitor page leaves comparison fields unknown and preserves the response counts.

## Worked example

This fictional sample uses one question, three services and two repeats. One buyer asks where to attend a beginner workshop after 18:00.

| Service | Attempt 1 | Attempt 2 |
|---|---|---|
| ChatGPT Search | Recommends Abendwerk first and Kursraum second | Recommends Abendwerk and mentions Kursraum |
| Grok | Recommends Kursraum first | Timeout (`error`) |
| Google AI Overviews | No overview (`no_overview`) | Recommends Abendwerk first |

Four of six attempts produced usable answers (`ok`). Kursraum appeared in three, received two recommendations (**50%**) and ranked first once. Abendwerk received three recommendations (**75%**). Count each brand at most once per signal per answer. A citation alone does not count as a recommendation. When no answer is usable, the rate is unknown.

If two answers say the start time is unclear, the report can suggest adding the exact time beside the booking button and link to both answers. The suggested edit is a hypothesis. A later audit with the same questions can measure any change.

**Open decisions.** Agree on the stage 8 folder, the six question types, the number of questions per type and the repeat count for live audits. The numbers above are examples.
