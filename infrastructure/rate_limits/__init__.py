"""Persistent call reservations, independent of provider or API credentials."""


class QuotaExceeded(Exception):
    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(f"quota exceeded: {kind}")


SCHEMA = """
CREATE TABLE IF NOT EXISTS geolab_reservations (
    audit_id TEXT NOT NULL REFERENCES geolab_audits(audit_id),
    kind TEXT NOT NULL,
    amount BIGINT NOT NULL CHECK (amount > 0),
    PRIMARY KEY (audit_id, kind)
)
"""


def usage(execute) -> dict[str, int]:
    rows = execute(
        "SELECT kind, SUM(amount) AS total FROM geolab_reservations GROUP BY kind"
    )
    return {row["kind"]: int(row["total"]) for row in rows}


def reserve_many(
    execute, audit_id: str, counts: dict[str, int], limits: dict[str, int]
) -> None:
    """Check all providers under the same write lock before charging any of them.

    Reservations survive pauses, errors, shutdown and cancellation. The caller
    dispatches only after the transaction commits. Unknown limits fail closed.
    """
    used = usage(execute)
    for kind, count in counts.items():
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("reservation kind required")
        if type(count) is not int or count < 1:
            raise ValueError("reservation must be a positive integer")
        limit = limits.get(kind)
        if type(limit) is not int or used.get(kind, 0) + count > limit:
            raise QuotaExceeded(kind)
    for kind, count in counts.items():
        execute(
            """INSERT INTO geolab_reservations (audit_id, kind, amount) VALUES (?, ?, ?)
               ON CONFLICT (audit_id, kind)
               DO UPDATE SET amount = geolab_reservations.amount + excluded.amount""",
            (audit_id, kind, count),
        )


def release_preflight(
    execute, audit_id: str, credits: int, total: int, *, kind="olostep"
) -> bool:
    """Release a certified unsent operation under the caller's write lock."""
    if kind not in {"olostep", "grok"}:
        return False
    if type(credits) is not int or type(total) is not int or not 0 < credits <= total:
        return False
    row = execute(
        """SELECT amount FROM geolab_reservations
           WHERE audit_id = ? AND kind = ?""",
        (audit_id, kind),
    ).fetchone()
    if not row or row["amount"] < total:
        return False
    if row["amount"] == credits:
        execute(
            "DELETE FROM geolab_reservations WHERE audit_id = ? AND kind = ?",
            (audit_id, kind),
        )
    else:
        execute(
            """UPDATE geolab_reservations SET amount = amount - ?
               WHERE audit_id = ? AND kind = ?""",
            (credits, audit_id, kind),
        )
    return True
