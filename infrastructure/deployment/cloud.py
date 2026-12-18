"""One Render Free web service, a fenced worker and a private PostgreSQL database."""

import logging
import os
import re
import signal
import sqlite3
import threading
import time
from contextlib import closing

import psycopg
from waitress import create_server

import business_logic
from infrastructure.ai_queries.cloud import COST, CloudWorker
from infrastructure.api.judge import create_judge_app
from infrastructure.api.runner import Services
from infrastructure.api.team import Team
from infrastructure.database import Store
from infrastructure.database.judge import MAX_RUNS, Judges
from infrastructure.integrations import cloud_ai
from infrastructure.site_scraping import fetch_page

from .render import private_dsn


def settings(env):
    origin = env.get("RENDER_EXTERNAL_URL", "")
    secret = env.get("GEOLAB_OPERATOR_SECRET", "")
    port = env.get("PORT", "")
    if (
        env.get("GEOLAB_MODE") != "cloud"
        or not re.fullmatch(r"https://[a-z0-9-]+\.onrender\.com", origin)
        or len(secret.strip()) < 32
        or not port.isdecimal()
        or not 1 <= int(port) <= 65535
    ):
        raise ValueError("invalid cloud deployment")
    if any(
        env.get(k)
        for k in (
            "GEOLAB_CODEX_CALLS",
            "GEOLAB_BUSINESS_MODULE",
            "GEOLAB_DSN",
            "XAI_API_KEY",
            "OPENAI_API_KEY",
            "GEOLAB_PUBLIC",
        )
    ):
        raise ValueError("do not combine local, report-only and judge settings")
    return origin, secret, int(port), private_dsn(env.get("DATABASE_URL", ""))


def configure(env):
    """Unverified or expired accounts leave the demo and completed reports available."""
    halted = threading.Event()
    kwargs = {"cloud": True, "halted": halted}
    key = env.get("OLOSTEP_API_KEY", "")
    until = env.get("GEOLAB_FREE_UNTIL", "")
    if (
        env.get("GEOLAB_OLOSTEP_FREE_VERIFIED") != "1"
        or env.get("GEOLAB_OPENROUTER_FREE_VERIFIED") != "1"
        or not key
        or not until.isdecimal()
        or len(until) > 10
        or not time.time() < int(until) <= time.time() + 86400
    ):
        return Services(**kwargs)
    try:
        generate = cloud_ai.create_generator(
            api_key=env.get("OPENROUTER_API_KEY", ""),
            model=cloud_ai.MODEL,
            free_verified=True,
            verified_until=int(until),
            halted=halted.is_set,
        )
    except ValueError:
        return Services(**kwargs)
    return Services(
        **kwargs,
        business=Team(business_logic),
        fetch=fetch_page,
        generate=generate,
        olostep_key=key,
        olostep_until=int(until),
        limits={kind: count * MAX_RUNS for kind, count in COST.items()},
    )


def supervise(judges, closing_event):
    """Serve the demo during a rolling deploy while the previous instance drains."""
    worker = CloudWorker(judges.store, judges.services)
    locked = False
    while not closing_event.is_set():
        try:
            if not locked:
                judges.store.acquire_worker_lock()
                locked = True
            if judges.services.olostep_enabled(read_only=True):
                uid = judges.active()
                if uid and worker.run_once(uid):
                    row = judges.store.get(uid)
                    if row["status"] in {"paused", "failed"} and row.get(
                        "error_code"
                    ) not in {"cloud_poll", "awaiting_offer"}:
                        code = row.get("error_code")
                        # Do not log URLs, provider text, IDs, keys or exceptions.
                        reason = (
                            code
                            if code
                            in {
                                "analysis_unavailable",
                                "page_unavailable",
                                "operation_unknown",
                                "submission_unknown",
                                "collection_timeout",
                                "batch_mismatch",
                                "invalid_response",
                                "unauthorized",
                                "billing_unverified",
                                "quota_exceeded",
                                "awaiting_plan",
                                "awaiting_jobs",
                                "awaiting_prompts",
                                "invalid_stage_data",
                                "no_usable_answers",
                                "stage_failed",
                                "live_stopped",
                                "credits_unavailable",
                                "insufficient_credits",
                            }
                            else "unavailable"
                        )
                        # Only fixed validation codes may leave a private checkpoint.
                        detail = row.get("planning_error")
                        if reason in {"awaiting_plan", "awaiting_jobs", "awaiting_prompts"} and detail in (
                            "quote_mismatch", "missing_quotes", "missing_brand",
                            "no_offers", "missing_language", "ambiguous_geography",
                            "missing_geography", "invalid_source_refs", "no_jobs",
                            "product_in_question", "brand_in_question", "domain_in_question",
                            "question_geography_mismatch", "feature_combination_review",
                            "invalid_prompt_types", "invalid_prompt_id", "duplicate_id",
                            "invalid_stage_data",
                        ):
                            reason += "/" + detail
                        logging.getLogger(__name__).warning(
                            "Judge stopped at stage %s (%s)", row["stage"], reason
                        )
        except (RuntimeError, ConnectionError, sqlite3.Error, psycopg.Error) as exc:
            # Store reconnection must reacquire its advisory lock. No HTTP replay.
            logging.getLogger(__name__).warning(
                "Cloud worker waiting (%s)", type(exc).__name__
            )
        closing_event.wait(1)


def main():
    origin, secret, port, dsn = settings(os.environ)
    services = configure(os.environ)
    with closing(Store(dsn)) as store:
        judges = Judges(store, services)
        for reason, count in judges.collection_failures().items():
            logging.getLogger(__name__).warning(
                "Unfinished surveys at startup: %d (%s)", count, reason
            )
        app = create_judge_app(judges, origin, secret)
        server = create_server(
            app,
            host="0.0.0.0",
            port=port,
            threads=4,
            max_request_body_size=4097,
            expose_tracebacks=False,
            channel_timeout=30,
            ident="GeoLab",
        )
        shutdown = threading.Event()
        thread = threading.Thread(
            target=supervise, args=(judges, shutdown), daemon=True, name="judge-worker"
        )

        def terminate(*_):
            shutdown.set()
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        thread.start()
        try:
            server.run()
        finally:
            shutdown.set()
            server.close()
            thread.join(12)


if __name__ == "__main__":
    main()
