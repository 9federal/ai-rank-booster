"""Step 8. Turn evidence from one model call into GeoLab competitor records."""

import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

_TASK = (
    Path(__file__)
    .with_name("SKILL.md")
    .read_text(encoding="utf-8")
    .split("---", 2)[2]
    .strip()
)


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _host(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("invalid_source_url")
    return parsed.hostname.removeprefix("www.").rstrip(".")


def _visible(text: str) -> str:
    # Preserve Markdown link labels. A URL alone is not a brand mention.
    return re.sub(r"https?://[^\s)\]>|]+", " ", text, flags=re.IGNORECASE)


def competitors(offer: dict, answers: list[dict], generate: Callable) -> list[dict]:
    """Run after answer storage. GeoLab validates the returned list before fetching."""
    usable = [
        {key: a[key] for key in ("id", "text", "sources")}
        for a in answers
        if a["status"] == "ok"
    ]
    if not usable:
        raise ValueError("no_usable_answers")
    by_id = {a["id"]: a for a in usable}
    if len(by_id) != len(usable):
        raise ValueError("duplicate_answer_id")
    client = {k: offer[k] for k in ("brand", "url", "product", "market")}
    client["aliases"] = offer.get("aliases", [])
    excluded = {_key(n) for n in [client["brand"], *client["aliases"]]}
    site = _host(client["url"])
    visible = {a["id"]: _visible(a["text"]) for a in usable}

    result = generate(_TASK, {"offer": client, "answers": usable})
    if (
        not isinstance(result, dict)
        or set(result) != {"items"}
        or not isinstance(result["items"], list)
    ):
        raise ValueError("invalid_extraction")

    groups: dict[str, dict] = {}
    owners: dict[str, str] = {}
    for row in result["items"]:
        if not isinstance(row, dict) or set(row) != {
            "name",
            "answer_id",
            "label",
            "source_index",
        }:
            raise ValueError("invalid_mention")
        name, aid, label = row["name"], row["answer_id"], row["label"]
        if not all(
            isinstance(s, str) and s.strip() == s and s for s in (name, aid, label)
        ):
            raise ValueError("invalid_mention")
        key = _key(name)
        if key in excluded or _key(label) in excluded:
            raise ValueError("client_as_competitor")
        if aid not in by_id or not re.search(
            r"(?<!\w)" + re.escape(label) + r"(?!\w)", visible[aid]
        ):
            raise ValueError("unsupported_mention")

        if owners.setdefault(_key(label), key) != key:
            raise ValueError("ambiguous_alias")
        group = groups.setdefault(key, {"labels": set(), "ids": set(), "url": None})
        group["labels"].add(label)
        group["ids"].add(aid)
        index = row["source_index"]
        if index is not None:
            sources = by_id[aid]["sources"]
            if type(index) is not int or not 0 <= index < len(sources):
                raise ValueError("unknown_source")
            url = sources[index]["url"]
            host = _host(url)
            if host == site or host.endswith("." + site):
                raise ValueError("client_source")
            if group["url"] not in (None, url):
                raise ValueError("conflicting_sources")
            group["url"] = url

    if len(groups) > 24:
        raise ValueError("too_many_competitors")
    rivals = []
    for key, group in sorted(groups.items()):
        names = sorted(n for n in group["labels"] if _key(n) == key)
        if not names:
            raise ValueError("unsupported_brand")
        rivals.append(
            {
                "id": f"c{len(rivals) + 1}",
                "name": names[0],
                "url": group["url"],
                "answer_ids": [aid for aid in by_id if aid in group["ids"]],
            }
        )
    return rivals
