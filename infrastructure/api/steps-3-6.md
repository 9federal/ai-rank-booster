# From offers to survey attempts

Use the [two-offer input](examples/two-offers.json) with its [source page](examples/two-offers-page.json) to check a generator offline. The names, URLs and prices are fictional. This example starts with two offers, two jobs and twelve prompts. Both jobs lead to the same six questions, so a single pass on two services schedules twelve attempts and estimates 48 Olostep credits. Every original prompt is still attributable.

## How to submit

1. A callback can return the combined object from `plan(page, generate)`. An operator can paste the same object into **Survey plan**. The protected API accepts `POST /api/audits/{audit_id}/inputs/plan` with that object under `data`. Supply `company`, `offers`, `jobs`, and `prompts`. The combined form can omit `url` because the stored page already identifies it.
2. To pause between steps use `inputs/offers`, `inputs/jobs`, then `inputs/prompts`. Each POST contains `run_id` equal to the audit ID and the current output under `data`. Use `GET /api/audits/{audit_id}/planning-input` to read only the next input. The first output includes the page URL, company and offers. The other two contain just the named array.
3. Existing v1 clients can still submit a complete `offer`, `jobs`, `questions` plan. A mixed raw and normalized payload is rejected. An invalid combined submission cannot leave partial checkpoints or reserve attempts.

| Business output | Stored v1 field | How to follow the evidence |
|---|---|---|
| `offers[]` | `plan.offers[]` | Every original product remains available. The singular `plan.offer` describes the brand, URL and products with active jobs. |
| `jobs[].job_id` | `jobs[].id` and `jobs[].job_id` | The original `offer_id` identifies the product. Context, core job and success criteria also map to situation, goal and criteria. |
| `prompts[].prompt_id` | `questions[].id` | The first source prompt determines the ID and the verbatim text. |
| `prompts[].language` | `plan.company.language` | Validate every supplied language against the market before grouping. Legacy prompts may omit this field. |
| `prompts[]` | `questions[].links[]` | Each link carries `prompt_id`, `job_id`, `offer_id` and `type`. If spelling differed, recover it from `original_text`. |
| Survey answer | `question_id` | Resolve this ID to **all** question links. Count the observation once in brand totals, even when two offers share it. |

Job and prompt IDs must each be unique across the audit. On manual review, use a fresh job ID for a changed job. Use up to three jobs per offer. Every selected job needs the same six distinct types and six distinct texts. The adapter accepts `type` or `prompt_type` and normalizes to `type`. The type vocabulary can be finalized by the team without changing this mapping. The server verifies source quotes against the saved page, checks IDs and detects named brands and market mismatches. Case, compatibility forms, invisible formatting and spacing are ignored when matching duplicates.

The operator presets allow 1, 1, 2 and 3 total jobs respectively across offers. Custom mode allows up to 48 jobs, 24 distinct questions and 120 attempts. The public cloud pilot selects one product and one job. Its report covers the page and brand. Attribution by product requires separate analysis from the report owner.

## Verify without calling a model

Run from the repository root with the project environment active.

```sh
python -m infrastructure.api.check_contract --planning-schema
python -m unittest infrastructure.api.test_combined_plan infrastructure.api.test_planning_bridge
python - <<'PY'
import json
from pathlib import Path
from infrastructure.api.contracts import validate_plan
from infrastructure.api.planning import estimate
d = Path("infrastructure/api/examples")
page = json.loads((d / "two-offers-page.json").read_text())
raw = json.loads((d / "two-offers.json").read_text())
plan = validate_plan(raw, page["url"], page)
assert sum(len(q["links"]) for q in plan["questions"]) == 12
print(estimate(plan["questions"], {"providers":["chatgpt_search","google_ai_overviews"],"repeats":1}))
PY
```
