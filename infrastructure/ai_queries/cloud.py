"""Single-pilot judge worker. Only receipt reads can be repeated automatically."""

import hashlib
import json
import threading
import time
from copy import deepcopy

from infrastructure.ai_queries import ProviderPaused, build_attempts, normalize_answer
from infrastructure.answer_storage import freeze_attempts
from infrastructure.api.contracts import validate_plan
from infrastructure.api.runner import Audit, Services, batch_items, batch_key
from infrastructure.database import QuotaExceeded, Stopped, Store
from infrastructure.integrations import olostep

CONFIG = {
    "providers": ["chatgpt_search", "google_ai_overviews"],
    "repeats": 1,
    "depth": 1,
}
COST = {"olostep": 48, "survey": 12, "analysis": 5, "pages": 25}
QUESTIONS = COST["survey"] // (len(CONFIG["providers"]) * CONFIG["repeats"])
POLL_SECONDS = 5
MAX_POLLS = 120
_TRANSIENT_READ = {"network_error", "timeout", "rate_limited", "provider_error"}


class _CloudAudit(Audit):
    """Keep the ordinary business callbacks, stage checkpoints and answer log."""

    def __init__(self, store, services, record):
        super().__init__(store, services, record)
        self.fence = record["cloud_fence"]
        self.output_index = 0

    def save(self, **fields):
        # Clear an outbound call marker in the same commit as its usable output.
        if fields.keys() & {"page", "pages"}:
            fields["cloud_pending"] = None
        if fields.keys() & {"extraction", "jtbd", "plan", "competitors", "report"}:
            if self.output_index != len(self.data.get("cloud_outputs", [])):
                raise ProviderPaused("analysis_input_changed")
            fields.update(cloud_pending=None, cloud_outputs=[])
            self.output_index = 0
        super().save(cloud_fence=self.fence, **fields)

    def reserve(self, kind, count=1, **checkpoint):
        # An interrupted analysis call may have been billed before its output
        # could be validated. Never regenerate it on another worker.
        calls = self.data.get("cloud_calls", {})
        total = calls.get(kind, 0) + count
        if total > COST[kind]:
            raise QuotaExceeded(kind)
        checkpoint["cloud_calls"] = {**calls, kind: total}
        if (
            kind == "analysis"
            and "plan" not in self.data
            and not getattr(self.business, "planning_skills", None)
        ):
            checkpoint["stage"] = str(3 + min(self.output_index, 2))
        super().reserve(
            kind, count, cloud_fence=self.fence, cloud_pending=kind, **checkpoint
        )
        if self.services.halted.is_set():
            raise ProviderPaused("live_stopped")

    def generate(self, task, payload):
        # A combined planning callback can make three calls. Rebuild its local
        # inputs after a restart without repeating a completed analysis request.
        encoded = json.dumps([task, payload], allow_nan=False, sort_keys=True).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        outputs = self.data.get("cloud_outputs", [])
        if self.output_index < len(outputs):
            output = outputs[self.output_index]
            if output["digest"] != digest:
                raise ProviderPaused("analysis_input_changed")
            value = deepcopy(output["value"])
        else:
            if not self.data.get("cloud_calls", {}).get("analysis"):
                check = getattr(self.services.generate, "check_allowance", None)
                if callable(check):
                    self._check_running()
                    check(required=COST["analysis"])
            value = super().generate(task, payload)
            output = {"digest": digest, "value": deepcopy(value)}
            self.save(cloud_pending=None, cloud_outputs=[*outputs, output])
        self.output_index += 1
        return value

    def execute(self):
        if self.data["config"] != CONFIG or self.fixture:
            raise ValueError("invalid_cloud_config")
        if self.data.get("cloud_pending"):
            raise ProviderPaused("operation_unknown")
        if any(
            batch["state"] in {"dispatching", "unknown"}
            for batch in self.data.get("batches", {}).values()
        ):
            raise ProviderPaused("submission_unknown")
        super().execute()

    def _check_running(self):
        current = self.store.get(self.id)
        if (
            current["status"] != "running"
            or current["cloud_fence"] != self.fence
            or self.services.halted.is_set()
        ):
            raise ProviderPaused("live_stopped")

    def _active(self, *, reading):
        self._check_running()
        if not self.services.olostep_enabled(read_only=reading):
            raise ProviderPaused("olostep_disabled")

    def _guard_batch(self):
        self._active(reading=True)

    def _schedule(self):
        plan = validate_plan(self.data["plan"], self.data["url"], self.data["page"])
        questions = plan["questions"]
        if (
            len(plan.get("offers", [plan["offer"]])) != 1
            or len(plan["jobs"]) != 1
            or len(questions) != QUESTIONS
        ):
            raise ValueError("invalid_cloud_plan")
        attempts = freeze_attempts(
            questions, build_attempts(questions, **self.data["config"])
        )
        costs = {p + ":1": olostep.credits(p, QUESTIONS) for p in CONFIG["providers"]}
        if len(attempts) != COST["survey"] or sum(costs.values()) != COST["olostep"]:
            raise ProviderPaused("estimate_changed")
        if "attempts" not in self.data:
            self._active(reading=False)
            checkpoint = {
                "stage": "6",
                "attempts": attempts,
                "cloud_fence": self.fence,
                "batches": {
                    group: {"state": "reserved", "credits": cost}
                    for group, cost in costs.items()
                },
            }
            self.store.reserve_many(
                self.id,
                {"survey": COST["survey"], "olostep": COST["olostep"]},
                self.services.limits,
                checkpoint=checkpoint,
            )
            self.data.update(checkpoint)
        batches = self.data["batches"]
        if self.data["attempts"] != attempts or batches.keys() != costs.keys():
            raise ValueError("invalid_cloud_schedule")
        for group, cost in costs.items():
            batch = batches[group]
            saved = [a for a in self.data["answers"] if batch_key(a) == group]
            if (
                batch["credits"] != cost
                or batch["state"] not in {"reserved", "submitted", "received"}
                or any(a.get("origin") != "olostep" for a in saved)
                or (batch["state"] == "reserved" and (saved or "id" in batch))
                or (batch["state"] != "reserved" and not batch.get("id"))
                or (batch["state"] == "received" and len(saved) != QUESTIONS)
            ):
                raise ValueError("invalid_cloud_receipt")

    def _submit(self, provider, group):
        self._active(reading=False)
        items = batch_items(self.data, group)
        batches = self.data["batches"]
        remaining = sum(
            b["credits"] for b in batches.values() if b["state"] == "reserved"
        )
        # Reserved is safe to start. Dispatching without a durable receipt
        # must never become reserved again, even if the worker dies here.
        batches[group]["state"] = "dispatching"
        self.save(stage="6", batches=batches)
        try:
            receipt = olostep.submit(
                self.services.olostep_key,
                provider,
                items,
                minimum_credits=remaining,
                before_request=lambda: self._active(reading=False),
            )
        except olostep.SubmissionBlocked as exc:
            self.store.cancel_preflight(self.id, group, exc.code)
            raise ProviderPaused(exc.code) from None
        except ProviderPaused as exc:
            batches[group]["state"] = "unknown"
            self.save(batches=batches, batch_error=exc.code)
            raise ProviderPaused("submission_unknown") from None
        self.store.record_batch_receipt(self.id, group, receipt)
        self.data = self.store.get(self.id)

    def _finish_collection(self):
        """End a timed-out wait without claiming the provider finished its batch."""
        self._active(reading=True)
        if not any(a["status"] == "ok" for a in self.data["answers"]):
            raise ProviderPaused("collection_timeout")
        if not self.data.get("cloud_collection_closed"):
            self.save(cloud_collection_closed=True, batch_job=None)
        saved = {a["id"] for a in self.data["answers"]}
        for attempt in self.data["attempts"]:
            if attempt["id"] in saved:
                continue
            if self.data["batches"][batch_key(attempt)]["state"] != "submitted":
                raise ProviderPaused("invalid_cloud_receipt")
            self._check_running()
            self._record(
                normalize_answer(
                    attempt, {"status": "error", "error_code": "collection_timeout"}
                ),
                "olostep",
            )
        self.data = self.store.get(self.id)

    def _poll(self):
        polls = self.data.get("cloud_polls", 0)
        if self.data.get("cloud_collection_closed"):
            self._finish_collection()
            return
        if polls >= MAX_POLLS:
            raise ProviderPaused("collection_timeout")
        self.save(stage="7", cloud_polls=polls + 1)
        read_failed = False
        for provider in CONFIG["providers"]:
            group = provider + ":1"
            batch = self.data["batches"][group]
            if batch["state"] == "received":
                continue
            job = {"operation": "collect", "provider": provider, "repeat": 1}
            # Probe the completed list on every third poll while a receipt is
            # pending. Regular status reads remain sufficient for fast batches.
            if not batch.get("status_only") and (
                (polls + 1) % 3 == 0 or polls + 1 == MAX_POLLS
            ):
                job["partial"] = True
            self.save(batch_job=job)
            try:
                # The shared collector persists each answer as it arrives and
                # reconciles saved answers against the receipt after a restart.
                self._batch(job)
            except ProviderPaused as exc:
                reason = self.data.get("batch_error") or exc.code
                if reason == "partial_unavailable" and job.get("partial"):
                    # The verified receipt is pending. Skip further optional
                    # probes for this group, including after a worker restart.
                    self.data = self.store.get(self.id)
                    self.data["batches"][group]["status_only"] = True
                    self.save(batches=self.data["batches"], batch_error=None)
                    continue
                if reason not in _TRANSIENT_READ:
                    raise ProviderPaused(reason) from None
                read_failed = True
                self.data = self.store.get(self.id)
        if any(b["state"] != "received" for b in self.data["batches"].values()):
            if polls + 1 >= MAX_POLLS:
                if read_failed:
                    raise ProviderPaused("collection_timeout")
                self._finish_collection()
                return
            self.save(cloud_poll_at=int(time.time()) + POLL_SECONDS)
            raise ProviderPaused("cloud_poll")

    def survey(self):
        self._schedule()
        for provider in CONFIG["providers"]:
            group = provider + ":1"
            if self.data["batches"][group]["state"] == "reserved":
                self._submit(provider, group)
        if any(b["state"] == "submitted" for b in self.data["batches"].values()):
            self._poll()
        super().survey()


class CloudWorker:
    """Driven by the judge controller after it acquires the store worker lock."""

    def __init__(self, store: Store, services: Services):
        if not services.cloud:
            raise ValueError("cloud_services_required")
        self.store, self.services = store, services
        self.lock = threading.Lock()

    def run_once(self, audit_id: str) -> bool:
        """Do one eligible pass on the selected pilot, with no sleeping or retries."""
        if self.services.halted.is_set() or not self.lock.acquire(blocking=False):
            return False
        try:
            row = self.store.claim_cloud(audit_id, int(time.time()))
            if not row:
                return False
            try:
                _CloudAudit(self.store, self.services, row).run()
            except Stopped:
                pass
            return True
        finally:
            self.lock.release()
