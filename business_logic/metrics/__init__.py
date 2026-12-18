"""Step 13. Deterministic visibility counts and their answer IDs."""

from urllib.parse import urlsplit


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.").rstrip(".")


def calculate(
    data: dict, evidence: dict, rows: dict, picks: dict
) -> tuple[list[dict], dict]:
    """Count each usable answer once per brand and field."""
    client = data["client"]
    metrics = []
    brands = [("client", client["brand"], client["url"])]
    brands.extend((c["id"], c["name"], c["url"]) for c in data["competitors"])
    report_evidence = {}
    for key, name, url in brands:
        host = _host(url) if url else None
        refs = {
            "mentioned": [aid for aid in evidence if key in evidence[aid]],
            "recommended": [aid for aid in evidence if key in picks[aid]],
            "first": [aid for aid in evidence if rows[aid]["first"] == key],
            "cited": [
                a["id"]
                for a in data["answers"]
                if host and any(_host(s) == host for s in a["sources"])
            ],
        }
        report_evidence[name] = refs
        counts = {field: len(ids) for field, ids in refs.items()}
        if not host:
            counts["cited"] = None
        metrics.append({"brand": name, **counts})
    return metrics, report_evidence
