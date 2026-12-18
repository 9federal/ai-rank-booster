# GeoLab · AI Rank Booster

**AI cited your website and recommended your competitor. What should you change?**

Give GeoLab a link to your service page. See who AI recommends when buyers describe what they need without naming your brand. Each suggested page edit links to the answers that prompted it.

**[Open GeoLab](https://geolab-judge.onrender.com/)** · [Explore the example report](https://geolab-judge.onrender.com/demo) · [Run locally](#run-locally)

## Would you change the price or the page?

Imagine you run Kursraum, a €25 AI workshop in Vienna. A beginner wants a class after 6 pm. In our [fictional example](infrastructure/api/sample.py), the assistant cites your page and recommends a €30 alternative.

> I recommend Abendwerk because it starts at 7 pm. Kursraum does not list a start time.

Your page says “evening.” Someone finishing work at six can’t tell if they’ll make it. Before offering a discount, **confirm the start time and put it next to the booking button.**

What if the buyer cares about price instead? Both workshop pages stay the same.

| What the buyer needs | Kursraum recommended | Abendwerk recommended |
| --- | ---: | ---: |
| [A class after 6 pm](https://geolab-judge.onrender.com/demo) | 2 of 4 answers | 3 of 4 answers |
| [A class for €25 or less](https://geolab-judge.onrender.com/demo?scenario=budget) | 4 of 4 answers | 0 of 4 answers |

**Three mentions. Two citations. Zero recommendations.** That’s Abendwerk in the [budget example](infrastructure/api/sample_budget.py). One answer cites its €30 price to rule it out.

Open **Page edits → 2 answers** in the evening report. Both **ChatGPT · a2** and **Grok · a3** flag the missing time. Only one recommends Kursraum.

*Each example simulates six attempts. A timeout and a missing AI overview leave four usable answers. An answer can recommend both workshops.*

## Audit your website

When live audits are enabled, [open GeoLab](https://geolab-judge.onrender.com/), paste a public HTTPS URL without query parameters and select **Analyze Website**. Choose one offer if prompted. View the report in the same browser session.

1. **Ask like a buyer.** In Quick mode, GeoLab uses Ivan Zamesin’s [Advanced Jobs to Be Done](business_logic/jtbd_analysis/SKILL.md) to infer what the buyer needs. It [writes six questions](business_logic/prompt_generation/SKILL.md) in the local language and sends each to **ChatGPT Search** and **Google AI Overviews** via Olostep. That makes **12 attempts**.
2. **Find the competition.** Each service receives only the question, with no brand names or shortlist. GeoLab [finds competing brands](business_logic/competitor_extraction/) in the answers and [checks prices and terms](business_logic/features_and_pricing/) on the pages they cite.
3. **Decide what to edit.** Compare mentions, citations, recommendations and first picks. Open **Answers** to inspect the wording. **Page edits** shows up to three [suggestions backed by quotes](business_logic/report_content/), or none if the evidence is insufficient.

Quick is the default. Repeat asks the same six questions twice per service. Two jobs and Pilot can cover up to two and three buyer goals respectively, with up to 48 and 72 attempts. Research 5 saves a request for manual review without starting a survey. One audit runs at a time and four more can wait.

If the comparison is marked partial, select **Partial report** and check **Answers** before drawing conclusions. A provider can name an alternative that the report cannot verify. Check suggested edits against the product page before publishing.

[Live audits](infrastructure/deployment/cloud.md) use provider credits and send page text and answers to OpenRouter. The generated questions test specific scenarios. They don’t measure search demand.

### Why start without a competitor list?

In an earlier test of a Vienna meeting room, we used Codex CLI to ask two questions in German. We ran each question twice. **Five of the six competing offers** in those answers were missing from our original shortlist.

## Run locally

On macOS or Linux, install [uv](https://docs.astral.sh/uv/) and run this command from the repository root.

```sh
GEOLAB_FETCH=1 uv run --python 3.13 --with-requirements infrastructure/deployment/requirements.txt -m infrastructure.deployment
```

Open the [operator console](http://127.0.0.1:8766), sign in with the private key in `runs/operator.key` and choose **Quick**. This command enables public page reads. Other steps require manual input or [configured providers](infrastructure/README.md#connect-the-business-module).

**[Grok](infrastructure/integrations/grok.md)** is an optional local survey provider. GeoLab sends each buyer question to Grok in a fresh request with web search, then checks inline citations against the answer.

<details>
<summary>Offline demo, tests and data validation</summary>

Download the repository with **Code → Download ZIP**, extract it and open `infrastructure/demo.html` in a browser. Both examples work without API keys. The [local demo](http://127.0.0.1:8766/demo) also runs the scheduler and saves the answers in memory.

```sh
uv run --python 3.13 --with-requirements infrastructure/deployment/requirements.txt -m unittest discover -s . -q
uv run --python 3.13 --with-requirements infrastructure/deployment/requirements.txt -m infrastructure.api.check_contract --example |
  uv run --python 3.13 --with-requirements infrastructure/deployment/requirements.txt -m infrastructure.api.check_contract --input -
```

Expect `OK (GeoLab v1)`. The [demo tests](infrastructure/deployment/test_demo.py) also regenerate the offline report and check both sets of counts.

[Operator guide](infrastructure/README.md) · [End-to-end test](infrastructure/api/test_integrated.py)

</details>

[Architecture and data contracts](docs/architecture.md) · [Stage ownership](docs/architecture.md#stage-ownership) · [Worked example](docs/architecture.md#worked-example)

## Project language

Use English for new code, comments, tests, documentation, model instructions,
interface text, demos, reports, commit messages and pull requests. Review the
staged changes and commit message for English before committing.

Keep source quotations and raw answers in their original language. Use the
selected audit language for buyer questions and preserve multilingual tests.
