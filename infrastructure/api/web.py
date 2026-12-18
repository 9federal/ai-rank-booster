"""One origin for the operator UI and the explicitly published, read-only view."""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, render_template, request
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from infrastructure.ai_queries import PROVIDERS, build_attempts, normalize_answer
from infrastructure.answer_storage import attempt_log
from infrastructure.database import Conflict, Stopped, Store, can_resume
from infrastructure.integrations import olostep
from infrastructure.report_storage_and_delivery import blueprint, build_snapshot
from infrastructure.url_intake import normalize_url

from . import planning, sample
from .contracts import handoff
from .runner import BATCH_PROVIDERS, DEFAULT_CONFIG, Worker, batch_items, batch_key

SESSION_TTL = 4 * 3600
MAX_IMPORT = 8 * 1024 * 1024
KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _unique_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate_field")
    return value


def body(*allowed):
    if request.mimetype != "application/json":
        abort(415)
    try:
        data = json.loads(
            request.get_data().decode("utf-8"), object_pairs_hook=_unique_pairs
        )
        # Reject unpaired surrogates, NaN and nested NULs before persistence.
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if b"\\u0000" in encoded:
            abort(400)
    except (ValueError, RecursionError):
        abort(400)
    if not isinstance(data, dict) or data.keys() - set(allowed):
        abort(400)
    return data


def progress(audit):
    answers = audit["answers"]
    return {
        "planned": len(audit.get("attempts", [])),
        "completed": len(answers),
        "ok": sum(a["status"] == "ok" for a in answers),
    }


def _config(value):
    if not isinstance(value, dict) or value.keys() - {"providers", "repeats", "depth"}:
        abort(400)
    if "depth" in value and type(value["depth"]) is not int:
        raise ValueError("depth_mismatch")
    config = {**DEFAULT_CONFIG, **value}
    build_attempts([{"id": "preview", "text": "preview"}], **config)
    return config


def _equal(left, right):
    return isinstance(left, str) and secrets.compare_digest(
        left.encode(), right.encode()
    )


def create_app(store: Store, worker: Worker, *, secret: str, origin: str) -> Flask:
    host = urlsplit(origin)
    local = host.scheme == "http" and host.hostname in {"127.0.0.1", "localhost"}
    if (
        not secret
        or len(secret.strip()) < 24
        or (not local and host.scheme != "https")
        or not host.hostname
        or host.username is not None
        or host.path
        or host.query
        or host.fragment
    ):
        raise ValueError("invalid server origin or operator secret")
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    app.config.update(MAX_CONTENT_LENGTH=512 * 1024, TRUSTED_HOSTS=[host.hostname])
    app.json.ensure_ascii = False
    services = worker.services
    sessions = {}
    failed_logins = deque()
    session_lock = threading.Lock()
    writes = threading.Lock()
    cookie = "__Host-geolab"

    def session_id():
        # Cookies are not port-scoped. Avoid sending a local operator token to
        # unrelated servers listening on other localhost ports.
        if local:
            auth = request.headers.get("Authorization", "")
            return auth[7:] if auth.startswith("Bearer ") else ""
        return request.cookies.get(cookie, "")

    def csrf_token():
        sid = session_id()
        with session_lock:
            info = sessions.get(sid)
            if info and info[0] > time.monotonic():
                return info[1]
            sessions.pop(sid, None)
        return None

    @app.before_request
    def guard():
        if request.host.lower() != host.netloc.lower():
            abort(400)
        if not request.path.startswith("/api/"):
            return
        if (
            request.method not in {"GET", "HEAD"}
            and request.headers.get("Origin") != origin
        ):
            abort(403)
        if request.endpoint in {"login", "session_info"}:
            return
        token = csrf_token()
        if not token:
            abort(401)
        if request.method not in {"GET", "HEAD"} and not _equal(
            request.headers.get("X-CSRF-Token"), token
        ):
            abort(403)

    @app.after_request
    def protect(response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "X-Robots-Tag": "noindex, nofollow",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'none'; style-src 'self'; img-src 'self' data:; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
                    + (
                        "script-src 'none'; connect-src 'none'"
                        if request.path.startswith("/r/") or request.path == "/demo"
                        else "script-src 'self'; connect-src 'self'"
                    )
                ),
            }
        )
        return response

    @app.errorhandler(Exception)
    def handle_error(error):
        if isinstance(error, HTTPException):
            return {"error": error.name.lower().replace(" ", "_")}, error.code
        if isinstance(error, (Conflict, Stopped)):
            return {"error": "conflict"}, 409
        if isinstance(error, ValidationError):
            fields = error.errors(
                include_input=False, include_context=False, include_url=False
            )
            location = ".".join(str(item) for item in fields[0]["loc"])[:128]
            return {"error": "invalid_input", "detail": location}, 422
        if isinstance(error, ValueError):
            code = str(error)
            return {
                "error": code
                if re.fullmatch(r"[a-z_]{1,50}", code)
                else "invalid_input"
            }, 422
        app.logger.error("Request failed: %s", type(error).__name__)
        return {"error": "internal_error"}, 500

    @app.get("/")
    def home():
        return render_template("index.html", local=local)

    @app.get("/demo")
    def demo():
        if not local:
            abort(404)
        from infrastructure.deployment.demo import render_demo

        return render_demo()

    @app.get("/healthz")
    def health():
        if not worker.thread.is_alive():
            return {"status": "worker_unavailable"}, 503
        store.usage()
        return {"status": "ready"}

    def session_payload(token):
        if not token:
            return {"authenticated": False, "local": local, "csrf": None}
        return {
            "authenticated": True,
            "local": local,
            "csrf": token,
            "business_enabled": bool(services.planning_skills) or callable(getattr(services.business, "plan", None)),
            "fetch_enabled": services.fetch is not None,
            "sample_url": sample.URL,
            "live_stopped": services.halted.is_set(),
            "olostep_enabled": services.olostep_enabled(),
            "olostep_read_only": services.olostep_enabled(read_only=True),
            "grok_enabled": services.grok_enabled(),
            "providers": list(PROVIDERS),
            "limits": services.limits,
            "usage": store.usage(),
        }

    @app.get("/api/session")
    def session_info():
        return session_payload(csrf_token())

    @app.post("/api/login")
    def login():
        supplied = body("secret").get("secret")
        now = time.monotonic()
        sid, token = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with session_lock:
            while failed_logins and failed_logins[0] < now - 60:
                failed_logins.popleft()
            if len(failed_logins) >= 10:
                abort(429)
            if not _equal(supplied, secret):
                failed_logins.append(now)
                abort(401)
            for k, (expiry, _) in list(sessions.items()):
                if expiry < now or k == session_id():
                    del sessions[k]
            if len(sessions) >= 32:
                sessions.pop(next(iter(sessions)))
            sessions[sid] = (now + SESSION_TTL, token)
        if local:
            return {**session_payload(token), "token": sid}
        response = jsonify(session_payload(token))
        response.set_cookie(
            cookie,
            sid,
            httponly=True,
            secure=True,
            samesite="Strict",
            max_age=SESSION_TTL,
            path="/",
        )
        return response

    @app.post("/api/logout")
    def logout():
        with session_lock:
            sessions.pop(session_id(), None)
        response = jsonify(authenticated=False)
        if not local:
            response.delete_cookie(
                cookie, secure=True, httponly=True, samesite="Strict"
            )
        return response

    def read(audit_id):
        row = store.get(audit_id)
        if not row:
            abort(404)
        return row

    def accepted(audit_id, status="queued"):
        worker.wake.set()
        return {"audit_id": audit_id, "status": status}, 202

    def request_key():
        key = request.headers.get("Idempotency-Key", "")
        if not KEY.fullmatch(key):
            abort(app.make_response(({"error": "idempotency_key_required"}, 400)))
        return key

    @app.post("/api/import")
    def import_audit():
        from .check_contract import InvalidAudit, validate_audit

        key = request_key()
        request.max_content_length = MAX_IMPORT
        try:
            data = validate_audit(body("audit").get("audit"))
        except InvalidAudit as exc:
            return {"error": "invalid_audit", "detail": str(exc)}, 422
        # A completed run can travel to a separate read-only deployment. Never
        # restore queued work, credentials, provider commands or reservations.
        with writes:
            row = store.import_audit(key, data)
        return {"audit_id": row["audit_id"], "status": row["status"]}, 200

    @app.post("/api/start")
    def start():
        key = request_key()
        data = body("url", "config", "mode")
        url = normalize_url(data.get("url"))
        mode = data.get("mode", "fixture" if url == sample.URL else "manual")
        config = _config(data.get("config", {}))
        if mode == "fixture":
            if url != sample.URL or config != DEFAULT_CONFIG:
                return {"error": "fixture_mismatch"}, 422
        elif mode == "manual":
            if not services.fetch or services.halted.is_set():
                return {"error": "fetch_disabled"}, 403
        else:
            abort(400)
        row = store.create(key, url, config, mode)
        return accepted(row["audit_id"], row["status"])

    @app.get("/api/audits")
    def recent():
        return {"audits": store.recent()}

    @app.get("/api/audits/<audit_id>")
    def audit(audit_id):
        row = read(audit_id)
        if "plan" in row:
            row["survey_estimate"] = planning.estimate(
                row["plan"]["questions"], row["config"]
            )
        return {
            **row,
            "attempt_log": attempt_log(row),
            "progress": progress(row),
            "can_resume": can_resume(row) and not services.halted.is_set(),
        }

    @app.get("/api/audits/<audit_id>/handoff")
    def business_input(audit_id):
        row = read(audit_id)
        stage = row.get("error_code")
        if row["status"] != "paused" or stage not in (
            "awaiting_competitors",
            "awaiting_report",
        ):
            abort(409)
        fields = ["audit_id", "plan", "answers"]
        if stage == "awaiting_report":
            fields += ["competitors", "pages"]
            if "comparison" in row:
                fields.append("comparison")
        else:
            row["plan"]["offer"] = planning.competitor_offer(row["plan"])
        return {key: row[key] for key in fields}

    @app.post("/api/live/stop")
    def halt():
        body()
        with writes:
            services.halted.set()
            store.freeze_pending()
        return {"live_stopped": True}

    @app.post("/api/audits/<audit_id>/resume")
    def resume(audit_id):
        body()
        with writes:
            read(audit_id)
            if services.halted.is_set() or not store.resume_manual(audit_id):
                abort(409)
        return accepted(audit_id)

    @app.post("/api/audits/<audit_id>/stop")
    def stop(audit_id):
        body()
        with writes:
            read(audit_id)
            if not store.stop(audit_id):
                abort(409)
        return {"status": "paused", "error_code": "operator_stop"}

    def expecting(audit_id, step):
        row = read(audit_id)
        if (
            row["status"] != "paused"
            or row.get("error_code") != "awaiting_" + step
            or row["mode"] != "manual"
        ):
            abort(409)
        return row

    @app.get("/api/audits/<audit_id>/planning-input")
    def planning_data(audit_id):
        row = read(audit_id)
        step = planning.next_step(row)
        if row.get("error_code") != "awaiting_" + planning.WAITING[step]:
            abort(409)
        return planning.planning_input(row)

    @app.post("/api/audits/<audit_id>/review-jobs")
    def review_jobs(audit_id):
        body()
        with writes:
            row = expecting(audit_id, "prompts")
            if (
                "plan" in row
                or "attempts" in row
                or not store.requeue(
                    audit_id,
                    expected="awaiting_prompts",
                    review_jobs=True,
                    manual_planning=True,
                    planning_error=None,
                )
            ):
                abort(409)
        return accepted(audit_id)

    @app.post("/api/audits/<audit_id>/inputs/<step>")
    def inputs(audit_id, step):
        if step == "offer":
            payload = body("offer_id")
            with writes:
                row = expecting(audit_id, step)
                fields = planning.select_offer(row, payload.get("offer_id"))
                if not store.requeue(audit_id, expected="awaiting_offer", **fields):
                    abort(409)
            return accepted(audit_id)
        if step in planning.STAGES:
            payload = body("data", "run_id")
            if payload.get("run_id") != audit_id:
                return {"error": "run_mismatch"}, 409
            expected = planning.WAITING[step]
            with writes:
                row = expecting(audit_id, expected)
                fields = planning.checkpoint(row, step, payload.get("data"))
                if not store.requeue(
                    audit_id,
                    expected="awaiting_" + expected,
                    planning_error=None,
                    **fields,
                ):
                    abort(409)
            return accepted(audit_id)
        data = body("data")
        if step not in {"plan", "competitors", "report"}:
            abort(404)
        with writes:
            row = expecting(audit_id, step)
            result = handoff(step, data.get("data"), row)
            if step == "plan":
                planning.validate_scope(result, row["config"])
            if not store.requeue(
                audit_id,
                expected="awaiting_" + step,
                planning_error=None,
                **{step: result},
            ):
                abort(409)
        return accepted(audit_id)

    @app.post("/api/audits/<audit_id>/answers/<attempt_id>")
    def answer(audit_id, attempt_id):
        data = body(
            "status",
            "text",
            "sources",
            "error_code",
            "id",
            "question_id",
            "repeat",
            "provider",
        )
        with writes:
            row = read(audit_id)
            attempt = next(
                (a for a in row.get("attempts", []) if a["id"] == attempt_id), None
            )
            if not attempt:
                abort(404)
            value = {**normalize_answer(attempt, data), "origin": "manual"}
            previous = next((a for a in row["answers"] if a["id"] == attempt_id), None)
            if previous is not None:
                if previous != value:
                    abort(409)
            else:
                expecting(audit_id, "answers")
                if batch_key(attempt) in row.get(
                    "batches", {}
                ) or attempt_id in row.get("grok_dispatches", {}):
                    abort(409)
                if store.save_answer(audit_id, value, requeue_when_complete=True):
                    return accepted(audit_id)
                row = read(audit_id)
        return {
            "audit_id": audit_id,
            "status": row["status"],
            "progress": progress(row),
        }

    @app.post("/api/audits/<audit_id>/grok/<attempt_id>")
    def ask_grok(audit_id, attempt_id):
        body()
        with writes:
            row = expecting(audit_id, "answers")
            if not services.grok_enabled():
                return {"error": "grok_disabled"}, 403
            if not any(
                a["id"] == attempt_id and a["provider"] == "grok"
                for a in row["attempts"]
            ):
                abort(404)
            if attempt_id in row.get("grok_dispatches", {}) or any(
                a["id"] == attempt_id for a in row["answers"]
            ):
                abort(409)
            if store.usage().get("grok", 0) >= services.limits["grok"]:
                return {"error": "quota_grok"}, 409
            if not store.requeue(audit_id, grok_job=attempt_id):
                abort(409)
        return accepted(audit_id)

    @app.post("/api/audits/<audit_id>/batches/<provider>/<int:repeat>/<operation>")
    def batch(audit_id, provider, repeat, operation):
        if provider not in BATCH_PROVIDERS or operation not in {
            "estimate",
            "submit",
            "collect",
        }:
            abort(404)
        data = body("credits")
        with writes:
            row = expecting(audit_id, "answers")
            group = f"{provider}:{repeat}"
            items = batch_items(row, group)
            if not items:
                abort(404)
            cost = olostep.credits(provider, len(items))
            if operation == "estimate":
                return {
                    "credits": cost,
                    "questions": len(items),
                    "enabled": services.olostep_enabled(),
                }
            if not services.olostep_enabled(read_only=operation == "collect"):
                return {"error": "olostep_disabled"}, 403
            entry = row.get("batches", {}).get(group)
            if operation == "submit":
                if type(data.get("credits")) is not int or data["credits"] != cost:
                    return {"error": "confirm_estimate"}, 422
                if entry or any(batch_key(a) == group for a in row["answers"]):
                    abort(409)
            elif not entry or entry["state"] != "submitted":
                abort(409)
            job = {
                "operation": operation,
                "provider": provider,
                "repeat": repeat,
                "credits": cost,
            }
            if not store.requeue(audit_id, batch_job=job):
                abort(409)
        return accepted(audit_id)

    def select_snapshot(audit_id, data):
        if "answer_ids" not in data:
            abort(400)
        row = read(audit_id)
        if row["status"] not in {"done", "partial"}:
            abort(409)
        return build_snapshot(row, data["answer_ids"])

    @app.post("/api/audits/<audit_id>/export")
    def export(audit_id):
        from infrastructure.report_storage_and_delivery import offline_html

        return {"html": offline_html(select_snapshot(audit_id, body("answer_ids")))}

    @app.post("/api/audits/<audit_id>/unpublish")
    def unpublish(audit_id):
        body()
        read(audit_id)
        return {"revoked": store.revoke_audit(audit_id)}

    @app.post("/api/audits/<audit_id>/publish")
    def publish(audit_id):
        data = body("answer_ids", "ttl")
        ttl = data.get("ttl", 3600)
        if type(ttl) is not int or not 1 <= ttl <= 86400:
            abort(400)
        snapshot = select_snapshot(audit_id, data)
        token = store.publish(audit_id, snapshot, ttl)
        return {"share_id": token, "url": "/r/" + token, "ttl": ttl}, 201

    @app.post("/api/shares/<token>/revoke")
    def revoke(token):
        body()
        if not store.revoke(token):
            abort(404)
        return {"revoked": True}

    @app.get("/r/<token>")
    def public(token):
        snapshot = store.snapshot(token)
        if not snapshot:
            abort(404)
        return render_template("report.html", snapshot=snapshot)

    return app
