"""Stage 2. Bounded, read-only retrieval shared with stage 9."""

import json
import subprocess
import sys
from pathlib import Path

from infrastructure.url_intake import normalize_url

TIMEOUT_SECONDS = 12


class PageError(Exception):
    """Expected failure with a short, public-safe code."""


def page_error(url: str | None, code: str) -> dict:
    return {"url": url, "status": "error", "text": None, "error_code": code}


def fetch_page(url: str) -> dict:
    """Fetch once. The result always identifies the original requested URL."""
    try:
        target = normalize_url(url)
    except ValueError:
        return page_error(None, "invalid_url")

    # A socket timeout alone cannot stop a stalled resolver, slow trickle of
    # bytes or expensive HTML parse. A disposable process bounds all three.
    # Pass no provider tokens, proxy settings or URL in the command line.
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-s", "-m", "infrastructure.site_scraping._worker"],
            cwd=Path(__file__).resolve().parents[2],
            env={},
            input=target.encode("ascii"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            check=True,
        )
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return page_error(target, "timeout")
    except (OSError, subprocess.SubprocessError, ValueError):
        return page_error(target, "fetch_failed")
