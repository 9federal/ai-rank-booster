"""Private SQLite registry. A survey owns many small storage parts and remote batches."""

import json
import re
import sqlite3
import time
from collections import Counter
from math import ceil
from pathlib import Path
from uuid import uuid4

from infrastructure.ai_queries import normalize_answer
from infrastructure.ai_queries.research_plan import batches, freeze, targets
from infrastructure.api.contracts import require
from infrastructure.integrations.research_olostep import PROVIDERS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS surveys (
    survey TEXT PRIMARY KEY, source TEXT NOT NULL, plan TEXT NOT NULL,
    allocation INTEGER NOT NULL, paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS batches (
    survey TEXT REFERENCES surveys, seq INTEGER, phase TEXT NOT NULL, wave INTEGER NOT NULL,
    block INTEGER NOT NULL, provider TEXT NOT NULL, parser TEXT NOT NULL, size INTEGER NOT NULL,
    estimate INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
    receipt TEXT UNIQUE, started INTEGER, submitted INTEGER, finished INTEGER,
    authorization TEXT, balance INTEGER, charge INTEGER, unrelated INTEGER,
    PRIMARY KEY (survey,seq)
);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, survey TEXT NOT NULL, seq INTEGER NOT NULL, part TEXT NOT NULL,
    local_id TEXT NOT NULL, question_id TEXT NOT NULL, kind TEXT NOT NULL, variant TEXT NOT NULL,
    provider TEXT NOT NULL, wave INTEGER NOT NULL, status TEXT, collected INTEGER,
    UNIQUE (part,local_id), UNIQUE (survey,question_id,provider,wave),
    FOREIGN KEY (survey,seq) REFERENCES batches
);
CREATE INDEX IF NOT EXISTS by_batch ON attempts(survey,seq);
CREATE TABLE IF NOT EXISTS answers (
    id TEXT PRIMARY KEY REFERENCES attempts, body TEXT NOT NULL, raw TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(_SCHEMA)
    return db


def create(db, survey: str, data: dict, mode: int, *, simulate=False):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", survey), "invalid_survey_id")
    plan = freeze(data, mode)
    tag = uuid4().hex
    groups = list(batches(plan, tag))
    cost = sum(g[-2] for g in groups)
    # Include the preparation allowance, 20% headroom and round up to 5,000.
    allocation = ceil((cost + 1000) * 1.2 / 5000) * 5000
    source = "simulation" if simulate else "olostep"
    with db:
        db.execute(
            "INSERT INTO surveys(survey,source,plan,allocation) VALUES(?,?,?,?)",
            (survey, source, json.dumps(plan, ensure_ascii=False), allocation),
        )
        for seq, (phase, wave, block, provider, parser, estimate, rows) in enumerate(
            groups, 1
        ):
            db.execute(
                """INSERT INTO batches(survey,seq,phase,wave,block,provider,parser,size,estimate)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    survey,
                    seq,
                    phase,
                    wave,
                    block,
                    provider,
                    parser,
                    len(rows),
                    estimate,
                ),
            )
            db.executemany(
                """INSERT INTO attempts(id,survey,seq,part,local_id,question_id,kind,variant,provider,wave)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    (
                        uid,
                        survey,
                        seq,
                        part,
                        local,
                        q["id"],
                        q["type"],
                        q["variant"],
                        provider,
                        wave,
                    )
                    for uid, part, local, q in rows
                ),
            )


def read_survey(db, survey):
    row = db.execute("SELECT * FROM surveys WHERE survey=?", (survey,)).fetchone()
    require(row, "unknown_survey")
    return {**row, "plan": json.loads(row["plan"])}


def batch(db, survey, seq):
    row = db.execute(
        "SELECT * FROM batches WHERE survey=? AND seq=?", (survey, seq)
    ).fetchone()
    require(row, "unknown_batch")
    return row


def items(db, study, group):
    texts = {q["id"]: q["text"] for q in study["plan"]["questions"]}
    rows = db.execute(
        """SELECT id,question_id,provider,wave AS repeat FROM attempts
           WHERE survey=? AND seq=? ORDER BY rowid""",
        (study["survey"], group["seq"]),
    )
    result = [(dict(row), texts[row["question_id"]]) for row in rows]
    require(len(result) == group["size"], "inconsistent_registry")
    return result


def record(db, answer, raw):
    """Keep the original outcome on duplicate reads, including concurrent collectors."""
    changed = db.execute(
        "UPDATE attempts SET status=?, collected=? WHERE id=? AND status IS NULL",
        (answer["status"], int(time.time()), answer["id"]),
    )
    if changed.rowcount:
        db.execute(
            "INSERT INTO answers VALUES(?,?,?)",
            (answer["id"], json.dumps(answer, ensure_ascii=False), raw),
        )


def simulate(db, survey, limit=None):
    """Write fake results only to a permanent simulation. Never open a socket."""
    study = read_survey(db, survey)
    require(study["source"] == "simulation", "not_a_simulation")
    require(not study["paused"], "paused")
    groups = db.execute(
        "SELECT * FROM batches WHERE survey=? AND state='ready' ORDER BY seq", (survey,)
    ).fetchall()
    for group in groups[:limit]:
        with db:
            rows = items(db, study, group)
            for attempt, _ in rows:
                answer = normalize_answer(
                    attempt,
                    {"status": "ok", "text": "Fictional scale test only."},
                    providers=PROVIDERS,
                )
                record(db, answer, None)
            now = int(time.time())
            db.execute(
                """UPDATE batches SET state='done',receipt=?,started=?,submitted=?,finished=?,charge=0
                   WHERE survey=? AND seq=?""",
                ("sim_" + rows[0][0]["id"], now, now, now, survey, group["seq"]),
            )


def status(db, survey):
    study = read_survey(db, survey)
    plan = study["plan"]
    groups = db.execute(
        """SELECT seq,phase,b.wave,block,b.provider,parser,size,estimate,state,
                  receipt,started,submitted,finished,charge,
                  MIN(a.collected) AS first_collected,COUNT(a.status) AS recorded
           FROM batches b JOIN attempts a USING(survey,seq)
           WHERE survey=? GROUP BY seq ORDER BY seq""",
        (survey,),
    ).fetchall()
    counts = Counter(g["state"] for g in groups)
    outcomes = Counter()
    coverage = {}
    for row in db.execute(
        """SELECT b.phase,a.provider,a.variant,a.wave,a.kind,COALESCE(a.status,'unfinished') AS status,
                  COUNT(*) AS n FROM attempts a JOIN batches b USING(survey,seq)
           WHERE a.survey=? GROUP BY b.phase,a.provider,a.variant,a.wave,a.kind,a.status""",
        (survey,),
    ):
        outcomes[row["status"]] += row["n"]
        key = tuple(row[:5])
        entry = coverage.setdefault(key, dict(zip(row.keys()[:5], key)))
        entry[row["status"]] = row["n"]
    planned = sum(outcomes.values())
    ready = next((dict(g) for g in groups if g["state"] == "ready"), None)
    if counts["uncertain"]:
        state = "receipt_required"
    elif study["paused"]:
        state = "paused"
    elif counts["done"] == len(groups):
        state = (
            "complete"
            if outcomes["ok"] == planned
            else "partial"
            if outcomes["ok"]
            else "failed"
        )
    elif counts["submitted"]:
        state = "collecting"
    else:
        state = "ready"
    return {
        "survey": survey,
        "source": study["source"],
        "state": state,
        "mode": plan["mode"],
        "targets": targets(plan["mode"]),
        "counts": plan["counts"],
        "parts": ceil(len(plan["questions"]) / 8),
        "batches": len(groups),
        "batch_states": counts,
        "next": ready,
        "planned": planned,
        "recorded": planned - outcomes["unfinished"],
        "outcomes": {
            k: outcomes[k] for k in ("ok", "error", "no_overview", "unfinished")
        },
        "survey_credits": sum(g["estimate"] for g in groups),
        "allocation": study["allocation"],
        "reconciled_credits": sum(g["charge"] or 0 for g in groups),
        "unreconciled": [
            g["seq"] for g in groups if g["started"] and g["charge"] is None
        ],
        "uncertain": [g["seq"] for g in groups if g["state"] == "uncertain"],
        "submitted": [g["seq"] for g in groups if g["state"] == "submitted"],
        "coverage": list(coverage.values()),
        "groups": [dict(g) for g in groups],
    }


def export(db, survey, path: Path):
    """Consistent private transfer for steps 8 and 11. Stream large answer sets."""
    with db:
        db.execute("BEGIN")
        progress = status(db, survey)
        plan = read_survey(db, survey)["plan"]
        # The operator keeps credentials, raw parser envelopes and remote receipts.
        for group in progress["groups"]:
            group.pop("receipt")
        if progress["next"]:
            progress["next"].pop("receipt")
        plan["offer"] = {
            k: v
            for k, v in plan["offer"].items()
            if k
            in {"brand", "url", "product", "market", "audience", "features", "aliases"}
        }
        plan["jobs"] = [
            {k: j[k] for k in ("id", "situation", "goal", "criteria")}
            for j in plan["jobs"]
        ]
        with path.open("x", encoding="utf-8") as out:
            path.chmod(0o600)
            doc = {
                "format": "geolab-research-v1",
                "survey_id": survey,
                "source": progress["source"],
                "plan": plan,
                "progress": progress,
            }
            out.write(json.dumps(doc, ensure_ascii=False)[:-1] + ', "answers": [')
            for n, row in enumerate(
                db.execute(
                    """SELECT a.part,a.local_id,a.seq,a.collected,r.body
                   FROM attempts a JOIN answers r USING(id) WHERE a.survey=? ORDER BY a.rowid""",
                    (survey,),
                )
            ):
                answer = {
                    **json.loads(row["body"]),
                    "audit_id": row["part"],
                    "local_answer_id": row["local_id"],
                    "batch": row["seq"],
                    "collected_at": row["collected"],
                }
                if n:
                    out.write(",\n")
                json.dump(answer, out, ensure_ascii=False)
            out.write("]}\n")
