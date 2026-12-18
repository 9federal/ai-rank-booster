"""Bounded judge audits. Only receipt reads can be repeated automatically."""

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

LIVE_NAMES = ("Quick", "Repeat", "Two jobs", "Pilot")
ANALYSIS_BATCH = 12


def live_config(depth):
    if type(depth) is not int or not 1 <= depth <= len(LIVE_NAMES):
        raise ValueError("invalid_depth")
    return {
        "providers": ["chatgpt_search", "google_ai_overviews"],
        "repeats": 1 if depth == 1 else 2,
        "depth": depth,
    }


def question_limit(config):
    return 6 * max(1, config["depth"] - 1)


def groups(config):
    for repeat in range(1, config["repeats"] + 1):
        for provider in config["providers"]:
            yield f"{provider}:{repeat}", provider, repeat


def budget(config, questions=None):
    """The maximum at admission, or the exact deduplicated schedule before dispatch."""
    count = question_limit(config) if questions is None else questions
    attempts = count * len(config["providers"]) * config["repeats"]
    chunks = (attempts + ANALYSIS_BATCH - 1) // ANALYSIS_BATCH
    return {
        "olostep": 8 * count * config["repeats"],
        "survey": attempts,
        "analysis": 3 + 2 * chunks,
        "pages": 25,
    }


# The deployment's lifetime ceilings remain denominated in Quick audits.
CONFIG = live_config(1)
COST = budget(CONFIG)
QUESTIONS = question_limit(CONFIG)
POLL_SECONDS = 5
MAX_POLLS = 120
_TRANSIENT_READ = {"network_error", "timeout", "rate_limited", "provider_error"}


class _CloudAudit(Audit):
    """Keep the ordinary business callbacks, stage checkpoints and answer log."""

    def __init__(self, store, services, record):
        super().__init__(store, services, record)
        self.fence = record["cloud_fence"]
        self.output_index = 0
        self.allowance = COST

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
        if total > self.allowance[kind]:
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
        # Bound both model context and output size. Merge per-answer results
        # before the team's validators calculate the whole audit's metrics.
        if (
            isinstance(payload, dict)
            and len(payload.get("answers", [])) > ANALYSIS_BATCH
            and (set(payload) == {"offer", "answers"} or "coverage" in payload)
        ):
            from infrastructure.api.team import generate_in_batches

            return generate_in_batches(task, payload, self._generate, ANALYSIS_BATCH)
        return self._generate(task, payload)

    def _generate(self, task, payload):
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
                    check(required=self.allowance["analysis"])
            value = super().generate(task, payload)
            output = {"digest": digest, "value": deepcopy(value)}
            self.save(cloud_pending=None, cloud_outputs=[*outputs, output])
        self.output_index += 1
        return value

    def retry_questions(self):
        from infrastructure.database.judge import claim_question_retry

        if self.data.get("cloud_prompt_retry") or self.data.get("attempts"):
            return False
        self._active(reading=False)
        remaining = (
            self.allowance["analysis"] - self.data["cloud_calls"]["analysis"] + 1
        )
        if (
            self.store.usage().get("analysis", 0) + remaining
            > self.services.limits["analysis"]
        ):
            return False
        check = getattr(self.services.generate, "check_allowance", None)
        if callable(check):
            check(required=remaining)
        # Retire only a known invalid draft. The retry marker survives restarts.
        if not claim_question_retry(
            self.store, self.id, self.fence, self.services.limits["analysis"]
        ):
            return False
        self.data.update(cloud_prompt_retry=True, cloud_outputs=[])
        self.output_index = 0
        self.allowance["analysis"] += 1
        return True

    def execute(self):
        config = self.data["config"]
        if config != live_config(config.get("depth")) or self.fixture:
            raise ValueError("invalid_cloud_config")
        self.allowance = budget(config)
        if self.data.get("cloud_prompt_retry"):
            self.allowance["analysis"] += 1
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
        config = self.data["config"]
        if (
            len(plan.get("offers", [plan["offer"]])) != 1
            or not 1 <= len(plan["jobs"]) <= max(1, config["depth"] - 1)
            or not 6 <= len(questions) <= 6 * len(plan["jobs"])
        ):
            raise ValueError("invalid_cloud_plan")
        attempts = freeze_attempts(
            questions, build_attempts(questions, **self.data["config"])
        )
        costs = {g: olostep.credits(p, len(questions)) for g, p, _ in groups(config)}
        actual = budget(config, len(questions))
        if (
            len(attempts) != actual["survey"]
            or sum(costs.values()) != actual["olostep"]
        ):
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
                {"survey": actual["survey"], "olostep": actual["olostep"]},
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
                or (batch["state"] == "received" and len(saved) != len(questions))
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
        checkpoint = {}
        if self.data["config"]["repeats"] > 1:
            # Pace the additional work at the team's 20 items per minute.
            checkpoint["cloud_dispatch_at"] = int(time.time()) + len(items) * 3
        self.save(stage="6", batches=batches, **checkpoint)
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
        for group, provider, repeat in groups(self.data["config"]):
            batch = self.data["batches"][group]
            if batch["state"] != "submitted":
                continue
            job = {"operation": "collect", "provider": provider, "repeat": repeat}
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
        states = {b["state"] for b in self.data["batches"].values()}
        if "reserved" in states and "submitted" not in states:
            self.save(cloud_poll_at=self.data["cloud_dispatch_at"], cloud_polls=0)
            raise ProviderPaused("cloud_poll")
        if "submitted" in states:
            if polls + 1 >= MAX_POLLS:
                if read_failed or "reserved" in states:
                    raise ProviderPaused("collection_timeout")
                self._finish_collection()
                return
            self.save(cloud_poll_at=int(time.time()) + POLL_SECONDS)
            raise ProviderPaused("cloud_poll")

    def survey(self):
        self._schedule()
        for group, provider, _ in groups(self.data["config"]):
            if self.data["batches"][group]["state"] == "reserved":
                if self.data.get("cloud_dispatch_at", 0) > time.time():
                    break
                self._submit(provider, group)
        if any(b["state"] != "received" for b in self.data["batches"].values()):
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
