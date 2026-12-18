# GeoLab · Infrastructure

| Goal | Where to start |
|---|---|
| Try GeoLab offline | Open the [fictional demo](demo.html) in a browser. |
| Inspect each step or import an audit | Run the [local operator console](#first-run). It includes a queue, one worker and private storage. |
| Let a judge try a public website | The [cloud judge profile](deployment/cloud.md) accepts a public HTTPS URL without registration. Depths 1–4 run up to 12, 24, 48 or 72 attempts. Research 5 saves a request for operator review without starting a survey. The report opens in the same browser session. The demo remains available when live calls are off. |
| Publish selected results from an existing audit | The [Render report server](deployment/render.md) imports finished v1 JSON and serves expiring snapshots. It runs no audit worker. |
| Study a reviewed question bank | Use the [research CLI](ai_queries/research.md) for depths 5–14. It has separate storage, approvals and exports. |

## First run

For a quick walkthrough, open [demo.html](demo.html) in a browser after
downloading the project. The [English demo](http://127.0.0.1:8766/demo)
on the local server runs both examples from scratch without signing in.
Each uses its own in-memory database, even if the operator has live services
enabled. The demo is disabled on the public report server.

Use Python 3.13 on macOS or Linux. Run these commands from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r infrastructure/deployment/requirements.txt
.venv/bin/python -m infrastructure.deployment
```

Open [the console](http://127.0.0.1:8766). In a second terminal on macOS run
`pbcopy < runs/operator.key` and paste the secret into the sign-in form.
On Linux, open `runs/operator.key` in a private text editor and copy its contents.
The first launch creates this private file and `runs/geolab.sqlite`.
Keep the entire `runs/` directory private.

1. Click **Open example** to save a fictional Kursraum run in the console.
   The run uses the actual scheduler and storage. Expect 4 usable answers in 6 attempts, one timeout
   and one absent overview. The recommendation rates are 50% and 75%.
2. Open answers **a2** and **a3** from the suggested change. Click
   **Share** and select both to include the recommendation in the report.
3. Save a standalone HTML file or create an expiring read-only link. A local
   link works only on this computer. Revocation affects hosted links, and
   anyone with a downloaded file keeps their copy.
4. The **JSON** button exports the private audit. **Import JSON** validates
   a finished v1 run and stores a new copy. Import does not run providers or
   publish anything. Review the file before moving it off-device.

## Choose an audit depth

At depth **0**, **Open demo** opens the two fictional scenarios at `/demo`
without adding a run to the operator's database.

For a real page, start the local console with
`GEOLAB_FETCH=1 .venv/bin/python -m infrastructure.deployment`.
Choose **Audit depth** before entering the URL. Depths 1–4 use ChatGPT Search
and Google AI Overviews. Job limits apply across all selected offers. These
are upper bounds before GeoLab merges shared questions.

| Depth | Buyer jobs | Questions | Runs per service | Attempts | Estimated Olostep credits |
|---|---:|---:|---:|---:|---:|
| 1 · Quick | 1 | 6 | 1 | 12 | 48 |
| 2 · Repeat | 1 | 6 | 2 | 24 | 96 |
| 3 · Two jobs | 2 | 12 | 2 | 48 | 192 |
| 4 · Pilot | 3 | 18 | 2 | 72 | 288 |

Use **Custom settings** to choose services, include Grok or change repeats.
Depths **5–14** show estimates only in the console. The [research guide](ai_queries/research.md)
explains how to review a bank and simulate a larger survey offline.

The local console waits for manual answers unless you explicitly confirm a
provider request. Manual entry consumes survey slots and no Olostep credits.
For automated collection, review the [survey options](ai_queries/README.md)
and [local configuration](deployment/README.md#local-profiles) first.

## Connect the business module

The [worker](api/runner.py) passes plain Python values to a trusted local
module under [business_logic](../business_logic/). Set `GEOLAB_BUSINESS_MODULE`
to its dotted import path. A module can provide one or more of these callbacks.
The operator can supply JSON for missing stages.

```python
def plan(page, generate): ...  # returns a v1 plan or combined step 3–5 output
def competitors(offer, answers, generate): ...  # returns a list
def report(
    plan, answers, competitors, pages, generate
): ...  # returns {coverage, metrics, comparison, actions}
```

The [step 3 instructions](../business_logic/offer_identification/SKILL.md)
take `{"url": page["url"], "page_text": page["text"]}`. While waiting for a
plan, the console's **Download input for step 3** button downloads exactly
those two fields. Review the URL and page text before sharing them.
The [planning bridge](api/planning.py) accepts the three step outputs separately
in the same console. Paste each result, then download the next input. The
server combines only the saved checkpoints for that audit. The first prompt
also accepts all three raw results together as `company`, `offers`, `jobs`
and `prompts`, with optional `url`, or a v1 plan with `offer`, `jobs` and
`questions`. See [steps 3–6](api/steps-3-6.md) for examples and the
[API guide](deployment/README.md#planning-checkpoints) for validation.

HTML tables use one line per row, ` | ` between cells and `—` for an empty
cell. The extractor annotates merged cells and deleted or inserted prices.
At 16,000 characters, a truncated page has `truncated: true` and a visible
end marker. Check the original page before assuming the catalog is complete.

For several offers the v1 `offer` summarizes the client and the products
with active jobs. The private plan retains `company`, `offers` and the
original job fields. Each distinct question has a representative ID and
`links` to **all** its source prompts, jobs, offers and types. Two identical
questions for different offers produce one observation per provider and repeat.
Report counts cover the page and brand as a whole. Separate offer-level rates
require explicit attribution by the business module.

The example below prints the three schemas, creates a working sample in
memory and validates the whole export. It needs no credentials or private docs.

```sh
.venv/bin/python -m infrastructure.api.check_contract --schema
.venv/bin/python -m infrastructure.api.check_contract --example |
  .venv/bin/python -m infrastructure.api.check_contract --input -
# To validate a saved operator export
.venv/bin/python -m infrastructure.api.check_contract --input /path/to/audit.json
```

The current [team module](../business_logic/__init__.py) exposes
`competitors` and `comparison`. The integrated local workflow uses
`GEOLAB_BUSINESS_MODULE=business_logic`, `GEOLAB_PLANNING_SKILLS=1`,
`GEOLAB_FETCH=1` and an explicit `GEOLAB_CODEX_CALLS` limit. Budget five
generations plus one for each competitor with usable page evidence. Use the
local ChatGPT login for Codex. Provider dispatch remains separately controlled.
If several offers are extracted, select one in the console before generating jobs.
The private report retains the stage 9 quotes, source URLs and verified prices.
At the competitor and report checkpoints, **Download handoff JSON** exports
only the inputs for that step. The competitor handoff includes company aliases
in `plan.offer.aliases` so alternate names for the client can be excluded.
Review these private files before sharing.

- The [v1 contracts](api/contracts.py) accept IDs of 1–64 ASCII letters,
  digits, underscores or hyphens. Use the exact client URL in `offer.url`.
  Each question refers to a job. Avoid all brand names in buyer questions.
  The [question checks](ai_queries/guard.py) cover known names, aliases,
  product names, domains and combinations of distinctive details. Review
  borderline names and identifying features manually.
- The [scheduler](ai_queries/) supports up to 24 questions, 1–5 repeats
  and at most 120 attempts. The API default is three services and two repeats.
  Six questions produce 36 distinct slots. The example uses one question.
  The staged workflow checks that each job uses the same six distinct
  types. A complete legacy v1 plan can still use a smaller question set.
- Competitors and actions must refer to successful answer IDs. Use `[]` if
  no competitors appear. A missing competitor URL means `url: null` and
  `cited: null`. Keep unavailable price, features and terms null. The report
  has one comparison row per competitor and one metric row per distinct brand.
  Visibility uses only `ok` answers. All attempts count towards coverage.
- The callbacks receive copies. `generate(task, payload)` returns parsed JSON
  when local Codex analysis is enabled. Use trusted instructions in `task`
  and send only the required fields in `payload`. Buyer responses must come
  from the named service. Codex is for internal analysis only.

## Operations

See the [deployment and recovery guide](deployment/README.md) for budgets,
API routes and verification. Local survey and analysis providers default to
off. [Grok API access](integrations/grok.md) is optional and requires a
separate confirmation for each question. Grok Build helped design the
[question and credit estimate](ai_queries/README.md#estimate-the-survey).
