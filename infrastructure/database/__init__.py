"""Transactional audit queue, quota ledger, response log and published snapshots."""

import hashlib
import json
import secrets
import time

from infrastructure import answer_storage, rate_limits
from infrastructure.answer_storage import Conflict
from infrastructure.rate_limits import QuotaExceeded

from .connection import Database

__all__ = ["Conflict", "QuotaExceeded", "Stopped", "Store", "can_resume"]


class Stopped(Exception):
    """The audit is no longer in a state that permits this operation."""


_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS geolab_audits (
        audit_id TEXT PRIMARY KEY NOT NULL,
        request_hash TEXT UNIQUE NOT NULL,
        url TEXT NOT NULL,
        config TEXT NOT NULL,
        mode TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN
            ('queued', 'running', 'paused', 'failed', 'done', 'partial')),
        stage TEXT NOT NULL,
        error_code TEXT,
        created_ns BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        metadata TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS geolab_queue ON geolab_audits(status, created_ns)",
    """CREATE UNIQUE INDEX IF NOT EXISTS geolab_single_runner
       ON geolab_audits(status) WHERE status = 'running'""",
    answer_storage.SCHEMA,
    rate_limits.SCHEMA,
    """
    CREATE TABLE IF NOT EXISTS geolab_snapshots (
        token_hash TEXT PRIMARY KEY NOT NULL,
        audit_id TEXT NOT NULL REFERENCES geolab_audits(audit_id),
        expires_at BIGINT NOT NULL,
        payload TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS geolab_snapshot_audit ON geolab_snapshots(audit_id)",
)

_IMMUTABLE = {
    "schema_version",
    "audit_id",
    "url",
    "config",
    "mode",
    "created_at",
    "updated_at",
    "answers",
    "attempt_log",
    "imported_from",
}

_IMPORT_METADATA = ("page", "plan", "attempts", "competitors", "pages", "report")
_RESUMABLE = {
    "interrupted",
    "operator_stop",
    "analysis_unavailable",
    "invalid_stage_data",
    "stage_failed",
    "quota_analysis",
    "quota_pages",
    "quota_survey",
    "live_stopped",
    "fetch_disabled",
}


def can_resume(row: dict) -> bool:
    """A missing receipt can hide a paid POST. Never replay or bypass that group."""
    batches = row.get("batches", {})
    return (
        row.get("status") == "paused"
        and row.get("error_code") in _RESUMABLE
        and all(
            call.get("state") == "received"
            for call in row.get("grok_dispatches", {}).values()
        )
        and isinstance(batches, dict)
        and all(
            isinstance(batch, dict) and batch.get("state") in ("submitted", "received")
            for batch in batches.values()
        )
    )


def _encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


def _summary(row) -> dict:
    return {
        "audit_id": row["audit_id"],
        "url": row["url"],
        "mode": row["mode"],
        "status": row["status"],
        "stage": row["stage"],
        "created_at": row["created_ns"] // 1_000_000_000,
    }


def _get(execute, audit_id: str) -> dict | None:
    row = execute(
        "SELECT * FROM geolab_audits WHERE audit_id = ?", (audit_id,)
    ).fetchone()
    if row is None:
        return None
    data = json.loads(row["metadata"])
    data.update(
        _summary(row),
        schema_version=1,
        updated_at=row["updated_at"],
        config=json.loads(row["config"]),
        answers=answer_storage.read_answers(execute, audit_id),
    )
    if row["error_code"] is not None:
        data["error_code"] = row["error_code"]
    return data


def _patch(execute, audit_id, row, fields):
    if fields.keys() & _IMMUTABLE:
        raise ValueError("use the dedicated operation for immutable audit fields")
    metadata = json.loads(row["metadata"])
    if "cloud_fence" in fields and fields["cloud_fence"] != metadata.get("cloud_fence"):
        # A previous cloud worker must not spend quota or overwrite a newer claim.
        raise Stopped()
    if "attempts" in metadata:
        # A retry cannot rewrite the plan, its links or an existing attempt.
        # The only upgrade fills in the missing text of old v1 schedules.
        for key in ("plan", "attempts"):
            if key not in fields or _encode(fields[key]) == _encode(metadata.get(key)):
                continue
            if key == "attempts" and "plan" in metadata:
                upgraded = answer_storage.freeze_attempts(
                    metadata["plan"]["questions"], metadata["attempts"]
                )
                if _encode(fields[key]) == _encode(upgraded):
                    continue
            raise Conflict("attempt plan is immutable")
    elif "attempts" in fields and any("question_text" in a for a in fields["attempts"]):
        plan = fields.get("plan", metadata.get("plan", {}))
        fields["attempts"] = answer_storage.freeze_attempts(
            plan.get("questions", []), fields["attempts"]
        )
    status = fields.pop("status", row["status"])
    stage = fields.pop("stage", row["stage"])
    error_code = fields.pop("error_code", row["error_code"])
    metadata.update(fields)
    execute(
        """UPDATE geolab_audits SET status = ?, stage = ?, error_code = ?,
           metadata = ?, updated_at = ? WHERE audit_id = ?""",
        (status, stage, error_code, _encode(metadata), _now(), audit_id),
    )


def _state(execute, audit_id):
    return execute(
        "SELECT status, error_code, mode, metadata FROM geolab_audits WHERE audit_id = ?",
        (audit_id,),
    ).fetchone()


def _running(execute, audit_id):
    row = execute(
        """SELECT stage, status, error_code, metadata FROM geolab_audits
           WHERE audit_id = ? AND status = 'running'""",
        (audit_id,),
    ).fetchone()
    if not row:
        raise Stopped()
    return row


def _dispatching(execute, audit_id, group):
    row = execute(
        """SELECT metadata, error_code FROM geolab_audits
           WHERE audit_id = ? AND (status = 'running'
           OR (status = 'paused' AND error_code IN ('operator_stop','live_stopped')))""",
        (audit_id,),
    ).fetchone()
    if not row:
        raise Stopped()
    metadata = json.loads(row["metadata"])
    if row["error_code"] == "live_stopped" and "cloud_fence" not in metadata:
        raise Stopped()
    batches = metadata.get("batches")
    batch = batches.get(group) if isinstance(batches, dict) else None
    if (
        not isinstance(batch, dict)
        or batch.get("state") != "dispatching"
        or "id" in batch
    ):
        raise Conflict("batch is not in flight")
    return metadata, batch


def _finish_dispatch(execute, audit_id, metadata):
    metadata["batch_job"] = None
    execute(
        "UPDATE geolab_audits SET metadata = ?, updated_at = ? WHERE audit_id = ?",
        (_encode(metadata), _now(), audit_id),
    )


class Store:
    """One synchronous worker and concurrent readers, with durable state transitions.

    Instantiate once per service and call recover once on cold start before
    starting the worker. Constructing another Store must not cancel active work.
    """

    def __init__(self, dsn: str):
        self._db = Database(dsn)
        try:
            with self._db.transaction(write=True) as execute:
                for sql in _SCHEMA:
                    execute(sql)
        except Exception:
            self.close()
            raise

    def close(self):
        self._db.close()

    def acquire_worker_lock(self) -> None:
        """Hold the PostgreSQL worker lock until close. SQLite uses deployment's file lock."""
        self._db.acquire_worker_lock()

    def create(self, key: str, url: str, config: dict, mode: str) -> dict:
        return self._insert_audit(key, {"url": url, "config": config, "mode": mode})

    def import_audit(self, key: str, audit: dict) -> dict:
        """Store a normalized, contract-checked v1 result without ever enqueueing it."""
        if (
            type(audit.get("schema_version")) is not int
            or audit["schema_version"] != 1
            or audit.get("status") not in ("done", "partial")
            or audit.get("mode") not in ("fixture", "manual")
            or not isinstance(audit.get("audit_id"), str)
            or not audit["audit_id"].strip()
        ):
            raise ValueError("expected a completed v1 audit")
        # Never restore worker state, quota checkpoints or source timestamps.
        fields = ("url", "config", "mode", "status", "answers", *_IMPORT_METADATA)
        if not audit.keys() >= set(fields) or not isinstance(audit["answers"], list):
            raise ValueError("expected a normalized audit")
        inputs = {field: audit[field] for field in fields}
        if any("question_text" in a for a in inputs["attempts"]):
            inputs["attempts"] = answer_storage.freeze_attempts(
                inputs["plan"]["questions"], inputs["attempts"]
            )
        inputs["imported_from"] = audit["audit_id"]
        return self._insert_audit(key, inputs)

    def _insert_audit(self, key: str, inputs: dict) -> dict:
        with self._db.transaction(write=True) as execute:
            return self._insert_in(execute, key, inputs)

    @staticmethod
    def _insert_in(execute, key: str, inputs: dict) -> dict:
        """Share a transaction with the cloud admission check and owner binding."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("idempotency key required")
        fingerprint = _digest(key)
        imported = "imported_from" in inputs
        row = execute(
            "SELECT audit_id FROM geolab_audits WHERE request_hash = ?",
            (fingerprint,),
        ).fetchone()
        if row:
            prior = _get(execute, row["audit_id"])
            if imported != ("imported_from" in prior):
                raise Conflict("idempotency key reused with different input")
            previous = {field: prior[field] for field in inputs}
            if imported and any("question_text" in a for a in inputs["attempts"]):
                # A retry of a pre-upgrade v1 import has the same inputs.
                # Compare using its own plan without rewriting past evidence.
                previous["attempts"] = answer_storage.freeze_attempts(
                    previous["plan"]["questions"], previous["attempts"]
                )
            if _encode(inputs) != _encode(previous):
                raise Conflict("idempotency key reused with different input")
            return prior

        audit_id = secrets.token_urlsafe(16)
        metadata = {}
        if imported:
            metadata = {field: inputs[field] for field in _IMPORT_METADATA}
            metadata["imported_from"] = inputs["imported_from"]
        execute(
            """INSERT INTO geolab_audits
               (audit_id, request_hash, url, config, mode, status, stage,
                created_ns, updated_at, metadata)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                audit_id,
                fingerprint,
                inputs["url"],
                _encode(inputs["config"]),
                inputs["mode"],
                inputs.get("status", "queued"),
                "14" if imported else "1",
                time.time_ns(),
                _now(),
                _encode(metadata),
            ),
        )
        for answer in inputs.get("answers", []):
            answer_storage.append_answer(execute, audit_id, answer)
        saved = _get(execute, audit_id)
        if imported and len(saved["answers"]) != len(inputs["answers"]):
            raise Conflict("duplicate answer in import")
        return saved

    def get(self, audit_id: str) -> dict | None:
        with self._db.transaction() as execute:
            return _get(execute, audit_id)

    def recent(self, limit=20) -> list[dict]:
        if type(limit) is not int or limit < 0:
            raise ValueError("invalid history limit")
        with self._db.transaction() as execute:
            rows = execute(
                """SELECT audit_id, url, mode, status, stage, created_ns
                   FROM geolab_audits ORDER BY created_ns DESC, audit_id DESC LIMIT ?""",
                (limit,),
            )
            return [_summary(row) for row in rows]

    def claim(self) -> dict | None:
        with self._db.transaction(write=True) as execute:
            row = execute(
                """SELECT audit_id FROM geolab_audits WHERE status = 'queued'
                   AND NOT EXISTS (SELECT 1 FROM geolab_audits WHERE status = 'running')
                   ORDER BY created_ns, audit_id LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            audit_id = row["audit_id"]
            execute(
                "UPDATE geolab_audits SET status = 'running', updated_at = ? WHERE audit_id = ?",
                (_now(), audit_id),
            )
            return _get(execute, audit_id)

    def claim_cloud(self, audit_id: str, now: int) -> dict | None:
        """Claim only the judge-selected run. The caller owns the worker lock."""
        with self._db.transaction(write=True) as execute:
            row = execute(
                """SELECT status, error_code, metadata FROM geolab_audits
                   WHERE audit_id = ? AND mode = 'manual'
                   AND (status IN ('queued', 'running') OR
                        (status = 'paused' AND error_code IN ('cloud_poll', 'interrupted')))
                   AND NOT EXISTS (SELECT 1 FROM geolab_audits
                                   WHERE status = 'running' AND audit_id <> ?)""",
                (audit_id, audit_id),
            ).fetchone()
            if not row:
                return None
            metadata = json.loads(row["metadata"])
            if row["status"] == "queued":
                if metadata and not (
                    "cloud_fence" in metadata and "selected_offer" in metadata
                    and "attempts" not in metadata and "jtbd" not in metadata
                ):
                    return None  # Never take over a requeued operator command.
            elif "cloud_fence" not in metadata:
                return None
            if row["error_code"] == "cloud_poll" and metadata["cloud_poll_at"] > now:
                return None
            metadata["cloud_fence"] = metadata.get("cloud_fence", 0) + 1
            execute(
                """UPDATE geolab_audits SET status = 'running', error_code = NULL,
                   metadata = ?, updated_at = ? WHERE audit_id = ?""",
                (_encode(metadata), _now(), audit_id),
            )
            return _get(execute, audit_id)

    def update(self, audit_id: str, **fields) -> None:
        with self._db.transaction(write=True) as execute:
            row = _running(execute, audit_id)
            if fields.get("status", "running") not in {
                "running",
                "paused",
                "failed",
                "partial",
                "done",
            }:
                raise ValueError("invalid transition")
            _patch(execute, audit_id, row, fields)

    def save_answer(
        self,
        audit_id: str,
        answer: dict,
        *,
        in_flight=False,
        requeue_when_complete=False,
    ) -> bool:
        """Return True only when the last manual answer atomically requeued the audit."""
        with self._db.transaction(write=True) as execute:
            row = _state(execute, audit_id)
            if not row:
                raise Stopped()
            paused = row["status"] == "paused"
            manual = paused and row["error_code"] == "awaiting_answers"
            metadata = json.loads(row["metadata"])
            stopped = paused and (
                row["error_code"] == "operator_stop"
                or (row["error_code"] == "live_stopped" and "cloud_fence" in metadata)
            )
            if requeue_when_complete and not manual:
                raise Conflict("audit no longer accepting manual answers")
            if not (row["status"] == "running" or manual or (stopped and in_flight)):
                raise Stopped()
            group = f"{answer.get('provider')}:{answer.get('repeat')}"
            if answer.get("id") in metadata.get("grok_dispatches", {}):
                raise Conflict("attempt assigned to Grok")
            batch = metadata.get("batches", {}).get(group)
            if requeue_when_complete and batch is not None:
                raise Conflict("attempt assigned to a provider batch")
            attempts = metadata.get("attempts", [])
            if attempts and "question_text" in attempts[0]:
                answer_storage.check_observation(attempts, answer, row["mode"], batch)
            answer_storage.append_answer(execute, audit_id, answer)
            if requeue_when_complete and answer_storage.all_received(
                execute, audit_id, metadata.get("attempts", [])
            ):
                execute(
                    """UPDATE geolab_audits SET status = 'queued', error_code = NULL,
                       updated_at = ? WHERE audit_id = ?""",
                    (_now(), audit_id),
                )
                return True
            execute(
                "UPDATE geolab_audits SET updated_at = ? WHERE audit_id = ?",
                (_now(), audit_id),
            )
            return False

    def finish_grok(
        self, audit_id, attempt_id, *, answer=None, blocked=None, unknown=None
    ):
        """Complete a reserved call atomically, including after an operator stop."""
        if sum(x is not None for x in (answer, blocked, unknown)) != 1:
            raise ValueError("invalid_dispatch")
        with self._db.transaction(write=True) as execute:
            row = _state(execute, audit_id)
            if not row or not (
                row["status"] == "running"
                or (row["status"] == "paused" and row["error_code"] == "operator_stop")
            ):
                raise Stopped()
            metadata = json.loads(row["metadata"])
            calls = metadata.get("grok_dispatches", {})
            if calls.get(attempt_id, {}).get("state") != "sending":
                raise Conflict("missing Grok reservation")
            if blocked:
                if not rate_limits.release_preflight(
                    execute, audit_id, 1, len(calls), kind="grok"
                ):
                    raise Conflict("missing Grok quota")
                del calls[attempt_id]
            elif unknown:
                calls[attempt_id]["state"] = "unknown"
            else:
                if answer.get("id") != attempt_id or answer.get("provider") != "grok":
                    raise Conflict("wrong Grok slot")
                answer_storage.check_observation(
                    metadata["attempts"], answer, row["mode"], None, grok=True
                )
                answer_storage.append_answer(execute, audit_id, answer)
                calls[attempt_id]["state"] = "received"
            metadata["grok_error"] = blocked or unknown
            execute(
                "UPDATE geolab_audits SET metadata = ?, updated_at = ? WHERE audit_id = ?",
                (_encode(metadata), _now(), audit_id),
            )

    def record_batch_receipt(self, audit_id: str, group: str, batch_id: str) -> None:
        """Keep the upstream receipt even when the operator stopped an in-flight POST."""
        with self._db.transaction(write=True) as execute:
            metadata, batch = _dispatching(execute, audit_id, group)
            batch.update(state="submitted", id=batch_id)
            _finish_dispatch(execute, audit_id, metadata)

    def cancel_preflight(self, audit_id: str, group: str, reason: str) -> None:
        """Only for an adapter-certified rejection before the first POST."""
        with self._db.transaction(write=True) as execute:
            metadata, batch = _dispatching(execute, audit_id, group)
            batches = metadata["batches"]
            total = 0
            for item in batches.values():
                credits = item.get("credits") if isinstance(item, dict) else None
                if type(credits) is not int or credits < 1:
                    raise Conflict("invalid batch credits")
                total += credits
            if not rate_limits.release_preflight(
                execute, audit_id, batch["credits"], total
            ):
                raise Conflict("inconsistent batch reservation")
            del batches[group]
            metadata["batch_error"] = reason
            _finish_dispatch(execute, audit_id, metadata)

    def pause_unreserved_plan(self, audit_id: str) -> bool:
        """Return a linked plan to manual review after a failed survey reservation."""
        with self._db.transaction(write=True) as execute:
            row = _running(execute, audit_id)
            metadata = json.loads(row["metadata"])
            if (
                row["stage"] != "6"
                or "offers" not in metadata.get("plan", {})
                or "attempts" in metadata
                or execute(
                    """SELECT 1 FROM geolab_reservations
                       WHERE audit_id = ? AND kind IN ('survey', 'olostep', 'grok')""",
                    (audit_id,),
                ).fetchone()
                or execute(
                    "SELECT 1 FROM geolab_answers WHERE audit_id = ?", (audit_id,)
                ).fetchone()
            ):
                return False
            staged = "extraction" in metadata and "jtbd" in metadata
            del metadata["plan"]
            metadata.update(manual_planning=True, planning_error="quota_survey")
            execute(
                """UPDATE geolab_audits SET status = 'paused', stage = ?, error_code = ?,
                   metadata = ?, updated_at = ? WHERE audit_id = ?""",
                (
                    "5" if staged else "3-5",
                    "awaiting_prompts" if staged else "awaiting_plan",
                    _encode(metadata),
                    _now(),
                    audit_id,
                ),
            )
            return True

    def requeue(self, audit_id: str, *, expected="awaiting_answers", **fields) -> bool:
        if expected not in {
            "awaiting_plan",
            "awaiting_offer",
            "awaiting_jobs",
            "awaiting_prompts",
            "awaiting_answers",
            "awaiting_competitors",
            "awaiting_report",
        }:
            return False
        with self._db.transaction(write=True) as execute:
            row = execute(
                """SELECT stage, status, error_code, metadata FROM geolab_audits
                   WHERE audit_id = ? AND status = 'paused' AND error_code = ?""",
                (audit_id, expected),
            ).fetchone()
            if not row:
                return False
            fields.update(status="queued", error_code=None)
            _patch(execute, audit_id, row, fields)
            return True

    def stop(self, audit_id: str) -> bool:
        with self._db.transaction(write=True) as execute:
            return (
                execute(
                    """UPDATE geolab_audits SET status = 'paused', error_code = 'operator_stop',
                   updated_at = ? WHERE audit_id = ? AND status IN ('queued', 'running', 'paused')""",
                    (_now(), audit_id),
                ).rowcount
                == 1
            )

    def resume_manual(self, audit_id: str) -> bool:
        """Keep all evidence and reservations, discard pending provider commands."""
        with self._db.transaction(write=True) as execute:
            row = execute(
                """SELECT status, error_code, stage, metadata FROM geolab_audits
                   WHERE audit_id = ? AND status = 'paused'""",
                (audit_id,),
            ).fetchone()
            if not row or not can_resume({**json.loads(row["metadata"]), **row}):
                return False
            _patch(
                execute,
                audit_id,
                row,
                {
                    "status": "queued",
                    "error_code": None,
                    "batch_job": None,
                    "grok_job": None,
                    "manual_steps": True,
                },
            )
            return True

    def freeze_pending(self) -> int:
        """Require a fresh operator decision before executing any queued live work."""
        with self._db.transaction(write=True) as execute:
            return execute(
                """UPDATE geolab_audits SET status = 'paused', error_code = 'interrupted',
                   updated_at = ? WHERE status = 'queued' AND mode <> 'fixture'""",
                (_now(),),
            ).rowcount

    def recover(self) -> int:
        """An interrupted operation may already have incurred costs. Never replay it."""
        with self._db.transaction(write=True) as execute:
            return execute(
                """UPDATE geolab_audits SET status = 'paused', error_code = 'interrupted',
                   updated_at = ? WHERE status = 'running'""",
                (_now(),),
            ).rowcount

    def reserve(
        self,
        audit_id: str,
        kind: str,
        count: int,
        limit: int,
        *,
        checkpoint: dict | None = None,
    ) -> None:
        self.reserve_many(audit_id, {kind: count}, {kind: limit}, checkpoint=checkpoint)

    def reserve_many(
        self,
        audit_id: str,
        counts: dict[str, int],
        limits: dict[str, int],
        *,
        checkpoint: dict | None = None,
    ) -> None:
        """Commit quota and the dispatch checkpoint together before any external call."""
        with self._db.transaction(write=True) as execute:
            row = _running(execute, audit_id)
            rate_limits.reserve_many(execute, audit_id, counts, limits)
            if checkpoint is not None:
                if checkpoint.keys() & {"status", "error_code"}:
                    raise ValueError("invalid dispatch checkpoint")
                _patch(execute, audit_id, row, checkpoint.copy())

    def usage(self) -> dict[str, int]:
        with self._db.transaction() as execute:
            return rate_limits.usage(execute)

    def publish(self, audit_id: str, snapshot: dict, ttl: int) -> str:
        """The caller projects only shareable fields. Store a frozen copy and a token digest."""
        if type(ttl) is not int or ttl < 1:
            raise ValueError("snapshot lifetime must be positive seconds")
        token = secrets.token_urlsafe(32)
        with self._db.transaction(write=True) as execute:
            row = _state(execute, audit_id)
            if not row or row["status"] not in {"done", "partial"}:
                raise Conflict("unfinished audit")
            now = _now()
            execute("DELETE FROM geolab_snapshots WHERE expires_at <= ?", (now,))
            execute(
                """INSERT INTO geolab_snapshots (token_hash, audit_id, expires_at, payload)
                   VALUES (?, ?, ?, ?)""",
                (_digest(token), audit_id, now + ttl, _encode(snapshot)),
            )
        return token

    def snapshot(self, token: str) -> dict | None:
        with self._db.transaction() as execute:
            row = execute(
                "SELECT payload FROM geolab_snapshots WHERE token_hash = ? AND expires_at > ?",
                (_digest(token), _now()),
            ).fetchone()
            return json.loads(row["payload"]) if row else None

    def revoke(self, token: str) -> bool:
        with self._db.transaction(write=True) as execute:
            return (
                execute(
                    "DELETE FROM geolab_snapshots WHERE token_hash = ?",
                    (_digest(token),),
                ).rowcount
                == 1
            )

    def revoke_audit(self, audit_id: str) -> int:
        """Remove every stored share for one audit, even if its tokens were lost."""
        with self._db.transaction(write=True) as execute:
            return execute(
                "DELETE FROM geolab_snapshots WHERE audit_id = ?", (audit_id,)
            ).rowcount
