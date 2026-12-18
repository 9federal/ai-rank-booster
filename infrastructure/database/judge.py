"""One private pilot per admission. Owner binding and quotas share the queue transaction."""

from infrastructure import rate_limits
from infrastructure.ai_queries.cloud import CONFIG, COST

from . import _digest, _get, _patch

_ACTIVE = """SELECT a.audit_id FROM geolab_audits a JOIN geolab_judges j ON j.audit_id=a.audit_id
    WHERE a.status IN ('queued','running') OR (a.status='paused' AND a.error_code='cloud_poll')"""
MAX_RUNS = 50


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
