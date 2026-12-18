# GeoLab · Infrastructure

One Python service owns the operator console, the queue, the audit database and
the read-only report. It works with synthetic data before the business module
is available. A finished run can move to another server as a JSON file.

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

1. Click **Открыть пример**. The fictional Kursraum run exercises the actual
   scheduler and storage. Expect 4 usable answers in 6 attempts, one timeout
   and one absent overview. The recommendation rates are 50% and 75%.
2. Open answers **a2** and **a3** from the suggested change. Click
   **Поделиться** and select both to include the recommendation in the report.
3. Save a standalone HTML file or create an expiring read-only link. A local
   link works only on this computer. Revocation affects hosted links, and
   anyone with a downloaded file keeps their copy.
4. The **JSON** button exports the private audit. **Импорт JSON** validates
   a finished v1 run and stores a new copy. Import does not run providers or
   publish anything. Review the file before moving it off-device.

## Connect the business module

The [worker](api/runner.py) passes plain Python values to a trusted local
module under [business_logic](../business_logic/). Agree on the entry point
with the owner of that module. These are the complete callback signatures.

```python
def plan(page, generate): ...  # returns {offer, jobs, questions}
def competitors(offer, answers, generate): ...  # returns a list
def report(
    plan, answers, competitors, pages, generate
): ...  # returns {coverage, metrics, comparison, actions}
```

The [step 3 instructions](../business_logic/offer_identification/SKILL.md)
take `{"url": page["url"], "page_text": page["text"]}`. While waiting for a
plan, the console's **Скачать вход для этапа 3** button downloads exactly
those two fields. Review the URL and page text before sharing them.
Keep the returned `company` and `offers` for step 4. The worker expects the
combined result of steps 3–5, including a single `offer` for the target
product, `jobs` and `questions`. If a page lists several offers, the team
still needs to decide how to choose the target.

The example below prints the three schemas, creates a working sample in
memory and validates the whole export. It needs no credentials or private docs.

```sh
.venv/bin/python -m infrastructure.api.check_contract --schema
.venv/bin/python -m infrastructure.api.check_contract --example |
  .venv/bin/python -m infrastructure.api.check_contract --input -
# To validate a saved operator export
.venv/bin/python -m infrastructure.api.check_contract --input /path/to/audit.json
```

Set `GEOLAB_BUSINESS_MODULE` to the dotted import path when the three
callbacks exist. Use `GEOLAB_FETCH=1 .venv/bin/python -m infrastructure.deployment`
for local operator-initiated public page reads. With no module, the console
waits for JSON at each of the three handoffs. It shows the page or prior
results needed for that step. A manual observation is tied to one scheduled
attempt. Enter the original response and only its actual citations, or
record the failure. Use a fresh context and send only the question.

- The [v1 contracts](api/contracts.py) accept IDs of 1–64 ASCII letters,
  digits, underscores or hyphens. Use the exact client URL in `offer.url`.
  Each question refers to a job. Avoid all brand names in buyer questions.
  The built-in check catches the known client name. Review ambiguous names.
- The [scheduler](ai_queries/) supports up to 24 questions, 1–5 repeats
  and at most 120 attempts. The default is three services and two repeats.
  Six questions produce 36 distinct slots. The example uses one question.
  The team still needs to choose the six question types and sample size.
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

See the [deployment and recovery guide](deployment/) for budgets, API
examples, the public profile and test commands. [Survey adapters](ai_queries/)
describe manual capture and optional Olostep batches. No model or survey
provider is enabled by default. Grok has no automated connector here.
