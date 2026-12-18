"""Stage 9. Read a cited page and at most one same-site page per topic."""

from collections.abc import Callable
from urllib.parse import urlsplit

from infrastructure.site_scraping import page_error
from infrastructure.url_intake import normalize_url


def fetch_competitor_pages(
    competitors: list[dict],
    fetch: Callable[[str], dict],
    *,
    on_page: Callable[[dict], None] | None = None,
    follow_related: bool = True,
) -> list[dict]:
    """Fetch once per canonical URL, keeping each competitor's own reference."""
    cache: dict[str, dict] = {}

    def read(url: str) -> dict:
        if url not in cache:
            # The worker reserves quota for every fetch and may stop this audit.
            result = fetch(url)
            final = result.get("final_url", url)
            if urlsplit(final).hostname != urlsplit(url).hostname:
                result = page_error(url, "external_redirect")
            cache[url] = result
        return cache[url]

    pages = []
    for competitor in competitors:
        raw = competitor.get("url")
        if raw is None or raw == "":
            continue
        try:
            url = normalize_url(raw)
        except ValueError:
            page = page_error(None, "invalid_url")
        else:
            page = read(url).copy()
            links = page.pop("related_urls", [])
            if follow_related and page["status"] == "ok" and links:
                seen = {url, page.get("final_url", url)}
                related = []
                for link in links[:3]:
                    target = normalize_url(link)
                    if (
                        target in seen
                        or urlsplit(target).netloc != urlsplit(url).netloc
                    ):
                        continue
                    seen.add(target)
                    child = read(target).copy()
                    child.pop("related_urls", None)
                    related.append(child)
                page["related_pages"] = related
        pages.append({**page, "competitor_id": competitor["id"]})
        if on_page:
            on_page(pages[-1])
    return pages
