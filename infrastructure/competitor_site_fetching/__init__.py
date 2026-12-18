"""Network part of stage 9. Only fetch URLs provided by competitor extraction."""

from collections.abc import Callable

from infrastructure.site_scraping import page_error
from infrastructure.url_intake import normalize_url


def fetch_competitor_pages(
    competitors: list[dict],
    fetch: Callable[[str], dict],
    *,
    on_page: Callable[[dict], None] | None = None,
) -> list[dict]:
    """Fetch once per canonical URL, keeping each competitor's own reference."""
    cache = {}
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
            # The caller owns quota reservations. Propagate its stop signal.
            if url not in cache:
                cache[url] = fetch(url)
            page = cache[url]
        pages.append({**page, "competitor_id": competitor["id"]})
        if on_page:
            on_page(pages[-1])
    return pages
