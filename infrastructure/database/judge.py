"""One private pilot per admission. Owner binding and quotas share the queue transaction."""

from infrastructure import rate_limits
from infrastructure.ai_queries.cloud import CONFIG, COST

from . import _digest, _get, _patch

_ACTIVE = """SELECT a.audit_id FROM geolab_audits a JOIN geolab_judges j ON j.audit_id=a.audit_id
    WHERE a.status IN ('queued','running') OR (a.status='paused' AND a.error_code='cloud_poll')"""
MAX_RUNS = 50
_READ_FAILURES = {"batch_mismatch", "invalid_response", "collection_timeout"}


def can_collect(audit):
    """Only reopen an interrupted read, never a dispatch or a model call."""
    batches = audit.get("batches", {})
    return (
        audit["status"] == "paused"
        and audit["stage"] == "7"
        and audit.get("error_code") in _READ_FAILURES
        and audit.get("config") == CONFIG
        and bool(audit.get("cloud_fence"))
        and not audit.get("cloud_pending")
        and not audit.get("cloud_collection_closed")
        and not audit.get("cloud_outputs")
        and audit.get("cloud_resumes", 0) < 2
        and len(audit.get("attempts", [])) == COST["survey"]
        and batches.keys() == {p + ":1" for p in CONFIG["providers"]}
        and all(
            b.get("id") and b["state"] in {"submitted", "received"}
            for b in batches.values()
        )
        and any(b["state"] == "submitted" for b in batches.values())
    )


class Rejected(Exception):
    """No job was admitted."""


class Judges:
    def __init__(self, store, services, *, max_runs=MAX_RUNS, per_user=2):
        if not 1 <= max_runs <= MAX_RUNS or not 1 <= per_user <= MAX_RUNS:
            raise ValueError("invalid limits")
        self.store, self.services = store, services
        self.max_runs, self.per_user = max_runs, per_user
        with store._db.transaction(write=True) as run:
            run("""CREATE TABLE IF NOT EXISTS geolab_judges (
                audit_id TEXT PRIMARY KEY NOT NULL REFERENCES geolab_audits(audit_id),
                owner_hash TEXT NOT NULL, request_hash TEXT UNIQUE NOT NULL)""")
            run("CREATE TABLE IF NOT EXISTS geolab_stop (id INTEGER PRIMARY KEY)")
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

    def start(self, owner, key, url):
        fingerprint = _digest("judge/" + owner + "/" + key)
        with self.store._db.transaction(write=True) as run:
            row = run(
                "SELECT audit_id FROM geolab_judges WHERE owner_hash=? AND request_hash=?",
                (_digest(owner), fingerprint),
            ).fetchone()
            if row:
                audit = _get(run, row["audit_id"])
                if audit["url"] != url:
                    raise Rejected("conflict")
                return audit
            if self._stopped(run):
                raise Rejected("stopped")
            if not self.services.olostep_enabled() or not self.services.generate:
                raise Rejected("unavailable")
            if run(_ACTIVE).fetchone():
                raise Rejected("busy")
            counts = run(
                """SELECT COUNT(*) AS n, SUM(CASE WHEN owner_hash=? THEN 1 ELSE 0 END) AS personal
                            FROM geolab_judges""",
                (_digest(owner),),
            ).fetchone()
            used = rate_limits.usage(run)
            if counts["n"] >= self.max_runs or any(
                used.get(k, 0) + cost > self.services.limits.get(k, 0)
                for k, cost in COST.items()
            ):
                raise Rejected("budget_exhausted")
            if (counts["personal"] or 0) >= self.per_user:
                raise Rejected("user_limit")
            audit = self.store._insert_in(
                run, fingerprint, {"url": url, "config": CONFIG, "mode": "manual"}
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
            if run(_ACTIVE).fetchone():
                raise Rejected("busy")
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
            if self._stopped(run) or run(_ACTIVE).fetchone():
                raise Rejected("busy")
            row = run(
                """SELECT a.stage, a.status, a.error_code, a.metadata FROM geolab_audits a
                   JOIN geolab_judges j ON j.audit_id = a.audit_id
                   WHERE a.audit_id = ? AND j.owner_hash = ?
                   AND a.status = 'paused' AND a.error_code = 'awaiting_offer'""",
                (uid, _digest(owner)),
            ).fetchone()
            if not row:
                raise Rejected("conflict")
            _patch(run, uid, row, dict(selection, status="queued", error_code=None))

    def active(self):
        with self.store._db.transaction() as run:
            if self._stopped(run):
                return None
            row = run(_ACTIVE).fetchone()
            return row["audit_id"] if row else None

    def finished(self):
        with self.store._db.transaction() as run:
            return [
                r["audit_id"]
                for r in run("""SELECT a.audit_id FROM geolab_audits a
                 JOIN geolab_judges j ON j.audit_id=a.audit_id WHERE a.status IN ('done','partial')
                 ORDER BY a.created_ns""")
            ]
