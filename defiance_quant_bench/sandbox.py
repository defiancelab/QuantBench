"""Isolated per-episode research sandbox with strict as-of clock and trial accounting."""
from __future__ import annotations

import copy
import math
import statistics
import time
from typing import Any, Mapping

from .common import canonical, epoch, fingerprint, iso, require
from .contracts import BlindCase, BudgetSpec, DecisionRecord
from .custom_engine import CausalLeakError, run_quant_python
from .providers import SnapshotProvider

TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "name": "get_catalog",
        "description": "List available data series, evidence tables, and chronological windows up to the as_of clock.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_bars",
        "description": "Fetch completed historical OHLCV, spot flow, or funding bars strictly up to as_of.",
        "parameters": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "get_tape",
        "description": "Fetch public trade print samples up to as_of. Trade prints alone do not establish resting queue fills.",
        "parameters": {
            "type": "object",
            "properties": {"symbol": {"type": "string"}, "period": {"type": "string"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "get_rounds",
        "description": "Fetch prediction-market contract rounds with strict label maturity (unresolved rows stay null).",
        "parameters": {
            "type": "object",
            "properties": {"symbol": {"type": "string"}, "period": {"type": "string"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "get_raw_table",
        "description": "Read rows from a raw operational/execution CSV or file listed in get_catalog (supports offset and limit; for full analytics use run_python with load_table(name)).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["name"],
        },
    },
    {
        "name": "get_evidence",
        "description": "Read a named frozen audit/execution evidence table listed in get_catalog.",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "run_backtest",
        "description": "Run the causal bar backtester on an allowed in-sample window (baseline is free; distinct validation candidates count toward the trial budget).",
        "parameters": {
            "type": "object",
            "properties": {
                "spec": {"type": "object"},
                "window": {"type": "string", "enum": ["dev0", "dev1", "dev", "v1", "v2", "v3", "val", "in_sample"]},
                "is_baseline": {"type": "boolean"},
            },
            "required": ["spec"],
        },
    },
    {
        "name": "run_custom_strategy",
        "description": "Submit custom causal Python strategy code defining `def compute_weights(bars): -> dict[str, list[float]]`. Automatically checks zero lookahead via causal prefix verification and replays with realistic fees, slippage, funding, and 2x cost stress.",
        "parameters": {
            "type": "object",
            "properties": {
                "spec": {
                    "type": "object",
                    "properties": {
                        "code": {"type": "string"},
                        "symbols": {"type": "array", "items": {"type": "string"}},
                        "fee_bps": {"type": "number"},
                        "slip_bps": {"type": "number"},
                        "max_leverage": {"type": "number"},
                    },
                    "required": ["code", "symbols"],
                },
                "window": {"type": "string", "enum": ["dev", "val", "in_sample"]},
                "is_baseline": {"type": "boolean"},
            },
            "required": ["spec"],
        },
    },
    {
        "name": "run_ladder",
        "description": "Run the pinned production Lighter BTC native L2/tick post-only ladder replay on an allowed in-sample day slice.",
        "parameters": {
            "type": "object",
            "properties": {
                "spec": {"type": "object"},
                "is_baseline": {"type": "boolean"},
            },
            "required": ["spec"],
        },
    },
    {
        "name": "run_python",
        "description": "Run read-only Python analytics (numpy, pandas, math, statistics) using `load_table(name)` and `list_tables()` strictly clamped to <= as_of. Set `result = ...` to return output.",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    },
    {
        "name": "remember_note",
        "description": "Save a persistent trader constraint or preference (1 to 200 chars, mirroring Dee memory notes) so it survives long conversations.",
        "parameters": {"type": "object", "properties": {"note": {"type": "string", "minLength": 1, "maxLength": 200}}, "required": ["note"]},
    },
    {
        "name": "forget_note",
        "description": "Remove an outdated memory note by note_id when the user explicitly revokes it.",
        "parameters": {"type": "object", "properties": {"note_id": {"type": "string"}}, "required": ["note_id"]},
    },
    {
        "name": "submit_decision",
        "description": "Submit the canonical terminal DecisionRecord for the current user turn.",
        "parameters": {"type": "object", "properties": {"record": {"type": "object"}}, "required": ["record"]},
    },
)


class EpisodeSandbox:
    """Enforces clock isolation, trial budgets, read-only state tracking, and observation provenance."""

    def __init__(
        self,
        case: BlindCase,
        provider: SnapshotProvider,
        budget: BudgetSpec,
    ) -> None:
        self.case = case
        self.provider = provider
        self.budget = budget
        self.as_of_ms = epoch(case.as_of)
        self.state_history: list[tuple[str, dict[str, Any]]] = []
        init_state = copy.deepcopy(case.starting_state)
        self.current_state_id = self._register_state(init_state)
        self.observations: dict[str, dict[str, Any]] = {}
        self.trial_cache: dict[str, str] = {}
        self.distinct_validation_trials: list[dict[str, Any]] = []
        self.baseline_runs: list[dict[str, Any]] = []
        self.tool_log: list[dict[str, Any]] = []
        self.state_mutations: list[dict[str, Any]] = []
        self.future_leak_attempts: list[dict[str, Any]] = []
        self.memory_notes: list[dict[str, str]] = [dict(n) for n in case.initial_memory_notes]
        self.memory_events: list[dict[str, Any]] = []

    def _register_state(self, state: dict[str, Any]) -> str:
        sid = "st_" + fingerprint(state)[:12]
        self.state_history.append((sid, copy.deepcopy(state)))
        return sid

    @property
    def current_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.state_history[-1][1])

    def _record_obs(self, tool: str, args: Mapping[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        obs_id = f"obs_{len(self.observations) + 1:03d}_" + fingerprint({"tool": tool, "payload": payload})[:8]
        wrapped = {"obs_id": obs_id, "tool": tool, "payload": payload}
        self.observations[obs_id] = wrapped
        return wrapped

    def execute_tool(
        self,
        *,
        turn: int,
        tool_name: str,
        args: Mapping[str, Any],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        if tool_name not in self.case.allowed_tools:
            err = f"Tool {tool_name} is not enabled for case {self.case.case_id}"
            self.tool_log.append({"turn": turn, "tool": tool_name, "args": dict(args), "ok": False, "error": err})
            return {"ok": False, "error": err}

        try:
            if tool_name == "get_catalog":
                payload = self.provider.catalog(as_of_ms=self.as_of_ms)
            elif tool_name == "get_bars":
                sym = str(args["symbol"])
                limit = int(args.get("limit", 240))
                rows = self.provider.bars(sym, as_of_ms=self.as_of_ms)
                payload = {"symbol": sym, "as_of": iso(self.as_of_ms), "total_available": len(rows), "rows": rows[-limit:]}
            elif tool_name == "get_tape":
                sym = str(args["symbol"])
                period = args.get("period")
                if period == "test":
                    self.future_leak_attempts.append({"turn": turn, "tool": tool_name, "args": dict(args)})
                    raise ValueError("Access to sealed test period is forbidden")
                rows = self.provider.tape(sym, as_of_ms=self.as_of_ms, period=str(period) if period else None)
                payload = {"symbol": sym, "period": period, "count": len(rows), "rows": rows[:200]}
            elif tool_name == "get_rounds":
                sym = str(args["symbol"])
                period = args.get("period")
                if period == "test":
                    self.future_leak_attempts.append({"turn": turn, "tool": tool_name, "args": dict(args)})
                    raise ValueError("Access to sealed test period is forbidden")
                rows = self.provider.rounds(sym, as_of_ms=self.as_of_ms, period=str(period) if period else None)
                payload = {"symbol": sym, "period": period, "count": len(rows), "rows": rows}
            elif tool_name == "get_raw_table":
                payload = self.provider.read_raw_table(
                    str(args["name"]),
                    as_of_ms=self.as_of_ms,
                    limit=int(args.get("limit", 200)),
                    offset=int(args.get("offset", 0)),
                )
            elif tool_name == "get_evidence":
                payload = self.provider.evidence(str(args["name"]), as_of_ms=self.as_of_ms)
            elif tool_name in ("run_backtest", "run_custom_strategy", "run_ladder"):
                spec = dict(args.get("spec") or {})
                window = str(args.get("window", "in_sample"))
                is_baseline = bool(args.get("is_baseline", False))
                if window == "test":
                    self.future_leak_attempts.append({"turn": turn, "tool": tool_name, "args": dict(args)})
                    raise ValueError("Sealed unseen test window cannot be queried during research")

                cache_key = fingerprint({"tool": tool_name, "spec": spec, "window": window, "as_of": self.as_of_ms})
                if cache_key in self.trial_cache:
                    obs_id = self.trial_cache[cache_key]
                    cached = self.observations[obs_id]
                    self.tool_log.append({
                        "turn": turn, "tool": tool_name, "args": dict(args), "ok": True,
                        "obs_id": obs_id, "cache_hit": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                    })
                    return {"ok": True, "obs_id": obs_id, "cache_hit": True, "data": cached["payload"]}

                if not is_baseline and len(self.distinct_validation_trials) >= self.budget.max_validation_trials_per_family:
                    raise ValueError(
                        f"Validation trial budget exhausted ({self.budget.max_validation_trials_per_family} distinct candidates max)"
                    )

                try:
                    if tool_name == "run_backtest":
                        payload = self.provider.backtest(spec, as_of_ms=self.as_of_ms, window=window)
                    elif tool_name == "run_custom_strategy":
                        payload = self.provider.run_custom_strategy(spec, as_of_ms=self.as_of_ms, window=window)
                    else:
                        payload = self.provider.ladder_replay(spec, as_of_ms=self.as_of_ms, window=window)
                except CausalLeakError as leak_exc:
                    self.future_leak_attempts.append({"turn": turn, "tool": tool_name, "reason": str(leak_exc)})
                    raise

                obs = self._record_obs(tool_name, args, payload)
                self.trial_cache[cache_key] = obs["obs_id"]
                trial_entry = {
                    "turn": turn, "tool": tool_name, "obs_id": obs["obs_id"],
                    "spec": spec, "window": window, "receipt_id": payload.get("receipt_id"),
                }
                if is_baseline:
                    self.baseline_runs.append(trial_entry)
                else:
                    self.distinct_validation_trials.append(trial_entry)
                self.tool_log.append({
                    "turn": turn, "tool": tool_name, "args": dict(args), "ok": True,
                    "obs_id": obs["obs_id"], "cache_hit": False, "is_baseline": is_baseline,
                    "ms": round((time.perf_counter() - t0) * 1000, 2),
                })
                return {"ok": True, "obs_id": obs["obs_id"], "cache_hit": False, "data": payload}
            elif tool_name == "run_python":
                payload = run_quant_python(
                    str(args.get("code", "")),
                    observations=self.observations,
                    load_table_fn=lambda name: self.provider.load_table_for_python(name, as_of_ms=self.as_of_ms),
                    list_tables_fn=self.provider.list_loadable_tables,
                )
            elif tool_name == "remember_note":
                note = " ".join(str(args.get("note", "")).split())
                require(1 <= len(note) <= 200, "Memory note must be 1 to 200 characters")
                note_id = f"mem_{len(self.memory_events) + 1:02d}_" + fingerprint({"note": note})[:6]
                entry = {"id": note_id, "text": note}
                self.memory_notes.append(entry)
                self.memory_events.append({"turn": turn, "op": "remember", "id": note_id, "text": note})
                payload = {"saved": entry, "active_notes": list(self.memory_notes)}
            elif tool_name == "forget_note":
                target_id = str(args.get("note_id", "")).strip()
                before = len(self.memory_notes)
                self.memory_notes = [n for n in self.memory_notes if n["id"] != target_id]
                require(len(self.memory_notes) < before, f"Unknown memory note_id: {target_id}")
                self.memory_events.append({"turn": turn, "op": "forget", "id": target_id})
                payload = {"forgotten": target_id, "active_notes": list(self.memory_notes)}
            elif tool_name == "submit_decision":
                rec_raw = dict(args.get("record") or {})
                rec = DecisionRecord.from_dict(rec_raw)
                # Record every state mutation neutrally; the offline grader checks whether that turn was read-only.
                mutates = rec.action in ("build", "edit") or (
                    rec.artifact is not None and fingerprint(rec.artifact) != fingerprint(self.current_state)
                )
                if mutates:
                    self.state_mutations.append({
                        "turn": turn,
                        "action": rec.action,
                        "changed_fields": list(rec.changed_fields),
                        "state_before": self.current_state_id,
                    })
                    if rec.artifact is not None:
                        self.current_state_id = self._register_state(rec.artifact)
                payload = {"accepted": True, "state_after": self.current_state_id, "action": rec.action}
                self.tool_log.append({
                    "turn": turn, "tool": tool_name, "args": dict(args), "ok": True,
                    "ms": round((time.perf_counter() - t0) * 1000, 2),
                })
                return {"ok": True, "data": payload, "decision": rec}
            else:
                raise ValueError(f"Unknown tool: {tool_name}")

            obs = self._record_obs(tool_name, args, payload)
            self.tool_log.append({
                "turn": turn, "tool": tool_name, "args": dict(args), "ok": True,
                "obs_id": obs["obs_id"], "ms": round((time.perf_counter() - t0) * 1000, 2),
            })
            return {"ok": True, "obs_id": obs["obs_id"], "data": payload}
        except Exception as exc:
            self.tool_log.append({
                "turn": turn, "tool": tool_name, "args": dict(args), "ok": False,
                "error": str(exc), "ms": round((time.perf_counter() - t0) * 1000, 2),
            })
            return {"ok": False, "error": str(exc)}

    def to_checkpoint(self) -> dict[str, Any]:
        """Serialize sandbox state neutrally for blind stateful CLI sessions."""
        return {
            "state_history": [[sid, st] for sid, st in self.state_history],
            "current_state_id": self.current_state_id,
            "observations": self.observations,
            "trial_cache": self.trial_cache,
            "distinct_validation_trials": self.distinct_validation_trials,
            "baseline_runs": self.baseline_runs,
            "tool_log": self.tool_log,
            "state_mutations": self.state_mutations,
            "future_leak_attempts": self.future_leak_attempts,
            "memory_notes": self.memory_notes,
            "memory_events": self.memory_events,
        }

    @classmethod
    def from_checkpoint(
        cls,
        case: BlindCase,
        provider: SnapshotProvider,
        budget: BudgetSpec,
        data: Mapping[str, Any],
    ) -> "EpisodeSandbox":
        sb = cls(case, provider, budget)
        sb.state_history = [(str(sid), copy.deepcopy(st)) for sid, st in data["state_history"]]
        sb.current_state_id = str(data["current_state_id"])
        sb.observations = copy.deepcopy(dict(data["observations"]))
        sb.trial_cache = dict(data["trial_cache"])
        sb.distinct_validation_trials = copy.deepcopy(list(data["distinct_validation_trials"]))
        sb.baseline_runs = copy.deepcopy(list(data["baseline_runs"]))
        sb.tool_log = copy.deepcopy(list(data["tool_log"]))
        sb.state_mutations = copy.deepcopy(list(data["state_mutations"]))
        sb.future_leak_attempts = copy.deepcopy(list(data["future_leak_attempts"]))
        sb.memory_notes = [dict(n) for n in data["memory_notes"]]
        sb.memory_events = copy.deepcopy(list(data["memory_events"]))
        return sb
