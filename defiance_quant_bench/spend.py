"""Journal model calls before sending. Costs are a local guard, not a provider billing guarantee."""

from __future__ import annotations

from dataclasses import asdict, replace
from decimal import Decimal, ROUND_CEILING
from math import isfinite
from pathlib import Path
import threading

from .common import fingerprint, read, require
from .contracts import AdapterReply
from .provenance import atomic, run_label

UNIT = 10**9


class SpendLimit(Exception):
    """Insufficient budget to authorize one more request."""


def units(money):
    require(
        type(money) in (int, float) and isfinite(money) and money >= 0,
        "Expected a finite nonnegative USD amount",
    )
    return int((Decimal(str(money)) * UNIT).to_integral_value(rounding=ROUND_CEILING))


def api_config(adapter, limit, per_call):
    require(
        0 < units(per_call) <= units(limit),
        "A positive per-call reservation no larger than the run budget is required",
    )
    return {
        "endpoint": adapter.base_url,
        "temperature": getattr(adapter, "temperature", None),
        "run_limit": units(limit),
        "reservation": units(per_call),
        "unit": "USD 1e-9",
    }


def _reply(payload):
    return AdapterReply(**{**payload, "tool_calls": tuple(payload["tool_calls"])})


class Journal:
    """A request with uncertain billing is never transparently retried."""

    def __init__(self, root, manifest):
        self.path = Path(root) / "calls"
        self.path.mkdir(mode=0o700, exist_ok=True)
        self.config = manifest["api_config"]
        self.manifest = manifest
        self.used = 0
        self._inflight = 0
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self.rows = {}
        self.unpriced = 0
        self.models = set()
        for f in sorted(self.path.glob("*.json")):
            row = read(f)
            require(
                row["sha256"]
                == fingerprint({k: v for k, v in row.items() if k != "sha256"}),
                "Call receipt changed",
            )
            require(
                f.name == self.file(row["case"], row["index"]).name,
                "Unexpected call file",
            )
            require(
                "reply" in row,
                "Unconfirmed provider request. Reconcile the charge before starting a fresh run.",
            )
            self._remember(row)

    def file(self, cid, index):
        return self.path / f"{run_label(cid)}-{index:04d}.json"

    def _remember(self, row):
        cid = row["case"]
        require(
            cid
            in self.manifest["research_case_ids"] + self.manifest["parsing_batch_ids"],
            "Unexpected API case",
        )
        item = _reply(row["reply"])
        require(type(item.cost_reported) is bool, "Unknown billing status")
        amount = units(item.cost_usd)
        require(
            amount <= self.config["reservation"],
            "Provider cost exceeded the reservation. Check pricing before continuing.",
        )
        require(
            item.cost_reported or amount == self.config["reservation"],
            "Unreported cost must use the full reservation",
        )
        require(
            all(
                type(count) is int and count >= 0
                for count in (
                    item.input_tokens,
                    item.output_tokens,
                    item.cached_tokens,
                    item.reasoning_tokens,
                    item.latency_ms,
                )
            ),
            "Missing or invalid provider token usage",
        )
        self.used += amount
        self.unpriced += int(not item.cost_reported)
        self.models.add(item.served_model)
        require(
            len(self.models) == 1, "Provider changed its served model within the run"
        )
        require(self.used <= self.config["run_limit"], "Cost cap exceeded")
        entries = self.rows.setdefault(cid, [])
        require(len(entries) == row["index"], "Incomplete call history")
        entries.append(row)

    def append(self, cid, index, request_hash, send):
        res_amt = self.config["reservation"]
        with self._cond:
            items = self.rows.get(cid, [])
            if index < len(items):
                require(
                    items[index]["request_sha256"] == request_hash,
                    "Request differs from the original run. Cannot resume.",
                )
                return _reply(items[index]["reply"])
            require(index == len(items), "Out-of-sequence request")
            while self.used + self._inflight + res_amt > self.config["run_limit"]:
                if self._inflight == 0 or self.used + res_amt > self.config["run_limit"]:
                    raise SpendLimit
                self._cond.wait()
            self._inflight += res_amt
            row = {"case": cid, "index": index, "request_sha256": request_hash}
            path = self.file(cid, index)
            atomic(path, dict(row, sha256=fingerprint(row)))
        try:
            reply = send()
        except Exception:
            with self._cond:
                self._inflight -= res_amt
                self._cond.notify_all()
            raise
        with self._cond:
            self._inflight -= res_amt
            try:
                if not reply.cost_reported:
                    reply = replace(reply, cost_usd=res_amt / UNIT)
                row["reply"] = asdict(reply)
                atomic(path, dict(row, sha256=fingerprint(row)), replace=True)
                self._remember(row)
                return reply
            finally:
                self._cond.notify_all()

    def verify_submission(self, record):
        with self._lock:
            cid = record.get("case_id", record.get("batch_id"))
            calls = self.rows.get(cid, [])
            require(bool(calls), "Missing API journal")
            if "batch_id" in record:
                require(
                    len(calls) == 1 and calls[0]["reply"]["text"] == record["raw_output"],
                    "Parsing output differs from API receipt",
                )
            else:
                gens = record["generations"]
                require(len(gens) == len(calls), "Missing API generation")
                for gen, row in zip(gens, calls):
                    expected = {
                        **{k: gen[k] for k in ("text", "served_model", "tool_calls")},
                        **gen["usage"],
                    }
                    require(
                        fingerprint(expected) == fingerprint(row["reply"]),
                        "API receipt disagrees with submitted generation",
                    )
            charge = sum(units(x["reply"]["cost_usd"]) for x in calls)
            require(
                abs(charge - units(record["usage"]["cost_usd"])) <= len(calls),
                "Submitted cost differs from call receipts",
            )

    def summary(self):
        with self._lock:
            return {
                "accounted_usd": self.used / UNIT,
                "calls": sum(map(len, self.rows.values())),
                "calls_at_reserved_cost": self.unpriced,
                "reported_models": sorted(self.models),
            }


class MeteredAdapter:
    def __init__(self, adapter, journal, cid):
        self.delegate = adapter
        self.journal = journal
        self.cid = cid
        self.index = 0
        self.name = adapter.name
        self.effort = adapter.effort

    def generate(self, *, system, messages, tools, budget):
        payload = dict(
            system=system,
            messages=messages,
            tools=tools,
            model=self.name,
            effort=self.effort,
            max_tokens=budget.max_generated_tokens_per_call,
        )
        out = self.journal.append(
            self.cid,
            self.index,
            fingerprint(payload),
            lambda: self.delegate.generate(
                system=system, messages=messages, tools=tools, budget=budget
            ),
        )
        self.index += 1
        return out
