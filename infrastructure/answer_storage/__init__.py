"""Stage 7. Append answers in the caller's transaction, never overwrite a result."""

import json


class Conflict(Exception):
    """The same key was reused for different content."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS geolab_answers (
    audit_id TEXT NOT NULL REFERENCES geolab_audits(audit_id),
    answer_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    repeat_no INTEGER NOT NULL CHECK (repeat_no > 0),
    position INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (audit_id, question_id, provider, repeat_no),
    UNIQUE (audit_id, answer_id),
    UNIQUE (audit_id, position)
)
"""


def append_answer(execute, audit_id: str, answer: dict) -> None:
    answer_id, question_id, provider = (
        answer.get(k) for k in ("id", "question_id", "provider")
    )
    repeat = answer.get("repeat")
    if not all(
        isinstance(s, str) and s.strip() for s in (answer_id, question_id, provider)
    ):
        raise ValueError("missing answer identity")
    if type(repeat) is not int or repeat < 1:
        raise ValueError("repeat must be a positive integer")
    if "audit_id" in answer:
        raise ValueError("the parent audit_id belongs on the audit")
    payload = json.dumps(answer, sort_keys=True, ensure_ascii=False, allow_nan=False)
    identity = (audit_id, answer_id, question_id, provider, repeat)
    existing = execute(
        """SELECT payload FROM geolab_answers WHERE audit_id = ?
           AND (answer_id = ? OR (question_id = ? AND provider = ? AND repeat_no = ?))""",
        identity,
    ).fetchone()
    if existing is not None:
        if existing["payload"] != payload:
            raise Conflict("answer identity already used")
        return
    execute(
        """INSERT INTO geolab_answers
           (audit_id, answer_id, question_id, provider, repeat_no, position, payload)
           SELECT ?, ?, ?, ?, ?, COALESCE(MAX(position), 0) + 1, ?
           FROM geolab_answers WHERE audit_id = ?""",
        (*identity, payload, audit_id),
    )


def read_answers(execute, audit_id: str) -> list[dict]:
    rows = execute(
        "SELECT payload FROM geolab_answers WHERE audit_id = ? ORDER BY position",
        (audit_id,),
    )
    return [json.loads(row["payload"]) for row in rows]


def all_received(execute, audit_id: str, attempts: list[dict]) -> bool:
    """Verify coverage inside the last manual-answer transaction, without loading bodies."""
    expected = {
        (a["id"], a["question_id"], a["provider"], a["repeat"]) for a in attempts
    }
    if not expected or len(expected) != len(attempts):
        raise Conflict("missing attempt plan")
    rows = execute(
        """SELECT answer_id, question_id, provider, repeat_no
           FROM geolab_answers WHERE audit_id = ?""",
        (audit_id,),
    )
    received = {
        (r["answer_id"], r["question_id"], r["provider"], r["repeat_no"]) for r in rows
    }
    if not received <= expected:
        raise Conflict("unplanned attempt")
    return received == expected
