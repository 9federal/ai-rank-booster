"""Private judge admissions. Owner binding, queue slots and budgets share a lock."""

import json
import secrets
import time

from infrastructure import rate_limits
from infrastructure.ai_queries.cloud import budget, groups, live_config

from . import _digest, _get, _patch, _running

_ACTIVE = """SELECT a.audit_id FROM geolab_audits a JOIN geolab_judges j ON j.audit_id=a.audit_id
    WHERE a.status IN ('queued','running') OR (a.status='paused' AND a.error_code='cloud_poll')"""
MAX_RUNS = 50
MAX_ACTIVE = 5
MAX_REVIEWS_PER_SESSION = 2
_QUEUE = (
    _ACTIVE
    + """ ORDER BY CASE a.status WHEN 'running' THEN 0
    WHEN 'paused' THEN 1 ELSE 2 END, a.created_ns, a.audit_id"""
)
_READ_FAILURES = {"batch_mismatch", "invalid_response", "collection_timeout"}


def can_collect(audit):
    """Only reopen an interrupted read, never a dispatch or a model call."""
    batches = audit.get("batches", {})
    config = audit.get("config", {})
    try:
        if config != live_config(config.get("depth")):
            return False
    except ValueError:
        return False
    return (
        audit["status"] == "paused"
        and audit["stage"] == "7"
        and audit.get("error_code") in _READ_FAILURES
        and bool(audit.get("cloud_fence"))
        and not audit.get("cloud_pending")
        and not audit.get("cloud_collection_closed")
        and not audit.get("cloud_outputs")
        and audit.get("cloud_resumes", 0) < 2
        and len(audit.get("attempts", []))
        == budget(config, len(audit["plan"]["questions"]) if "plan" in audit else None)[
            "survey"
        ]
        and batches.keys() == {group for group, _, _ in groups(config)}
        and all(
            b.get("id") and b["state"] in {"submitted", "received"}
            for b in batches.values()
        )
        and any(b["state"] == "submitted" for b in batches.values())
    )


def claim_question_retry(store, uid, fence, limit):
    """Keep enough model calls for every admitted audit, including its report."""
    with store._db.transaction(write=True) as run:
        row = _running(run, uid)
        current = json.loads(row["metadata"])
        if (
            row["stage"] != "5"
            or current.get("cloud_prompt_retry")
            or "attempts" in current
        ):
            return False
        needed = rate_limits.usage(run).get("analysis", 0) + 1
        for item in run(
            "SELECT config, metadata FROM geolab_audits WHERE audit_id IN ("
            + _ACTIVE
            + ")"
        ):
            metadata = json.loads(item["metadata"])
            total = budget(json.loads(item["config"]))["analysis"]
            total += int(bool(metadata.get("cloud_prompt_retry")))
            needed += max(0, total - metadata.get("cloud_calls", {}).get("analysis", 0))
        if needed > limit:
            return False
        _patch(
            run,
            uid,
            row,
            {"cloud_fence": fence, "cloud_prompt_retry": True, "cloud_outputs": []},
        )
        return True


class Rejected(Exception):
    """No job was admitted."""


class Judges:
    def __init__(
        self,
        store,
        services,
        *,
        max_runs=MAX_RUNS,
        per_user=MAX_RUNS,
        max_active=MAX_ACTIVE,
    ):
        if (
            not 1 <= max_runs <= MAX_RUNS
            or not 1 <= per_user <= MAX_RUNS
            or not 1 <= max_active <= MAX_ACTIVE
        ):
            raise ValueError("invalid limits")
        self.store, self.services = store, services
        self.max_runs, self.per_user = max_runs, per_user
        self.max_active = max_active
        with store._db.transaction(write=True) as run:
            run("""CREATE TABLE IF NOT EXISTS geolab_judges (
                audit_id TEXT PRIMARY KEY NOT NULL REFERENCES geolab_audits(audit_id),
                owner_hash TEXT NOT NULL, request_hash TEXT UNIQUE NOT NULL)""")
            run("CREATE TABLE IF NOT EXISTS geolab_stop (id INTEGER PRIMARY KEY)")
            run("""CREATE TABLE IF NOT EXISTS geolab_research_requests (
                id TEXT PRIMARY KEY NOT NULL, owner_hash TEXT NOT NULL,
                request_hash TEXT UNIQUE NOT NULL, url TEXT NOT NULL,
                created_ns BIGINT NOT NULL)""")
            if self._stopped(run):
                services.halted.set()

    def _stopped(self, run):
        return self.services.halted.is_set() or bool(
            run("SELECT id FROM geolab_stop").fetchone()
        )

    def stop(self):
        self.services.halted.set()
        with self.store._db.transaction(write=True) as run:
            run("INSERT INTO geolab_stop (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
            run(
                """UPDATE geolab_audits SET status='paused',error_code='live_stopped'
                   WHERE audit_id IN ("""
                + _ACTIVE
                + ")"
            )

    def _check_capacity(self, run, config, uid=None):
        """Include pending work without charging it twice after actual reservations."""
        active = run(
            "SELECT audit_id, config, metadata FROM geolab_audits WHERE audit_id IN ("
            + _ACTIVE
            + ")"
        ).fetchall()
        if len(active) >= self.max_active:
            raise Rejected("busy")
        used = rate_limits.usage(run)
        pending = [
            (
                row["audit_id"],
                json.loads(row["config"]),
                json.loads(row["metadata"]).get("cloud_prompt_retry"),
            )
            for row in active
        ]
        for audit_id, selected, retry in [*pending, (uid, config, False)]:
            reserved = (
                {
                    row["kind"]: row["amount"]
                    for row in run(
                        "SELECT kind, amount FROM geolab_reservations WHERE audit_id=?",
                        (audit_id,),
                    )
                }
                if audit_id
                else {}
            )
            for kind, amount in budget(selected).items():
                if kind == "analysis" and retry:
                    amount += 1
                used[kind] = used.get(kind, 0) + max(0, amount - reserved.get(kind, 0))
                if used[kind] > self.services.limits.get(kind, 0):
                    raise Rejected("budget_exhausted")

    def position(self, uid):
        with self.store._db.transaction() as run:
            return next(
                (i for i, row in enumerate(run(_QUEUE), 1) if row["audit_id"] == uid),
                None,
            )

    def research_requests(self):
        with self.store._db.transaction() as run:
            return [
                {
                    "id": row["id"],
                    "url": row["url"],
                    "depth": 5,
                    "created_at": row["created_ns"] // 1_000_000_000,
                }
                for row in run(
                    "SELECT id, url, created_ns FROM geolab_research_requests ORDER BY created_ns"
                )
            ]

    def _request_review(self, run, owner, fingerprint, url):
        # A review request has no audit row, provider schedule or worker entry.
        counts = run(
            """SELECT COUNT(*) AS n, SUM(CASE WHEN owner_hash=? THEN 1 ELSE 0 END) AS personal
               FROM geolab_research_requests""",
            (owner,),
        ).fetchone()
        if counts["n"] >= self.max_runs or (counts["personal"] or 0) >= min(
            self.per_user, MAX_REVIEWS_PER_SESSION
        ):
            raise Rejected("review_limit")
        uid = secrets.token_urlsafe(16)
        run(
            """INSERT INTO geolab_research_requests (id,owner_hash,request_hash,url,created_ns)
               VALUES (?,?,?,?,?)""",
            (uid, owner, fingerprint, url, time.time_ns()),
        )
        return {"id": uid, "status": "review_requested", "depth": 5}

    def start(self, owner, key, url, depth=1):
        if type(depth) is not int or not 1 <= depth <= 5:
            raise Rejected("invalid_depth")
        fingerprint = _digest("judge/" + owner + "/" + key)
        with self.store._db.transaction(write=True) as run:
            review = run(
                "SELECT id, url FROM geolab_research_requests WHERE owner_hash=? AND request_hash=?",
                (_digest(owner), fingerprint),
            ).fetchone()
            if review:
                if depth != 5 or review["url"] != url:
                    raise Rejected("conflict")
                return {"id": review["id"], "status": "review_requested", "depth": 5}
            row = run(
                "SELECT audit_id FROM geolab_judges WHERE owner_hash=? AND request_hash=?",
                (_digest(owner), fingerprint),
            ).fetchone()
            if row:
                audit = _get(run, row["audit_id"])
                if audit["url"] != url or audit["config"]["depth"] != depth:
                    raise Rejected("conflict")
                return audit
            if self._stopped(run):
                raise Rejected("stopped")
            if depth == 5:
                return self._request_review(run, _digest(owner), fingerprint, url)
            config = live_config(depth)
            if not self.services.olostep_enabled() or not self.services.generate:
                raise Rejected("unavailable")
            self._check_capacity(run, config)
            counts = run(
                """SELECT COUNT(*) AS n, SUM(CASE WHEN owner_hash=? THEN 1 ELSE 0 END) AS personal
                            FROM geolab_judges""",
                (_digest(owner),),
            ).fetchone()
            if counts["n"] >= self.max_runs:
                raise Rejected("budget_exhausted")
            if (counts["personal"] or 0) >= self.per_user:
                raise Rejected("user_limit")
            audit = self.store._insert_in(
                run, fingerprint, {"url": url, "config": config, "mode": "manual"}
            )
            run(
                "INSERT INTO geolab_judges (audit_id,owner_hash,request_hash) VALUES (?,?,?)",
                (audit["audit_id"], _digest(owner), fingerprint),
            )
            return audit

    def get(self, owner, uid):
        with self.store._db.transaction() as run:
            if run(
                "SELECT 1 FROM geolab_judges WHERE owner_hash=? AND audit_id=?",
                (_digest(owner), uid),
            ).fetchone():
                return _get(run, uid)

    def recoverable(self, owner):
        """Recover the visitor's receipts even if an old client cleared sessionStorage."""
        if not self.services.olostep_enabled() or not self.services.generate:
            return []
        with self.store._db.transaction() as run:
            candidates = run(
                """SELECT a.audit_id FROM geolab_audits a
                   JOIN geolab_judges j ON j.audit_id = a.audit_id
                   WHERE j.owner_hash = ? AND a.status = 'paused' AND a.stage = '7'
                   ORDER BY a.created_ns DESC""",
                (_digest(owner),),
            ).fetchall()
            return [
                audit
                for candidate in candidates
                if can_collect(audit := _get(run, candidate["audit_id"]))
            ]

    def collection_failures(self):
        """Return aggregate diagnostics for old workers that logged only 'unavailable'."""
        with self.store._db.transaction() as run:
            rows = run(
                """SELECT a.error_code, count(*) AS n FROM geolab_audits a
                   JOIN geolab_judges j ON j.audit_id = a.audit_id
                   WHERE a.stage = '7' AND a.status = 'paused' AND a.error_code <> 'cloud_poll'
                   GROUP BY a.error_code"""
            )
            return {
                r["error_code"]: r["n"]
                for r in rows
                if r["error_code"] in _READ_FAILURES | {"unauthorized", "live_stopped"}
            }

    def resume_collection(self, owner, uid):
        with self.store._db.transaction(write=True) as run:
            row = run(
                """SELECT a.stage, a.status, a.error_code, a.metadata FROM geolab_audits a
                   JOIN geolab_judges j ON j.audit_id = a.audit_id
                   WHERE a.audit_id = ? AND j.owner_hash = ?""",
                (uid, _digest(owner)),
            ).fetchone()
            if not row or not can_collect(audit := _get(run, uid)):
                raise Rejected("conflict")
            if (
                self._stopped(run)
                or not self.services.olostep_enabled()
                or not self.services.generate
            ):
                raise Rejected("unavailable")
            self._check_capacity(run, audit["config"], uid)
            # The worker revalidates the frozen schedule and both receipts before
            # collecting. Reuse its polling state so no new admission is needed.
            _patch(
                run,
                uid,
                row,
                {
                    "error_code": "cloud_poll",
                    "cloud_poll_at": 0,
                    "cloud_polls": 0,
                    "cloud_resumes": audit.get("cloud_resumes", 0) + 1,
                    "batch_error": None,
                    "batch_job": None,
                },
            )

    def choose(self, owner, uid, selection):
        """Re-admit only this visitor's paused audit, without creating another run."""
        with self.store._db.transaction(write=True) as run:
            if self._stopped(run):
                raise Rejected("busy")
            row = run(
                """SELECT a.stage, a.status, a.error_code, a.metadata, a.config FROM geolab_audits a
                   JOIN geolab_judges j ON j.audit_id = a.audit_id
                   WHERE a.audit_id = ? AND j.owner_hash = ?
                   AND a.status = 'paused' AND a.error_code = 'awaiting_offer'""",
                (uid, _digest(owner)),
            ).fetchone()
            if not row:
                raise Rejected("conflict")
            self._check_capacity(run, json.loads(row["config"]), uid)
            _patch(run, uid, row, dict(selection, status="queued", error_code=None))

    def active(self):
        with self.store._db.transaction() as run:
            if self._stopped(run):
                return None
            row = run(_QUEUE).fetchone()
            return row["audit_id"] if row else None

    def finished(self):
        with self.store._db.transaction() as run:
            return [
                r["audit_id"]
                for r in run("""SELECT a.audit_id FROM geolab_audits a
                 JOIN geolab_judges j ON j.audit_id=a.audit_id WHERE a.status IN ('done','partial')
                 ORDER BY a.created_ns""")
            ]
