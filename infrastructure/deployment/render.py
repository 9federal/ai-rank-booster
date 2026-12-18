"""Import and publish completed reports on Render without an audit worker."""

import os
import re
import signal
from contextlib import closing

from flask import abort, request
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from waitress import create_server

from infrastructure.api.runner import Services, Worker
from infrastructure.api.web import MAX_IMPORT, create_app
from infrastructure.database import Store

_WRITES = {
    "login",
    "logout",
    "import_audit",
    "publish",
    "revoke",
    "unpublish",
    "export",
}


def private_dsn(url):
    """Render provides a private single-label host and a generated credential."""
    try:
        params = conninfo_to_dict(url)
    except (ProgrammingError, ValueError):
        raise ValueError("invalid private PostgreSQL configuration") from None
    if (
        not url.startswith(("postgresql://", "postgres://"))
        or not re.fullmatch(r"dpg-[a-z0-9-]+", params.get("host", ""))
        or not all(params.get(k) for k in ("dbname", "user", "password"))
        or params.get("port", "5432") != "5432"
        or params.keys() - {"host", "port", "dbname", "user", "password", "sslmode"}
        or params.get("sslmode", "require") != "require"
    ):
        raise ValueError("expected an internal Render PostgreSQL URL with TLS")
    if "sslmode" in params:
        return url
    return url + ("&" if "?" in url else "?") + "sslmode=require"


def settings(env):
    origin = env.get("RENDER_EXTERNAL_URL", "")
    secret = env.get("GEOLAB_OPERATOR_SECRET", "")
    port = env.get("PORT", "")
    if (
        env.get("GEOLAB_MODE", "reports") != "reports"
        or env.get("GEOLAB_PUBLIC") != "1"
        or not re.fullmatch(r"https://[a-z0-9-]+\.onrender\.com", origin)
    ):
        raise ValueError("expected a public Render HTTPS origin")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("invalid Render port")
    if len(secret.strip()) < 24:
        raise ValueError("missing generated operator secret")
    if any(
        env.get(k)
        for k in (
            "XAI_API_KEY",
            "OLOSTEP_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
        )
    ) or any(
        name.startswith("GEOLAB_")
        and name not in {"GEOLAB_PUBLIC", "GEOLAB_OPERATOR_SECRET", "GEOLAB_MODE"}
        and value not in ("", "0")
        for name, value in env.items()
    ):
        raise ValueError("remove all live integrations from the report server")
    return origin, secret, int(port), private_dsn(env.get("DATABASE_URL", ""))


def report_app(store, origin, secret):
    # Never start the queue or take its advisory lock. Render starts a new
    # instance while its predecessor still serves the active deployment.
    services = Services(
        limits=dict.fromkeys(("pages", "survey", "analysis", "grok", "olostep"), 0)
    )
    app = create_app(store, Worker(store, services), secret=secret, origin=origin)

    @app.before_request
    def reports_only():
        if request.endpoint == "health":
            store.usage()
            return {"status": "ready"}
        if request.method not in {"GET", "HEAD"} and request.endpoint not in _WRITES:
            abort(403)

    return app


def main():
    origin, secret, port, dsn = settings(os.environ)
    with closing(Store(dsn)) as store:
        server = create_server(
            report_app(store, origin, secret),
            host="0.0.0.0",
            port=port,
            threads=4,
            max_request_body_size=MAX_IMPORT + 1,
            expose_tracebacks=False,
            channel_timeout=30,
            ident="GeoLab",
        )

        def terminate(*_):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        try:
            server.run()
        finally:
            server.close()


if __name__ == "__main__":
    main()
