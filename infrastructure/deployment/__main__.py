"""Run from the repository root with python -m infrastructure.deployment."""

from __future__ import annotations

import importlib
import logging
import os
import re
import secrets
import signal
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from waitress import create_server

from infrastructure.api.planning import STAGES
from infrastructure.api.runner import Services, Worker
from infrastructure.api.web import MAX_IMPORT, create_app
from infrastructure.database import Store
from infrastructure.integrations import codex
from infrastructure.site_scraping import fetch_page


def limit(name, default, maximum):
    value = int(os.getenv("GEOLAB_" + name, default))
    if not 0 <= value <= maximum:
        raise ValueError(f"{name} must be between 0 and {maximum}")
    return value


def configure(*, local):
    """Only explicit operator configuration enables any outbound service."""
    module = os.getenv("GEOLAB_BUSINESS_MODULE")
    use_skills = os.getenv("GEOLAB_PLANNING_SKILLS") == "1"
    partial_skills = os.getenv("GEOLAB_PLANNING_SKILLS") == "3-4"
    use_skills = use_skills or partial_skills
    if not local and (module or use_skills or os.getenv("GEOLAB_FETCH") == "1"):
        raise ValueError("use an offline import for public reports")
    business = None
    if module:
        if not re.fullmatch(r"business_logic(?:\.[a-zA-Z_]\w*)*", module):
            raise ValueError("use a local module under business_logic")
        business = importlib.import_module(module)
        # A team module may ship one stage at a time. A missing stage pauses
        # at the same JSON handoff the operator can already use.
        callbacks = {
            name
            for name in ("plan", "competitors", "report")
            if callable(getattr(business, name, None))
        }
        if not callbacks:
            raise ValueError("missing business callbacks")
        if use_skills and "plan" in callbacks:
            raise ValueError("choose one planning implementation")

    limits = {
        "pages": limit("PAGE_LIMIT", 60, 1000),
        "survey": limit("ATTEMPT_LIMIT", 120, 1000),
        "analysis": limit("CODEX_CALLS", 0, 100),
        "olostep": limit("OLOSTEP_CREDITS", 0, 1000),
        "grok": limit("GROK_CALLS", 0, 120),
    }
    skills = None
    if use_skills:
        if limits["analysis"] < (2 if partial_skills else 3):
            raise ValueError("reserve one analysis call for each planning instruction")
        base = Path(__file__).resolve().parents[2] / "business_logic"
        folders = ("offer_identification", "jtbd_analysis", "prompt_generation")
        skills = {}
        for step, folder in zip(STAGES, folders, strict=True):
            if step == "prompts" and partial_skills:
                break
            path = base / folder / "SKILL.md"
            if (
                not path.is_file()
                or not (task := path.read_text(encoding="utf-8")).strip()
            ):
                raise ValueError(f"missing planning skill in {folder}")
            skills[step] = task
    if limits["analysis"] and (not local or not (business or skills)):
        raise ValueError("Codex requires a local operator and a business module")
    until = 0
    key = ""
    if limits["olostep"]:
        if not local:
            raise ValueError("Olostep is local-only")
        until = int(os.getenv("GEOLAB_OLOSTEP_UNTIL", "0"))
        key = os.getenv("OLOSTEP_API_KEY", "")
        if (
            not key
            or os.getenv("GEOLAB_OLOSTEP_FREE_VERIFIED") != "1"
            or not time.time() < until <= time.time() + 7200
        ):
            raise ValueError(
                "verify cardless Free, no auto-refill and an expiry within two hours"
            )
    elif os.getenv("GEOLAB_OLOSTEP_READ_ONLY") == "1":
        if not local or not os.getenv("OLOSTEP_API_KEY"):
            raise ValueError("read-only batch retrieval requires a local key")
        key = os.environ["OLOSTEP_API_KEY"]
    grok_key, grok_until = "", 0
    if limits["grok"]:
        grok_until = int(os.getenv("GEOLAB_GROK_UNTIL", "0"))
        grok_key = os.getenv("XAI_API_KEY", "")
        if (
            not local
            or not grok_key
            or os.getenv("GEOLAB_GROK_FREE_VERIFIED") != "1"
            or not time.time() < grok_until <= time.time() + 7200
        ):
            raise ValueError(
                "Grok requires a local key, verified no-overage credits and expiry within two hours"
            )
    if module == "business_logic" and use_skills and not partial_skills:
        from infrastructure.api.team import Team

        business = Team(business, comparison=business.comparison, planning_skills=skills)
    return Services(
        grok_key=grok_key,
        grok_until=grok_until,
        business=business,
        planning_skills=skills,
        choose_offer=local,
        fetch=fetch_page if os.getenv("GEOLAB_FETCH") == "1" else None,
        generate=codex.generate if limits["analysis"] else None,
        olostep_key=key,
        olostep_until=until,
        limits=limits,
    )


def local_secret(path: Path):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise ValueError("operator key must be a private regular file (0600)")
        return path.read_text().strip()
    with os.fdopen(fd, "w") as stream:
        secret = secrets.token_urlsafe(32)
        stream.write(secret)
    return secret


@contextmanager
def worker_lock(dsn):
    """Cold-start recovery must never interrupt a different active worker."""
    if dsn.startswith(("postgresql://", "postgres://", "service=")):
        # The Postgres lock lives on the Store connection.
        yield
    else:
        import fcntl

        path = Path(dsn).resolve()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with Path(str(path) + ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("another worker is active") from None
            yield


def main():
    os.umask(0o077)
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("infrastructure.api.runner").setLevel(logging.INFO)
    mode = os.getenv("GEOLAB_MODE", "local")
    if mode == "cloud":
        from .cloud import main as serve_cloud

        return serve_cloud()
    if mode == "reports":
        from .render import main as serve_reports

        return serve_reports()
    if mode != "local":
        raise ValueError("unknown deployment mode")
    port = int(os.getenv("PORT", "8766"))
    public = os.getenv("GEOLAB_PUBLIC") == "1"
    if not 1 <= port <= 65535:
        raise ValueError("invalid port")
    if public:
        host = "0.0.0.0"
        origin = os.environ["GEOLAB_ORIGIN"]
        if urlsplit(origin).scheme != "https":
            raise ValueError("public origin must be HTTPS")
        secret = os.environ["GEOLAB_OPERATOR_SECRET"]
        dsn = os.environ["DATABASE_URL"]
        if not dsn.startswith(("postgresql://", "postgres://")):
            raise ValueError("use private PostgreSQL for public mode")
        from psycopg.conninfo import conninfo_to_dict

        if conninfo_to_dict(dsn).get("sslmode") not in {
            "require",
            "verify-ca",
            "verify-full",
        }:
            raise ValueError("PostgreSQL requires TLS")
    else:
        host = "127.0.0.1"
        origin = f"http://{host}:{port}"
        secret = os.getenv("GEOLAB_OPERATOR_SECRET") or local_secret(
            Path("runs/operator.key")
        )
        dsn = os.getenv("GEOLAB_DSN", "runs/geolab.sqlite")
    services = configure(local=not public)
    with worker_lock(dsn):
        store = Store(dsn)
        worker = Worker(store, services)
        app = create_app(store, worker, secret=secret, origin=origin)
        server = create_server(
            app,
            host=host,
            port=port,
            threads=4,
            max_request_body_size=MAX_IMPORT + 1,
            expose_tracebacks=False,
            channel_timeout=30,
            ident="GeoLab",
        )
        worker.start()
        print(f"GeoLab is listening at {origin}", flush=True)
        if not public:
            print(f"English demo (fictional data, no key): {origin}/demo", flush=True)
        if not public and not os.getenv("GEOLAB_OPERATOR_SECRET"):
            print(
                "Local operator key: runs/operator.key (on macOS: pbcopy < runs/operator.key)",
                flush=True,
            )

        def terminate(*_):
            services.halted.set()
            # Waitress drains the active HTTP requests on SystemExit.
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        try:
            server.run()
        finally:
            worker.close()
            server.close()
            store.close()


if __name__ == "__main__":
    main()
