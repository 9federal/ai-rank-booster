"""Stage 7. Append answers in the caller's transaction, never overwrite a result."""

import json

from infrastructure.ai_queries import validate_attempt, validate_question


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


def freeze_attempts(questions: list[dict], attempts: list[dict]) -> list[dict]:
    """Keep the exact survey input alongside the immutable slot, before any POST."""
    texts = {q["id"]: validate_question(q["text"]) for q in questions}
    frozen = []
    for row in attempts:
        identity = validate_attempt(row)
        text = texts.get(identity["question_id"])
        if text is None or row.get("question_text", text) != text:
            raise ValueError("question_text_mismatch")
        frozen.append({**identity, "question_text": text})
    return frozen


def check_observation(attempts, answer, mode, batch, *, grok=False):
    """Only append a live answer to its reserved slot, under the actual origin."""
    slot = next((a for a in attempts if a["id"] == answer.get("id")), None)
    if slot is None or validate_attempt(answer) != validate_attempt(slot):
        raise Conflict("unplanned attempt")
    if grok:
        if slot["provider"] != "grok" or mode != "manual" or batch is not None:
            raise Conflict("unexpected Grok call")
        origin = "grok_api"
    elif batch is not None:
        if batch.get("state") != "submitted" or not batch.get("id"):
            raise Conflict("unconfirmed batch")
        origin = "olostep"
    else:
        origin = "fixture" if mode == "fixture" else "manual"
    if answer.get("origin") != origin or "question_text" in answer:
        raise Conflict("invalid answer provenance")


def _dispatch(audit, batch, answer):
    # An imported file may claim any origin. Only our own receipt proves a POST
    # was accepted. In particular a manually entered answer is never a receipt.
    if "imported_from" in audit:
        return "imported"
    if batch:
        state = batch.get("state")
        if state == "dispatching" and audit["status"] == "running":
            return "dispatching"
        if state in ("submitted", "received") and batch.get("id"):
            return "received" if answer else "submitted"
        return "unknown"
    if not answer:
        return "planned"
    if audit["mode"] == "fixture":
        return "fixture"
    return "manual" if answer.get("origin") == "manual" else "unknown"


def attempt_log(audit: dict) -> list[dict]:
    """Private, one row per slot, joined from persisted evidence, never client input.

    The provider identifies the target search product, not an inferred model
    version. Older v1 records may have only the planned text, not a frozen copy.
    """
    answers = {a["id"]: a for a in audit["answers"]}
    legacy = {}
    rows = []
    # Compact v1 has no attempts. In that case use only identities from answers.
    for slot in audit.get("attempts", audit["answers"]):
        identity = validate_attempt(slot)
        answer = answers.get(identity["id"])
        if answer is not None and validate_attempt(answer) != identity:
            raise ValueError("attempt_mismatch")
        qid = identity["question_id"]
        frozen = "attempts" in audit and "question_text" in slot
        if not frozen and not legacy:
            legacy = {q["id"]: q["text"] for q in audit["plan"]["questions"]}
        text = slot["question_text"] if frozen else legacy.get(qid)
        group = f"{identity['provider']}:{identity['repeat']}"
        batch = audit.get("batches", {}).get(group)
        dispatch = _dispatch(audit, batch, answer)
        call = audit.get("grok_dispatches", {}).get(slot["id"])
        if call and "imported_from" not in audit:
            dispatch = "unknown"
            if call["state"] == "received" and answer:
                dispatch = "received"
            elif call["state"] == "sending" and audit["status"] == "running":
                dispatch = "dispatching"
        rows.append(
            {
                **identity,
                "audit_id": audit["audit_id"],
                "run_id": audit["audit_id"],
                "prompt_id": qid,
                "model": identity["provider"],
                "text": validate_question(text),
                "text_source": "attempt" if frozen else "plan",
                "status": answer["status"] if answer else dispatch,
                "origin": answer.get("origin")
                if answer
                else ("grok_api" if call else "olostep" if batch else None),
                "dispatch": dispatch,
            }
        )
    ids = {r["id"] for r in rows}
    if (
        len(ids) != len(rows)
        or len(answers) != len(audit["answers"])
        or not answers.keys() <= ids
    ):
        raise ValueError("attempt_mismatch")
    return rows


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
