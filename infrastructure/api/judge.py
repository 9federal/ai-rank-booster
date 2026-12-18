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

from infrastructure.ai_queries.cloud import (
    CONFIG,
    LIVE_NAMES,
    budget,
    live_config,
    question_limit,
)
from infrastructure.ai_queries.research_plan import targets
from infrastructure.database.judge import Rejected, can_collect
from infrastructure.integrations import cloud_ai, research_olostep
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
_PROVIDERS = {
    "chatgpt_search": "ChatGPT Search",
    "google_ai_overviews": "Google AI Overviews",
    "grok": "Grok",
}
_MESSAGES = {
    "page_unavailable": "We couldn’t read this page. Try a public product page that opens without signing in.",
    "awaiting_plan": "We couldn’t verify a product on this page. Try a specific product or service page.",
    "awaiting_jobs": "We couldn’t identify a buyer’s goal. Try a page with more detail about the product.",
    "awaiting_prompts": "The buyer questions didn’t pass our checks. Try a more specific product page.",
    "analysis_unavailable": "The analysis model is unavailable. Try again later or explore the saved demo.",
    "submission_unknown": "A service didn’t confirm the request. We stopped to avoid sending the questions twice.",
    "operation_unknown": "We lost contact with a service and stopped to avoid repeating the request.",
    "no_usable_answers": "Neither service returned a usable answer. There’s no recommendation rate to show.",
    "live_stopped": "Live audits are paused. You can still explore the saved demo.",
    "quota_exceeded": "The survey allowance has run out. You can still explore the saved demo.",
}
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


def _failure_message(audit, recoverable):
    if recoverable:
        return "We couldn’t verify all the results. Check the saved requests again without resending your questions."
    code = audit.get("error_code")
    if code in _MESSAGES:
        return _MESSAGES[code]
    if audit["stage"] == "7":
        return "We couldn’t verify the survey results. We’ve kept your saved answers and stopped collection."
    if audit["stage"] in {"8", "9", "11-14"}:
        return "We couldn’t verify the analysis against the answers. Your survey results are saved."
    return "We couldn’t finish this audit. You can still explore the saved demo."


def depth_options():
    for depth, name in enumerate(LIVE_NAMES, 1):
        config = live_config(depth)
        cost = budget(config)
        yield {
            "depth": depth,
            "name": name,
            "questions": question_limit(config),
            "attempts": cost["survey"],
            "credits": cost["olostep"],
        }
    count = sum(targets(5).values())
    engines = research_olostep.ENGINES
    yield {
        "depth": 5,
        "name": "Research 5",
        "questions": count,
        "attempts": count * 2 * len(engines),
        "credits": count * 2 * sum(engine[2] for engine in engines.values()),
    }


def progress(audit):
    uid = audit["audit_id"]
    status = audit["status"]
    if status == "paused" and audit.get("error_code") == "awaiting_offer":
        return {
            "id": uid,
            "status": "choosing",
            "stage": "product",
            "offers": [
                {
                    "id": o["offer_id"],
                    "name": o["name"] or o["category"] or o["offer_id"],
                }
                for o in audit["extraction"]["offers"]
            ],
        }
    if status in {"partial", "done"}:
        status = "done"
    elif status == "paused":
        status = "running" if audit.get("error_code") == "cloud_poll" else "failed"
    config = audit.get("config", CONFIG)
    questions = (
        len(audit["plan"]["questions"]) if "plan" in audit else question_limit(config)
    )
    providers = []
    for provider in config["providers"]:
        states = [
            audit.get("batches", {}).get(f"{provider}:{i}", {}).get("state", "waiting")
            for i in range(1, config["repeats"] + 1)
        ]
        state = next((s for s in states if s != "received"), "received")
        results = [a for a in audit["answers"] if a["provider"] == provider]
        providers.append(
            {
                "name": _PROVIDERS[provider],
                "state": state,
                "planned": questions * config["repeats"],
                "completed": len(results),
                "usable": sum(a["status"] == "ok" for a in results),
            }
        )
    recoverable = bool(can_collect(audit))
    return {
        "id": uid,
        "status": status,
        "stage": _STAGES.get(audit["stage"], "reading"),
        "completed": len(audit["answers"]),
        "planned": sum(p["planned"] for p in providers),
        "questions": questions,
        "depth": config.get("depth", 1),
        "providers": providers,
        "step": audit["stage"],
        "model": cloud_ai.MODEL.split("/")[-1].split(":")[0].upper().replace("-", " "),
        "competitors": len(audit.get("competitors", [])),
        "pages": len(audit.get("pages", [])),
        "can_resume": recoverable,
        "message": _failure_message(audit, recoverable) if status == "failed" else None,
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

    def audit_status(row):
        if row["status"] == "review_requested":
            return row
        result = progress(row)
        if row["status"] == "queued":
            result["queue_position"] = judges.position(row["audit_id"])
        return result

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
        owner = visitor()
        saved = (
            [
                {
                    "id": a["audit_id"],
                    "host": urlsplit(a["url"]).hostname,
                    "completed": len(a["answers"]),
                }
                for a in judges.recoverable(owner)
            ]
            if owner
            else []
        )
        response = make_response(
            render_template("judge.html", recoverable=saved, depths=depth_options())
        )
        if not owner:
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
        data = body("url", "depth")
        try:
            url = normalize_url(data.get("url"))
            parts = urlsplit(url)
            if parts.query or parts.hostname == urlsplit(origin).hostname:
                raise ValueError
        except ValueError:
            return {"error": "invalid_url"}, 422
        try:
            row = judges.start(owner, key, url, data.get("depth", 1))
        except Rejected as exc:
            code = str(exc)
            return {"error": code}, {
                "busy": 409,
                "conflict": 409,
                "user_limit": 429,
                "review_limit": 429,
                "invalid_depth": 422,
                "budget_exhausted": 429,
            }.get(code, 503)
        return audit_status(row), 202

    @app.get("/judge/audits/<uid>")
    def status(uid):
        return audit_status(private_audit(uid))

    @app.post("/judge/audits/<uid>/resume")
    def resume(uid):
        if request.headers.get("Origin") != origin:
            abort(403)
        body()
        private_audit(uid)
        try:
            judges.resume_collection(visitor(), uid)
        except Rejected as exc:
            return {"error": str(exc)}, 503 if str(exc) == "unavailable" else 409
        return audit_status(private_audit(uid)), 202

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
        # Retain alternative names privately for the last check before dispatch.
        choice["sibling_offers"] = [
            {"name": o["name"], "category": o["category"]}
            for o in row["extraction"]["offers"]
            if o["offer_id"] != choice["selected_offer"]
        ]
        try:
            judges.choose(visitor(), uid, choice)
        except Rejected as exc:
            return {"error": str(exc)}, 409
        return audit_status(private_audit(uid)), 202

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

    @app.get("/internal/research-requests")
    def research_requests():
        admin()
        return {"requests": judges.research_requests()}

    @app.get("/internal/completed/<uid>")
    def backup(uid):
        admin()
        if uid not in judges.finished():
            abort(404)
        return validate_audit(judges.store.get(uid))

    return app
