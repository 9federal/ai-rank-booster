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
from infrastructure.answer_storage import freeze_attempts
from infrastructure.competitor_site_fetching import fetch_competitor_pages
from infrastructure.database import QuotaExceeded, Stopped, Store
from infrastructure.integrations.codex import AnalysisUnavailable

from . import planning, sample
from .contracts import handoff
from .prompt_guard import validate_live_prompts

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
    planning_skills: dict[str, str] | None = field(default=None, repr=False)
    fetch: Callable | None = None
    generate: Callable | None = None
    olostep_key: str = field(default="", repr=False)
    olostep_until: int = 0
    grok_key: str = field(default="", repr=False)
    grok_until: int = 0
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
    cloud: bool = False
    choose_offer: bool = False

    def grok_enabled(self):
        return bool(
            self.grok_key
            and not self.halted.is_set()
            and self.limits.get("grok", 0) > 0
            and time.time() < self.grok_until
        )

    def olostep_enabled(self, *, read_only=False):
        if self.halted.is_set() or not self.olostep_key:
            return False
        return read_only or (
            self.limits.get("olostep", 0) > 0 and time.time() < self.olostep_until
        )


def batch_key(item):
    return f"{item['provider']}:{item['repeat']}"


def batch_items(audit, group):
    # Old v1 schedules have only IDs. The worker freezes these on resume,
    # before dispatch. Estimates can still read the old schedule meanwhile.
    items = [a for a in audit["attempts"] if batch_key(a) == group]
    if any("question_text" not in a for a in items):
        items = freeze_attempts(audit["plan"]["questions"], items)
    return [(attempt, attempt["question_text"]) for attempt in items]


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
        callback = getattr(self.business, name, None)
        if not callable(callback):
            raise ProviderPaused("awaiting_" + name)
        # Downstream modules may annotate their inputs. Never change stored evidence.
        try:
            private = {}
            if name == "competitors" and not self.fixture:
                from .team import ranked_competitors

                value, raw = ranked_competitors(
                    callback, *deepcopy(args), self.generate
                )
                if raw is not None:
                    private["competitor_candidates"] = raw
            else:
                value = callback(*deepcopy(args), self.generate)
                if name == "report" and isinstance(value, dict):
                    # Preserve the v1 contract. Flow receives only reconciled
                    # memberships. Rejected evidence stays in private storage.
                    value = dict(value)
                    for key in ("report_evidence", "report_candidates"):
                        if key in value:
                            private[key] = value.pop(key)
            if name == "report" and "comparison" in self.data:
                value["comparison"] = self.data["comparison"]
            valid = handoff(name, value, self.data)
            if name == "plan":
                planning.validate_scope(valid, self.data["config"])
        except ValueError:
            # Preserve the last good checkpoint. An operator can supply the
            # corrected JSON without repeating prior observations or analysis.
            raise ProviderPaused("invalid_stage_data") from None
        self.save(**{name: valid}, **private)

    def retry_questions(self):
        return False

    def prepare_plan(self, page):
        if "plan" in self.data:
            return
        skills = self.services.planning_skills
        if self.services.cloud:
            skills = getattr(self.business, "planning_skills", None)
        if self.fixture or (not skills and "extraction" not in self.data):
            self.business_step("plan", "3-5", page)
            return
        while "plan" not in self.data:
            step = planning.next_step(self.data)
            if (
                step == "jobs"
                and (self.services.choose_offer or self.services.cloud)
                and len(self.data["extraction"]["offers"]) > 1
            ):
                raise ProviderPaused("awaiting_offer")
            self.save(stage=str(3 + planning.STAGES.index(step)))
            if (
                self.data.get("manual_steps")
                or self.data.get("manual_planning")
                or not skills
                or step not in skills
            ):
                raise ProviderPaused("awaiting_" + planning.WAITING[step])
            task = skills[step]
            if step == "prompts" and self.data.get("cloud_prompt_retry"):
                task += (
                    "\nThe previous draft failed validation. Generate a fresh set. "
                    "Use only generic categories, no names or domains. Repeat the exact "
                    "local city in every question. Check six distinct intents in order "
                    "per job and number IDs consecutively from p1 across all jobs."
                )
            depth = self.data["config"].get("depth")
            if step == "jobs" and depth and self.business is not None:
                task += f"\nThis audit permits at most {max(1, depth - 1)} jobs in total."
                if self.services.cloud:
                    task += " Use that many only when the page supports distinct buyer goals."
            result = self.generate(task, planning.planning_input(self.data))
            try:
                fields = planning.checkpoint(self.data, step, result)
                if self.services.cloud and step == "prompts":
                    validate_live_prompts(self.data, result)
                if self.services.cloud and step == "jobs":
                    fields["jtbd"]["jobs"] = fields["jtbd"]["jobs"][:max(1, depth - 1)]
            except ValueError as exc:
                if step == "prompts" and self.retry_questions():
                    continue
                # Permit a manual correction at this exact checkpoint. A model
                # response or a validation trace must never appear in the logs.
                code = str(exc)
                self.save(
                    manual_planning=True,
                    planning_error=code
                    if code.isascii()
                    and code.replace("_", "").isalpha()
                    and len(code) < 50
                    else "invalid_stage_data",
                )
                raise ProviderPaused("awaiting_" + planning.WAITING[step]) from None
            self.save(**fields)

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
            # A submitted receipt owns this audit's provider/repeat group.
            # The store prevents manual answers and replacement submissions.
            if entry["state"] != "submitted" or "imported_from" in self.data:
                blocked("batch_mismatch")
            saved = tuple(a for a in self.data["answers"] if batch_key(a) == group)
            self.save(stage="7")
            try:
                result = olostep.collect(
                    self.services.olostep_key,
                    provider,
                    entry["id"],
                    items,
                    on_answer=lambda a: self._record(a, "olostep"),
                    before_request=self._guard_batch,
                    **({"saved_answers": saved} if saved else {}),
                    **(
                        {"allow_partial": True}
                        if self.services.cloud and job.get("partial")
                        else {}
                    ),
                )
            except ProviderPaused as exc:
                blocked(exc.code)
            if result is not None:
                entry["state"] = "received"
            self.save(batches=batches, batch_job=None, batch_error=None)
        self.data = self.store.get(self.id)

    def _grok(self, attempt_id):
        from infrastructure.integrations import grok

        calls = dict(self.data.get("grok_dispatches", {}))
        slot = next((a for a in self.data["attempts"] if a["id"] == attempt_id), None)
        if (
            not slot
            or slot["provider"] != "grok"
            or attempt_id in calls
            or any(a["id"] == attempt_id for a in self.data["answers"])
        ):
            raise ValueError("invalid_dispatch")
        if not self.services.grok_enabled():
            self.save(grok_job=None, grok_error="grok_disabled")
            raise ProviderPaused("awaiting_answers")
        calls[attempt_id] = {"state": "sending", "model": grok.MODEL}
        try:
            self.reserve("grok", grok_dispatches=calls, grok_job=None, stage="6")
        except QuotaExceeded:
            self.save(grok_job=None, grok_error="quota_grok")
            raise ProviderPaused("awaiting_answers") from None

        def guard():
            if (
                not self.services.grok_enabled()
                or self.store.get(self.id)["status"] != "running"
            ):
                raise ProviderPaused("grok_disabled")

        try:
            answer = run_attempt(
                slot,
                slot["question_text"],
                lambda question: grok.ask(
                    self.services.grok_key,
                    question,
                    verified_until=self.services.grok_until,
                    before_request=guard,
                ),
            )
        except grok.SubmissionBlocked as exc:
            self.store.finish_grok(self.id, attempt_id, blocked=exc.code)
            raise ProviderPaused("awaiting_answers") from None
        except ProviderPaused as exc:
            self.store.finish_grok(self.id, attempt_id, unknown=exc.code)
            raise ProviderPaused("submission_unknown") from None
        self.store.finish_grok(
            self.id, attempt_id, answer={**answer, "origin": "grok_api"}
        )
        self.data = self.store.get(self.id)

    def survey(self):
        questions = self.data["plan"]["questions"]
        if "attempts" not in self.data:
            attempts = freeze_attempts(
                questions, build_attempts(questions, **self.data["config"])
            )
            self.save(stage="6")
            if self.fixture:
                self.save(attempts=attempts)
            else:
                try:
                    self.reserve("survey", len(attempts), attempts=attempts)
                except QuotaExceeded as exc:
                    if exc.kind == "survey" and self.store.pause_unreserved_plan(
                        self.id
                    ):
                        # The store already paused this run at the last editable step.
                        raise Stopped() from None
                    raise
        elif any("question_text" not in a for a in self.data["attempts"]):
            self.save(attempts=freeze_attempts(questions, self.data["attempts"]))
        if self.data.get("batch_job"):
            self._batch(self.data["batch_job"])
        if self.data.get("grok_job"):
            self._grok(self.data["grok_job"])
        if self.fixture:
            for attempt in self.data["attempts"]:
                question = attempt["question_text"]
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
        self.prepare_plan(page)
        self.survey()
        answers = self.data["answers"]
        if not any(a["status"] == "ok" for a in answers):
            self.save(status="failed", error_code="no_usable_answers")
            return
        plan = self.data["plan"]
        self.business_step("competitors", "8", planning.competitor_offer(plan), answers)
        rivals = self.data["competitors"]
        seen = {p["competitor_id"] for p in self.data.get("pages", [])}
        remaining = [c for c in rivals if c.get("url") and c["id"] not in seen]
        if remaining or "pages" not in self.data:
            self.save(stage="9", pages=self.data.get("pages", []))

            def checkpoint(page):
                self.save(pages=[*self.data["pages"], page])

            fetch_competitor_pages(
                remaining,
                self.fetch,
                on_page=checkpoint,
                follow_related=not self.services.cloud,
            )
        pages = self.data["pages"]
        compare = getattr(self.business, "comparison", None)
        if callable(compare) and "comparison" not in self.data:
            self.save(stage="9")
            rows = compare(*deepcopy((plan, rivals, pages)), self.generate)
            self.save(comparison=rows)
        report_plan = plan
        if "comparison" in self.data:
            report_plan = {**plan, "comparison": self.data["comparison"]}
        self.business_step("report", "11-14", report_plan, answers, rivals, pages)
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
