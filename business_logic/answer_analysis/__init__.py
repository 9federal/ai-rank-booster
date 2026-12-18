"""Step 11. Restrict each recommendation to the brands named in its answer."""

import re

from infrastructure.api.contracts import _canonical, require


def mentions(data: dict) -> dict[str, list[str]]:
    names = [data["client"]["brand"], *data["aliases"]]
    labels = [_canonical(n) for n in names if n.strip()]
    evidence = {}
    for answer in data["answers"]:
        aid = answer["id"]
        allowed = [c["id"] for c in data["competitors"] if aid in c["answer_ids"]]
        text = _canonical(
            re.sub(r"https?://\S+", " ", answer["text"], flags=re.IGNORECASE)
        )
        if any(re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text) for n in labels):
            allowed.append("client")
        evidence[aid] = allowed
    require(
        len(evidence) == len(data["answers"]) == data["coverage"]["ok"] > 0,
        "invalid_report_answers",
    )
    return evidence


def classify(evidence: dict[str, list[str]], rows: dict) -> dict[str, set[str]]:
    require(
        isinstance(rows, dict) and set(rows) == set(evidence), "invalid_report_answers"
    )
    picks = {}
    for aid, allowed in evidence.items():
        row = rows[aid]
        require(
            isinstance(row, dict) and set(row) == {"first", "also_recommended"},
            "invalid_classification",
        )
        first, others = row["first"], row["also_recommended"]
        require(
            (first is None or first in allowed)
            and isinstance(others, list)
            and all(cid in allowed for cid in others),
            "unsupported_recommendation",
        )
        picks[aid] = set(others) | ({first} if first else set())
    return picks
