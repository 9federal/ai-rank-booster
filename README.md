# GeoLab · AI Rank Booster

Would an AI assistant recommend your business to a buyer who never mentions
your brand? GeoLab compares recommendations, shows the answers behind them
and suggests a change to your website.

## Try it in a minute

**No installation.** Download the project with **Code → Download ZIP**,
extract it and double-click [infrastructure/demo.html](infrastructure/demo.html).
Open the file in a recent browser. GitHub's file viewer shows the source.
This English walkthrough contains two saved, fictional runs and works offline.

1. Choose **After 6 pm**. Two of four usable answers recommend Kursraum, a
   beginner AI workshop in Vienna. One request timed out and one returned
   no AI overview. Both are excluded from the rate.
2. Select **See the suggested change**, then **Answer a2** and its source.
   Check the start time on the workshop page. The alternative lists 7 pm.
3. Choose **€25 or less**. The same workshop now appears in all four
   recommendations. Check what the €25 price leaves unclear.

## Run the workflow locally

From the repository root on macOS or Linux, run this command with `uv`.
The first run downloads Python and dependencies as needed.

```sh
uv run --python 3.13 --with-requirements infrastructure/deployment/requirements.txt -m infrastructure.deployment
```

With Python 3.13 and pip, you can also run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r infrastructure/deployment/requirements.txt
.venv/bin/python -m infrastructure.deployment
```

Open **[the English demo](http://127.0.0.1:8766/demo)**. No login, API keys,
model session, database service or environment variables are required.
**Run demo again** repeats both scenarios in fresh in-memory databases.
Stop the server with Ctrl+C. If the port is busy, prefix the start command
with `PORT=8767` and follow the printed demo URL.

## What runs

- Each visit to `/demo` runs the [worker](infrastructure/api/runner.py),
  schedules six attempts per question, records outcomes in SQLite, validates
  the data and renders the report. Switching the buyer condition displays
  the other result from that run.
- [Time](infrastructure/api/sample.py) and [budget](infrastructure/api/sample_budget.py)
  use fictional pages, answers and analysis. Service labels identify simulated
  results. The percentages illustrate these examples only.
- The [operator console](http://127.0.0.1:8766/) requires a private local key.
  Use `GEOLAB_FETCH=1` for public HTTPS page reads. Model calls and provider
  dispatch are off by default. See the [operator guide](infrastructure/README.md)
  for setup. Keep `runs/` private.
- The [integrated workflow](infrastructure/api/test_integrated.py) connects URL
  intake, page extraction, offer selection, buyer jobs, question generation,
  survey scheduling, answer storage, competitor extraction and evidence-backed
  price comparison. The operator confirms external dispatch. Grok and Olostep
  have separate limits. The [judge profile](infrastructure/deployment/cloud.md)
  runs a fixed six-question pilot with its own budget.

## Verify the result

After the pip setup, run the tests and validate a fresh example without credentials.

```sh
.venv/bin/python -m unittest discover -s . -q
.venv/bin/python -m infrastructure.api.check_contract --example |
  .venv/bin/python -m infrastructure.api.check_contract --input -
```

Expect `OK (GeoLab v1)`. The suite also regenerates the English demo in
memory and checks it against the committed file. See [deployment and tests](infrastructure/deployment/)
for optional Chromium and PostgreSQL checks.

[Architecture and data contracts](docs/architecture.md) · [Stage ownership](docs/architecture.md#stage-ownership) · [Worked example](docs/architecture.md#worked-example)

## Project language

Use English for new code, comments, tests, documentation, model instructions,
interface text, demos, reports, commit messages and pull requests. Review the
staged changes and commit message for English before committing.

Keep source quotations and raw answers in their original language. Use the
selected audit language for buyer questions and preserve multilingual tests.
