"""Public judge surface. This app never registers the operator API or report history."""

import hmac
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    make_response,
    render_template,
    request,
    send_from_directory,
)
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException

from infrastructure.database.judge import Rejected
from infrastructure.report_storage_and_delivery import blueprint
from infrastructure.report_storage_and_delivery.prototypes.flow2.data import project
from infrastructure.url_intake import normalize_url

from . import sample, sample_budget
from .check_contract import example, validate_audit
from .planning import select_offer
from .web import KEY, body

_COOKIE = "__Host-geolab-judge"
_DESIGN = (
    Path(__file__).resolve().parents[1] / "report_storage_and_delivery" / "prototypes"
)
_LIFETIME = 7 * 86400
_STAGES = {
    "1": "reading",
    "2": "reading",
    "3-5": "product",
    "3": "product",
    "4": "product",
    "5": "questions",
    "6": "collecting",
    "7": "collecting",
    "8": "competitors",
    "9": "competitors",
    "11-14": "report",
    "14": "report",
}


def progress(audit):
    uid = audit["audit_id"]
    status = audit["status"]
    if status == "paused" and audit.get("error_code") == "awaiting_offer":
        return {
            "id": uid, "status": "choosing", "stage": "product",
            "offers": [
                {"id": o["offer_id"], "name": o["name"] or o["category"] or o["offer_id"]}
                for o in audit["extraction"]["offers"]
            ],
        }
    if status in {"partial", "done"}:
        status = "done"
    elif status == "paused":
        status = "running" if audit.get("error_code") == "cloud_poll" else "failed"
    return {
        "id": uid,
        "status": status,
        "stage": _STAGES.get(audit["stage"], "reading"),
        "completed": len(audit["answers"]),
        "planned": 12,
        "error": "unavailable" if status == "failed" else None,
        "report_url": f"/judge/audits/{uid}/report" if status == "done" else None,
    }


def create_judge_app(judges, origin, secret):
    if len(secret.strip()) < 32 or not re.fullmatch(
        r"https://[a-z0-9.-]+(?::[0-9]+)?", origin
    ):
        raise ValueError("expected HTTPS and a private judge secret")
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    app.config.update(
        MAX_CONTENT_LENGTH=4096, TRUSTED_HOSTS=[urlsplit(origin).hostname]
    )
    signer = URLSafeTimedSerializer(secret, salt="geolab-judge-v1")
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True

    def visitor():
        try:
            return signer.loads(request.cookies.get(_COOKIE, ""), max_age=_LIFETIME)
        except BadData:
            return None

    def private_audit(uid):
        owner = visitor()
        row = judges.get(owner, uid) if owner else None
        if not row:
            abort(404)
        return row

    def admin():
        supplied = request.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(supplied, ("Bearer " + secret).encode()):
            abort(404)

    @app.before_request
    def static_scope():
        if request.endpoint == "static" and request.view_args["filename"] not in {
            "judge.js",
            "judge.css",
        }:
            abort(404)
        if (
            request.endpoint == "delivery.static"
            and request.view_args["filename"] != "report.css"
        ):
            abort(404)

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "Cache-Control": "no-store, private",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "X-Robots-Tag": "noindex, nofollow, noarchive",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                "Strict-Transport-Security": "max-age=31536000",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            }
        )
        return response

    @app.errorhandler(Exception)
    def failed(exc):
        if isinstance(exc, HTTPException):
            return {
                "error": "not_found" if exc.code == 404 else "invalid_request"
            }, exc.code
        app.logger.error("Judge request failed (%s)", type(exc).__name__)
        return {"error": "unavailable"}, 503

    @app.get("/")
    def landing():
        response = make_response(render_template("judge.html"))
        if not visitor():
            response.set_cookie(
                _COOKIE,
                signer.dumps(secrets.token_urlsafe(32)),
                max_age=_LIFETIME,
                httponly=True,
                secure=True,
                samesite="Strict",
                path="/",
            )
        return response

    @app.get("/flow2/<filename>")
    def flow_asset(filename):
        if filename in {"flow.css", "responsive.css", "icons.js", "model.js", "ui.js"}:
            return send_from_directory(_DESIGN / "flow2", filename)
        if filename in {"font.css", "latin.woff2", "OFL.txt"}:
            return send_from_directory(_DESIGN / "fonts" / "instrument-sans", filename)
        abort(404)

    @app.get("/demo")
    def demo():
        scenario = request.args.get("scenario", "time")
        if scenario not in {"time", "budget"}:
            abort(404)
        budget = scenario == "budget"
        audit = example(sample_budget if budget else sample)
        # Hand-checked memberships for the two fictional fixtures only.
        all_ok = ["a1", "a2", "a3", "a6"]
        rival = ["a1", "a2", "a6"]
        audit["report_evidence"] = {
            "Kursraum": {
                "mentioned": all_ok if budget else ["a1", "a2", "a3"],
                "recommended": all_ok if budget else ["a1", "a3"],
                "first": all_ok if budget else ["a3"],
                "cited": all_ok if budget else ["a2", "a3"],
            },
            "Abendwerk": {
                "mentioned": rival,
                "recommended": [] if budget else rival,
                "first": [] if budget else rival,
                "cited": ["a1", "a6"],
            },
        }
        sources = {p["url"]: p["text"] for p in (audit["page"], *audit["pages"])}
        return render_template(
            "judge_report.html",
            snapshot=project(audit) | {"scenario": scenario, "excerpts": sources},
        )

    @app.get("/healthz")
    def health():
        judges.store.usage()
        return {"status": "ready"}

    @app.post("/judge/audits")
    def start():
        owner = visitor()
        if not owner or request.headers.get("Origin") != origin:
            abort(403)
        key = request.headers.get("Idempotency-Key", "")
        if not KEY.fullmatch(key):
            abort(400)
        data = body("url")
        try:
            url = normalize_url(data.get("url"))
            parts = urlsplit(url)
            if parts.query or parts.hostname == urlsplit(origin).hostname:
                raise ValueError
        except ValueError:
            return {"error": "invalid_url"}, 422
        try:
            row = judges.start(owner, key, url)
        except Rejected as exc:
            code = str(exc)
            return {"error": code}, {
                "busy": 409,
                "conflict": 409,
                "user_limit": 429,
                "budget_exhausted": 429,
            }.get(code, 503)
        return progress(row), 202

    @app.get("/judge/audits/<uid>")
    def status(uid):
        return progress(private_audit(uid))

    @app.post("/judge/audits/<uid>/offer")
    def choose_offer(uid):
        if request.headers.get("Origin") != origin:
            abort(403)
        row = private_audit(uid)
        if row.get("error_code") != "awaiting_offer":
            abort(409)
        data = body("offer_id")
        try:
            choice = select_offer(row, data.get("offer_id"))
        except ValueError:
            abort(422)
        try:
            judges.choose(visitor(), uid, choice)
        except Rejected as exc:
            return {"error": str(exc)}, 409
        return progress(private_audit(uid)), 202

    @app.get("/judge/audits/<uid>/report")
    def report(uid):
        row = private_audit(uid)
        if row["status"] not in ("done", "partial"):
            abort(409)
        return render_template("judge_report.html", snapshot=project(row))

    @app.post("/internal/stop")
    def stop():
        admin()
        body()
        judges.stop()
        return {"stopped": True}

    @app.get("/internal/completed")
    def completed():
        admin()
        return {"ids": judges.finished(), "usage": judges.store.usage()}

    @app.get("/internal/completed/<uid>")
    def backup(uid):
        admin()
        if uid not in judges.finished():
            abort(404)
        return validate_audit(judges.store.get(uid))

    return app
