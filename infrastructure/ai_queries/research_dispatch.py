"""One operator-authorized submission at a time. Collection is always read-only."""

import json
import time
from collections import defaultdict
from math import ceil
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from infrastructure.ai_queries import research_store as store
from infrastructure.api.contracts import require
from infrastructure.integrations import research_olostep as geo

RESERVE = 500_000
MAX_OUTSTANDING = 2000
Nonnegative = Annotated[int, Field(ge=0)]


class Approval(BaseModel):
    """Short-lived operator checks that cannot be inferred from the balance API."""

    model_config = ConfigDict(strict=True, extra="forbid")
    free_no_billing: bool
    countries_verified: bool
    verified_until: int
    promo_expiry: int
    deadline: int
    credit_cap: Annotated[int, Field(gt=0, le=60_000)]
    other_commitments: Nonnegative
    other_outstanding: Nonnegative
    items_per_minute: Annotated[int, Field(ge=1, le=20)]
    retrievals_per_minute: Annotated[int, Field(ge=1)]
    analysis_seconds: Nonnegative
    pilot_only: bool = True
    pilot_reviewed: bool = False
    first_block_reviewed: bool = False


def forecast(db, survey, approval):
    """Estimate remaining work using the slower of planned and observed rates."""
    groups = db.execute(
        """SELECT * FROM batches WHERE survey=? AND (?=0 OR phase='pilot') ORDER BY seq""",
        (survey, approval.pilot_only),
    ).fetchall()
    remaining = [g for g in groups if g["state"] != "done"]
    seconds_per_item = 60 / approval.items_per_minute
    windows = defaultdict(list)
    for g in groups:
        # A fresh wave waits for collection of its predecessor. The first
        # main block also has an explicit review before the rest of wave one.
        windows[_window(g)].append(g)
    for window in windows.values():
        cohort = [g for g in window if g["finished"] is not None][-len(geo.PROVIDERS) :]
        if len(cohort) >= len(geo.PROVIDERS):
            elapsed = max(g["finished"] for g in cohort) - min(
                g["started"] for g in cohort
            )
            seconds_per_item = max(
                seconds_per_item, elapsed / sum(g["size"] for g in cohort)
            )
    open_windows = {_window(g) for g in remaining}
    count = sum(g["size"] for g in remaining)
    processing = max(count * seconds_per_item, len(open_windows) * 25 * 60)
    retrieval = count * 60 / approval.retrievals_per_minute
    return {
        "remaining_items": count,
        "forecast_seconds": ceil(processing + retrieval + approval.analysis_seconds),
        "seconds_per_item": seconds_per_item,
    }


def _window(group):
    return (group["phase"], group["wave"], group["block"] == 1 and group["wave"] == 1)


def _next_slot(db, approval):
    previous = db.execute(
        """SELECT submitted,size FROM batches JOIN surveys USING(survey)
           WHERE source='olostep' AND submitted IS NOT NULL ORDER BY submitted DESC LIMIT 1"""
    ).fetchone()
    if not previous:
        return 0
    return previous["submitted"] + ceil(
        previous["size"] * 60 / approval.items_per_minute
    )


def _authorize(db, study, group, approval, now):
    survey = study["survey"]
    require(study["source"] == "olostep", "simulation_only")
    require(not study["paused"], "paused")
    require(group["state"] == "ready", "already_dispatched")
    require(
        approval.free_no_billing and approval.countries_verified,
        "billing_or_country_unverified",
    )
    require(now < approval.verified_until <= now + 7200, "approval_expired")
    require(now < approval.deadline <= approval.promo_expiry, "invalid_deadline")
    require(study["allocation"] <= approval.credit_cap, "credit_cap")
    require(
        not db.execute("SELECT 1 FROM batches WHERE state='uncertain'").fetchone(),
        "receipt_required",
    )
    earlier = db.execute(
        "SELECT * FROM batches WHERE survey=? AND seq<? AND state!='done'",
        (survey, group["seq"]),
    )
    for prev in earlier:
        require(prev["state"] == "submitted", "wrong_batch")
        require(
            (group["phase"], group["wave"]) == (prev["phase"], prev["wave"]),
            "collect_wave",
        )
        if group["phase"] == "main" and group["wave"] == 1 and group["block"] > 1:
            require(prev["block"] != 1, "collect_first_block")
    if group["phase"] == "main":
        require(
            not approval.pilot_only and approval.pilot_reviewed, "pilot_review_required"
        )
        if group["block"] > 1 or group["wave"] > 1:
            require(approval.first_block_reviewed, "first_block_review_required")

    outstanding = db.execute(
        "SELECT COALESCE(SUM(size),0) FROM batches WHERE state='submitted'"
    ).fetchone()[0]
    require(
        outstanding + approval.other_outstanding + group["size"] <= MAX_OUTSTANDING,
        "outstanding_limit",
    )
    require(now >= _next_slot(db, approval), "throughput_limit")
    eta = forecast(db, survey, approval)
    require(
        eta["forecast_seconds"] <= 0.8 * (approval.deadline - now), "deadline_too_close"
    )


def _unpaid(db):
    return db.execute(
        """SELECT * FROM batches JOIN surveys USING(survey)
           WHERE source='olostep' AND started IS NOT NULL AND charge IS NULL"""
    ).fetchone()


def _settle(db, previous, balance, unrelated=0, actual=None):
    if previous:
        require(previous["state"] != "uncertain", "receipt_required")
        charge = previous["estimate"] if actual is None else actual
        if charge < previous["estimate"]:
            require(previous["state"] == "done", "collect_before_adjustment")
        require(
            0 <= charge <= previous["estimate"] and unrelated >= 0, "price_discrepancy"
        )
        require(
            previous["balance"] - balance == charge + unrelated, "reconcile_balance"
        )
        db.execute(
            "UPDATE batches SET charge=?,unrelated=? WHERE survey=? AND seq=?",
            (charge, unrelated, previous["survey"], previous["seq"]),
        )


def reconcile(db, survey, seq, key, *, unrelated=0, actual=None):
    """Confirm a previous debit, including any independently verified adjustments."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = _unpaid(db)
        require(row and row["survey"] == survey and row["seq"] == seq, "no_open_charge")
        expiry = json.loads(row["authorization"])["promo_expiry"]
        require(expiry > time.time(), "promotion_expired")
        _settle(db, row, geo.promotional_balance(key, expiry), unrelated, actual)


def _commitments(db, survey):
    # Reserve the full allocation for each started survey. Charges already
    # reflected in the balance must not be subtracted a second time.
    rows = db.execute(
        """SELECT survey,allocation,COALESCE(SUM(charge),0) AS spent
           FROM surveys JOIN batches USING(survey) WHERE source='olostep'
           GROUP BY survey
           HAVING survey=? OR (COUNT(started)>0 AND COUNT(finished)<COUNT(*))""",
        (survey,),
    )
    return sum(row["allocation"] - row["spent"] for row in rows)


def submit(db, survey, seq, key, approval):
    """Commit a durable intent before any possible POST, never reset it on failure."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        study = store.read_survey(db, survey)
        group = store.batch(db, survey, seq)
        _authorize(db, study, group, approval, int(time.time()))
        require(bool(key), "missing_key")
        payload = geo.prepare(
            group["provider"], study["plan"]["country"], store.items(db, study, group)
        )
        require(payload["parser"]["id"] == group["parser"], "parser_changed")
        require(
            group["estimate"] == group["size"] * geo.ENGINES[group["provider"]][2],
            "price_changed",
        )
        previous = _unpaid(db)
        if previous:
            prior_expiry = json.loads(previous["authorization"])["promo_expiry"]
            require(prior_expiry == approval.promo_expiry, "promotion_changed")
        balance = geo.promotional_balance(key, approval.promo_expiry)
        _settle(db, previous, balance)
        require(
            balance - RESERVE - approval.other_commitments >= _commitments(db, survey),
            "promotional_reserve",
        )
        now = int(time.time())
        _authorize(db, study, group, approval, now)
        db.execute(
            """UPDATE batches SET state='uncertain',started=?,balance=?,authorization=?
               WHERE survey=? AND seq=?""",
            (now, balance, approval.model_dump_json(), survey, seq),
        )

    receipt = geo.dispatch(key, payload)
    _attach(db, survey, seq, receipt)
    return receipt


def _attach(db, survey, seq, receipt):
    with db:
        changed = db.execute(
            """UPDATE batches SET state='submitted',receipt=?,submitted=?
               WHERE survey=? AND seq=? AND state='uncertain'""",
            (receipt, int(time.time()), survey, seq),
        )
        require(changed.rowcount == 1, "receipt_already_recorded")


def collect(db, survey, seq, key, *, recover=None):
    """GET-only recovery. Require original IDs and URLs before binding a lost receipt."""
    study = store.read_survey(db, survey)
    require(study["source"] == "olostep", "simulation_only")
    group = store.batch(db, survey, seq)
    if group["state"] == "done" and recover is None:
        return True
    require(
        group["state"] == ("uncertain" if recover is not None else "submitted"),
        "wrong_state",
    )
    require(bool(key), "missing_key")
    pairs = store.items(db, study, group)
    provider = group["provider"]
    require(geo.ENGINES[provider][0] == group["parser"], "parser_changed")
    receipt = recover if recover is not None else group["receipt"]
    mapping = geo.lookup(key, receipt, provider, study["plan"]["country"], pairs)
    if mapping is None:
        return False
    if recover is not None:
        require(mapping, "receipt_not_verified")
        _attach(db, survey, seq, receipt)
    saved = {
        row[0]
        for row in db.execute(
            "SELECT id FROM attempts WHERE survey=? AND seq=? AND status IS NOT NULL",
            (survey, seq),
        )
    }
    for attempt, text in pairs:
        if attempt["id"] in saved:
            continue
        answer, raw = geo.retrieve(key, attempt, text, mapping)
        with db:
            store.record(db, answer, raw)
    with db:
        db.execute(
            """UPDATE batches SET state='done',finished=?
               WHERE survey=? AND seq=? AND state='submitted'""",
            (int(time.time()), survey, seq),
        )
    return True


def run_range(db, survey, first, last, key, approval):
    """Run a bounded range in one wave, stopping on any error or review boundary."""
    require(bool(key), "missing_key")
    start = store.batch(db, survey, first)
    end = store.batch(db, survey, last)
    require(first <= last, "invalid_range")
    require(_window(start) == _window(end), "review_boundary")
    while True:
        groups = db.execute(
            """SELECT seq,state FROM batches WHERE survey=? AND seq BETWEEN ? AND ?
               AND state!='done' ORDER BY seq""",
            (survey, first, last),
        ).fetchall()
        if not groups:
            previous = _unpaid(db)
            if (
                previous
                and previous["survey"] == survey
                and first <= previous["seq"] <= last
            ):
                reconcile(db, survey, previous["seq"], key)
            return
        now = int(time.time())
        require(
            now < min(approval.verified_until, approval.deadline), "approval_expired"
        )
        study = db.execute(
            "SELECT source,paused FROM surveys WHERE survey=?", (survey,)
        ).fetchone()
        require(study["source"] == "olostep", "simulation_only")
        require(not study["paused"], "paused")
        require(all(g["state"] != "uncertain" for g in groups), "receipt_required")
        ready = next((g for g in groups if g["state"] == "ready"), None)
        if ready and now >= _next_slot(db, approval):
            submit(db, survey, ready["seq"], key, approval)
        pending = ready is not None
        for group in groups:
            if group["state"] == "submitted" and not collect(
                db, survey, group["seq"], key
            ):
                pending = True
        if pending:
            time.sleep(15)
