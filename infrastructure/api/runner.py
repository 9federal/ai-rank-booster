"""One audit worker. External calls never run inside database transactions."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from types import ModuleType
from typing import Protocol

import psycopg

from infrastructure.ai_queries import (
    PROVIDERS,
    ProviderPaused,
    build_attempts,
    run_attempt,
)
from infrastructure.competitor_site_fetching import fetch_competitor_pages
from infrastructure.database import QuotaExceeded, Stopped, Store
from infrastructure.integrations.codex import AnalysisUnavailable

from . import sample
from .contracts import handoff

LOG = logging.getLogger(__name__)
DEFAULT_CONFIG = {"providers": list(PROVIDERS), "repeats": 2}
BATCH_PROVIDERS = {"chatgpt_search", "google_ai_overviews"}


class Business(Protocol):
    def plan(self, page: dict, generate: Callable) -> dict: ...
    def competitors(self, offer: dict, answers: list, generate: Callable) -> list: ...
    def report(
        self,
        plan: dict,
        answers: list,
        competitors: list,
        pages: list,
        generate: Callable,
    ) -> dict: ...


@dataclass(frozen=True)
class Services:
    """Configured by the server, never by submitted URLs, prompts or JSON fields."""

    business: Business | None = None
    fetch: Callable | None = None
    generate: Callable | None = None
    olostep_key: str = field(default="", repr=False)
    olostep_until: int = 0
    limits: dict = field(
        default_factory=lambda: {
            "pages": 60,
            "analysis": 0,
            "survey": 120,
            "olostep": 0,
        }
    )

    halted: threading.Event = field(default_factory=threading.Event)
    fixture: ModuleType = sample

    def olostep_enabled(self, *, read_only=False):
        if self.halted.is_set() or not self.olostep_key:
            return False
        return read_only or (
            self.limits.get("olostep", 0) > 0 and time.time() < self.olostep_until
        )


def batch_key(item):
    return f"{item['provider']}:{item['repeat']}"


def batch_items(audit, group):
    questions = {q["id"]: q["text"] for q in audit["plan"]["questions"]}
    return [
        (attempt, questions[attempt["question_id"]])
        for attempt in audit["attempts"]
        if batch_key(attempt) == group
    ]


class Audit:
    """Resume only from persisted, unambiguous checkpoints. Never replay a dispatch."""

    def __init__(self, store: Store, services: Services, record: dict):
        self.store = store
        self.services = services
        self.data = record
        self.id = record["audit_id"]
        self.fixture = record["mode"] == "fixture"
        self.business = services.fixture if self.fixture else services.business
        if not self.fixture and record.get("manual_steps"):
            self.business = None

    def save(self, **fields):
        state = self.data["stage"], self.data["status"]
        self.store.update(self.id, **fields)
        self.data.update(fields)
        if state != (self.data["stage"], self.data["status"]):
            LOG.info(
                "audit=%s stage=%s status=%s reason=%s",
                self.id,
                self.data["stage"],
                self.data["status"],
                self.data.get("error_code") or "-",
            )

    def reserve(self, kind, count=1, **checkpoint):
        if self.services.halted.is_set():
            raise ProviderPaused("live_stopped")
        self.store.reserve(
            self.id,
            kind,
            count,
            self.services.limits.get(kind, 0),
            checkpoint=checkpoint,
        )
        self.data.update(checkpoint)

    def generate(self, task, payload):
        if self.fixture or self.services.generate is None:
            raise AnalysisUnavailable("analysis_not_configured")
        self.reserve("analysis")
        return self.services.generate(task, payload)

    def fetch(self, url):
        if self.fixture:
            return self.services.fixture.fetch(url)
        if not self.services.fetch:
            raise ProviderPaused("fetch_disabled")
        self.reserve("pages")
        return self.services.fetch(url)

    def business_step(self, name, stage, *args):
        if name in self.data:
            return
        self.save(stage=stage)
        if not self.business:
            raise ProviderPaused("awaiting_" + name)
        # Downstream modules may annotate their inputs. Never change stored evidence.
        try:
            value = getattr(self.business, name)(*deepcopy(args), self.generate)
            valid = handoff(name, value, self.data)
            if name == "plan":
                build_attempts(valid["questions"], **self.data["config"])
        except ValueError:
            # Preserve the last good checkpoint. An operator can supply the
            # corrected JSON without repeating prior observations or analysis.
            raise ProviderPaused("invalid_stage_data") from None
        self.save(**{name: valid})

    def _record(self, answer, origin):
        record = {**answer, "origin": origin}
        self.store.save_answer(self.id, record, in_flight=True)

    def _guard_batch(self):
        if self.store.get(self.id)["status"] != "running":
            raise Stopped()
        reading = self.data["batch_job"]["operation"] == "collect"
        if not self.services.olostep_enabled(read_only=reading):
            raise ProviderPaused("olostep_disabled")

    def _batch(self, job):
        from infrastructure.integrations import olostep

        provider = job["provider"]
        group = batch_key(job)
        items = batch_items(self.data, group)
        batches = self.data.get("batches", {}).copy()

        def blocked(reason):
            self.save(batches=batches, batch_job=None, batch_error=reason)
            raise ProviderPaused("awaiting_answers")

        reading = job["operation"] == "collect"
        if (
            not self.services.olostep_enabled(read_only=reading)
            or provider not in BATCH_PROVIDERS
        ):
            blocked("olostep_disabled")
        if not reading:
            if group in batches or any(
                batch_key(a) == group for a in self.data["answers"]
            ):
                blocked("batch_conflict")
            cost = olostep.credits(provider, len(items))
            if cost != job["credits"]:
                blocked("estimate_changed")
            try:
                self.reserve(
                    "olostep",
                    cost,
                    stage="6",
                    batches={
                        **batches,
                        group: {"state": "dispatching", "credits": cost},
                    },
                )
            except QuotaExceeded:
                blocked("quota_olostep")

            def guard_submission():
                try:
                    self._guard_batch()
                except Stopped:
                    # Called only before a request. The adapter can still
                    # certify that this POST was never sent.
                    raise ProviderPaused("operator_stop") from None

            try:
                batch_id = olostep.submit(
                    self.services.olostep_key,
                    provider,
                    items,
                    before_request=guard_submission,
                )
            except olostep.SubmissionBlocked as exc:
                self.store.cancel_preflight(self.id, group, exc.code)
                raise ProviderPaused("awaiting_answers") from None
            except ProviderPaused as exc:
                # It might have reached the provider. Never submit that group again.
                batches[group] = {"state": "unknown", "credits": cost}
                self.save(batches=batches, batch_job=None, batch_error=exc.code)
                raise ProviderPaused("submission_unknown") from None
            self.store.record_batch_receipt(self.id, group, batch_id)
            self.save(batch_error=None)
        else:
            entry = batches[group]
            self.save(stage="7")
            try:
                result = olostep.collect(
                    self.services.olostep_key,
                    provider,
                    entry["id"],
                    items,
                    on_answer=lambda a: self._record(a, "olostep"),
                    before_request=self._guard_batch,
                )
            except ProviderPaused as exc:
                blocked(exc.code)
            if result is not None:
                entry["state"] = "received"
            self.save(batches=batches, batch_job=None, batch_error=None)
        self.data = self.store.get(self.id)

    def survey(self):
        if "attempts" not in self.data:
            questions = self.data["plan"]["questions"]
            attempts = build_attempts(questions, **self.data["config"])
            self.save(stage="6")
            if self.fixture:
                self.save(attempts=attempts)
            else:
                self.reserve("survey", len(attempts), attempts=attempts)
        if self.data.get("batch_job"):
            self._batch(self.data["batch_job"])
        if self.fixture:
            questions = {q["id"]: q["text"] for q in self.data["plan"]["questions"]}
            for attempt in self.data["attempts"]:
                question = questions[attempt["question_id"]]
                self.save(stage="6")
                result = run_attempt(
                    attempt, question, self.services.fixture.reply(attempt)
                )
                self._record(result, "fixture")
            self.data["answers"] = self.store.get(self.id)["answers"]
        self.save(stage="7")
        if len(self.data["answers"]) != len(self.data["attempts"]):
            raise ProviderPaused("awaiting_answers")

    def execute(self):
        if "page" not in self.data:
            self.save(stage="2")
            self.save(page=self.fetch(self.data["url"]))
        page = self.data["page"]
        if page["status"] != "ok" or not page.get("text", "").strip():
            self.save(status="failed", error_code="page_unavailable")
            return
        self.business_step("plan", "3-5", page)
        self.survey()
        answers = self.data["answers"]
        if not any(a["status"] == "ok" for a in answers):
            self.save(status="failed", error_code="no_usable_answers")
            return
        plan = self.data["plan"]
        self.business_step("competitors", "8", plan["offer"], answers)
        rivals = self.data["competitors"]
        seen = {p["competitor_id"] for p in self.data.get("pages", [])}
        remaining = [c for c in rivals if c.get("url") and c["id"] not in seen]
        if remaining or "pages" not in self.data:
            self.save(stage="9", pages=self.data.get("pages", []))

            def checkpoint(page):
                self.save(pages=[*self.data["pages"], page])

            fetch_competitor_pages(remaining, self.fetch, on_page=checkpoint)
        pages = self.data["pages"]
        self.business_step("report", "11-14", plan, answers, rivals, pages)
        partial = (
            any(a["status"] != "ok" for a in answers)
            or any(p["status"] != "ok" for p in pages)
            or any(not c.get("url") for c in rivals)
        )
        self.save(stage="14", status="partial" if partial else "done", error_code=None)

    def run(self):
        try:
            self.execute()
        except ProviderPaused as exc:
            self.save(status="paused", error_code=exc.code)
        except QuotaExceeded as exc:
            self.save(status="paused", error_code="quota_" + exc.kind)
        except AnalysisUnavailable:
            self.save(status="paused", error_code="analysis_unavailable")
        except (Stopped, sqlite3.Error, psycopg.Error, ConnectionError):
            raise
        except ValueError:
            self.save(status="failed", error_code="invalid_stage_data")
        except Exception as exc:  # noqa: BLE001 - isolate an untrusted business callback
            # Payloads and even provider exception strings can contain credentials.
            LOG.error("Stage %s failed (%s)", self.data["stage"], type(exc).__name__)
            recoverable = (
                self.data["stage"] in {"3-5", "8", "11-14"} and not self.fixture
            )
            self.save(
                status="paused" if recoverable else "failed", error_code="stage_failed"
            )


class Worker:
    def __init__(self, store: Store, services: Services):
        self.store, self.services = store, services
        self.wake = threading.Event()
        self.closing = threading.Event()
        self.needs_recovery = False
        self.thread = threading.Thread(
            target=self._serve, name="audit-worker", daemon=True
        )

    def run_once(self):
        # If the store disappeared mid-call, pause interrupted work before claiming again.
        if self.needs_recovery:
            self.store.recover()
            self.needs_recovery = False
        self.needs_recovery = True
        row = self.store.claim()
        if row is None:
            self.needs_recovery = False
            return False
        try:
            Audit(self.store, self.services, row).run()
        except Stopped:
            pass
        self.needs_recovery = False
        return True

    def _serve(self):
        while not self.closing.is_set():
            self.wake.clear()
            try:
                if self.run_once():
                    continue
            except Exception as exc:  # noqa: BLE001 - preserve the worker on connection loss
                LOG.error("Worker unavailable (%s)", type(exc).__name__)
            self.wake.wait(timeout=5)

    def start(self):
        self.store.acquire_worker_lock()
        self.store.recover()
        # A previous process may have acknowledged a stop while jobs were
        # still queued. Require fresh operator input for every live run.
        self.store.freeze_pending()
        self.thread.start()

    def close(self):
        self.services.halted.set()
        self.closing.set()
        self.wake.set()
        # Finish recording an in-flight remote receipt before exiting.
        self.thread.join()
