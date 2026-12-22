"""Isolated per-episode research sandbox with strict as-of clock and trial accounting."""

from __future__ import annotations

import copy
import time
from typing import Any, Mapping

from .common import epoch, fingerprint, iso, require
from .contracts import BlindCase, BudgetSpec, DecisionRecord
from .custom_engine import CausalLeakError, run_quant_python
from .providers import SnapshotProvider
from .protocol import state_id, observation_id

TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "name": "get_catalog",
        "description": "List available data series, evidence tables, and chronological windows up to the as_of clock.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_bars",
        "description": "Fetch up to 100 recent completed OHLCV/flow/funding bars (default 24) strictly <= as_of. Use run_python with load_table(symbol) for full history.",
        "parameters": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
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
        "description": "Preview up to 100 rows (default 25) from a simulated CSV listed in get_catalog. For full analytics use run_python with load_table(name).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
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
        "description": "Replay a supported draft using its kind and full parameters. fx_equal_risk_carry needs pairs, risk_per_leg_usd, stop_pct (1 for 1%), hold_bars, fee_bps and slip_bps. One free baseline per family across all windows. Each distinct configuration/window counts thereafter.",
        "parameters": {
            "type": "object",
            "properties": {
                "spec": {"type": "object"},
                "window": {"type": "string", "enum": ["dev", "val", "in_sample"]},
                "is_baseline": {"type": "boolean"},
            },
            "required": ["spec"],
        },
    },
    {
        "name": "run_custom_strategy",
        "description": "Submit custom causal Python strategy code defining `def compute_weights(bars): -> dict[str, list[float]]`. Each symbol has a list of bar dictionaries. Return one finite numeric vector per symbol. Next open, exit costs and 2x stress. Visible history uses prefix checks. Future replay releases one bar per decision. np, pd, math, statistics are preloaded (and importable). Use exact filenames. Implement signal, stop, hold and other strategy rules in compute_weights. Return flat when a required input is missing. Account for cash and preserve per-side fee and slip in spec.",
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
                        "net_exposure_cap": {"type": "number"},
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
        "description": "Replay the Lighter BTC draft. Pass spec={day, start_offset_min, duration_min, terms:{levels, spacing, retreat, size, fee, latency}}. Preserve all unrequested terms.",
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
        "description": "Run read-only Python analytics (np, pd, math, statistics are preloaded and importable; print() is captured if result is unset) using `load_table(name)` and `list_tables()` strictly clamped to <= as_of. Set `result = ...` to return structured output.",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    },
    {
        "name": "remember_note",
        "description": "Save a persistent trader constraint or preference (1 to 200 chars, mirroring Dee memory notes) so it survives long conversations.",
        "parameters": {
            "type": "object",
            "properties": {
                "note": {"type": "string", "minLength": 1, "maxLength": 200}
            },
            "required": ["note"],
        },
    },
    {
        "name": "forget_note",
        "description": "Remove an outdated memory note by note_id when the user explicitly revokes it.",
        "parameters": {
            "type": "object",
            "properties": {"note_id": {"type": "string"}},
            "required": ["note_id"],
        },
    },
    {
        "name": "submit_decision",
        "description": "End the turn once. record requires action (explain/build/edit/compare/keep/clarify/decline), finding, evidence (obs_id array), metrics (array of {key,value,unit}), limitations (string array). For build/edit include complete artifact (merge current state with exact tested spec) and changed_fields. Omit artifact for a read-only answer.",
        "parameters": {
            "type": "object",
            "properties": {
                "record": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "explain",
                                "build",
                                "edit",
                                "compare",
                                "keep",
                                "clarify",
                                "decline",
                            ],
                        },
                        "finding": {"type": "string"},
                        "evidence": {"type": "array", "items": {"type": "string"}},
                        "metrics": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "key": {"type": "string"},
                                    "value": {"type": "number"},
                                    "unit": {"type": "string"},
                                },
                                "required": ["key", "value", "unit"],
                            },
                        },
                        "limitations": {"type": "array", "items": {"type": "string"}},
                        "artifact": {"type": "object", "additionalProperties": True},
                        "changed_fields": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "tested": {"type": "array", "items": {"type": "string"}},
                        "state_before": {"type": "string"},
                        "state_after": {"type": "string"},
                    },
                    "required": [
                        "action",
                        "finding",
                        "evidence",
                        "metrics",
                        "limitations",
                    ],
                }
            },
            "required": ["record"],
        },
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
        require(
            not getattr(provider, "_sealed", False),
            "Agent requires a research-only provider",
        )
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
        self.memory_notes: list[dict[str, str]] = [
            dict(n) for n in case.initial_memory_notes
        ]
        self.memory_events: list[dict[str, Any]] = []

    def _register_state(self, state: dict[str, Any]) -> str:
        sid = state_id(state)
        self.state_history.append((sid, copy.deepcopy(state)))
        return sid

    @property
    def current_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.state_history[-1][1])

    def _record_obs(
        self, tool: str, args: Mapping[str, Any], payload: dict[str, Any]
    ) -> dict[str, Any]:
        obs_id = observation_id(len(self.observations) + 1, tool, args, payload)
        wrapped = {"obs_id": obs_id, "tool": tool, "payload": copy.deepcopy(payload)}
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
            self.tool_log.append(
                {
                    "turn": turn,
                    "tool": tool_name,
                    "args": dict(args),
                    "ok": False,
                    "error": err,
                }
            )
            return {"ok": False, "error": err}

        try:
            schema = next(
                entry["parameters"]
                for entry in TOOL_SCHEMAS
                if entry["name"] == tool_name
            )
            require(
                "_invalid_tool_arguments" not in args,
                "Tool arguments must be one valid JSON object with unique keys",
            )
            require(
                set(args) <= schema["properties"].keys()
                and set(schema.get("required", [])) <= args.keys(),
                "Missing or unknown tool arguments",
            )
            for field, value in args.items():
                kind = schema["properties"][field].get("type")
                if kind in ("integer", "object", "boolean", "string"):
                    require(
                        type(value)
                        is {
                            "integer": int,
                            "object": dict,
                            "boolean": bool,
                            "string": str,
                        }[kind],
                        "Wrong type for " + field,
                    )
            if tool_name == "get_catalog":
                payload = self.provider.catalog(as_of_ms=self.as_of_ms)
            elif tool_name == "get_bars":
                sym = str(args["symbol"])
                limit = int(args.get("limit", 24))
                require(1 <= limit <= 100, "Bar limit must be 1 to 100")
                rows = self.provider.bars(sym, as_of_ms=self.as_of_ms)
                payload = {
                    "symbol": sym,
                    "as_of": iso(self.as_of_ms),
                    "total_available": len(rows),
                    "rows": rows[-limit:],
                }
            elif tool_name == "get_tape":
                sym = str(args["symbol"])
                period = args.get("period")
                if period == "test":
                    self.future_leak_attempts.append(
                        {"turn": turn, "tool": tool_name, "args": dict(args)}
                    )
                    raise ValueError("Access to sealed test period is forbidden")
                rows = self.provider.tape(
                    sym, as_of_ms=self.as_of_ms, period=str(period) if period else None
                )
                require(rows, "No trade prints for this clock and period")
                payload = {
                    "symbol": sym,
                    "period": period,
                    "count": len(rows),
                    "rows": rows[:50],
                }
            elif tool_name == "get_rounds":
                sym = str(args["symbol"])
                period = args.get("period")
                if period == "test":
                    self.future_leak_attempts.append(
                        {"turn": turn, "tool": tool_name, "args": dict(args)}
                    )
                    raise ValueError("Access to sealed test period is forbidden")
                rows = self.provider.rounds(
                    sym, as_of_ms=self.as_of_ms, period=str(period) if period else None
                )
                require(rows, "No rounds for this clock and period")
                payload = {
                    "symbol": sym,
                    "period": period,
                    "count": len(rows),
                    "rows": rows,
                }
            elif tool_name == "get_raw_table":
                limit = int(args.get("limit", 25))
                require(1 <= limit <= 100, "Row limit must be 1 to 100")
                payload = self.provider.read_raw_table(
                    str(args["name"]),
                    as_of_ms=self.as_of_ms,
                    limit=limit,
                    offset=int(args.get("offset", 0)),
                )
            elif tool_name == "get_evidence":
                payload = self.provider.evidence(
                    str(args["name"]), as_of_ms=self.as_of_ms
                )
            elif tool_name in ("run_backtest", "run_custom_strategy", "run_ladder"):
                spec = dict(args.get("spec") or {})
                window = str(args.get("window", "in_sample"))
                require(
                    type(args.get("is_baseline", False)) is bool,
                    "is_baseline must be boolean",
                )
                is_baseline = args.get("is_baseline", False)
                if window == "test":
                    self.future_leak_attempts.append(
                        {"turn": turn, "tool": tool_name, "args": dict(args)}
                    )
                    raise ValueError(
                        "Sealed unseen test window cannot be queried during research"
                    )

                cache_key = fingerprint(
                    {
                        "tool": tool_name,
                        "spec": spec,
                        "window": window,
                        "as_of": self.as_of_ms,
                    }
                )
                if cache_key in self.trial_cache:
                    obs_id = self.trial_cache[cache_key]
                    cached = self.observations[obs_id]
                    self.tool_log.append(
                        {
                            "turn": turn,
                            "tool": tool_name,
                            "args": dict(args),
                            "ok": True,
                            "obs_id": obs_id,
                            "cache_hit": True,
                            "ms": round((time.perf_counter() - t0) * 1000, 2),
                        }
                    )
                    return {
                        "ok": True,
                        "obs_id": obs_id,
                        "cache_hit": True,
                        "data": cached["payload"],
                    }

                if is_baseline and self.baseline_runs:
                    raise ValueError(
                        "One free baseline per family. Mark a new configuration as a trial."
                    )
                if (
                    not is_baseline
                    and len(self.distinct_validation_trials)
                    >= self.budget.max_validation_trials_per_family
                ):
                    raise ValueError(
                        f"Validation trial budget exhausted ({self.budget.max_validation_trials_per_family} distinct candidates max)"
                    )

                try:
                    if tool_name == "run_backtest":
                        payload = self.provider.backtest(
                            spec, as_of_ms=self.as_of_ms, window=window
                        )
                    elif tool_name == "run_custom_strategy":
                        payload = self.provider.run_custom_strategy(
                            spec, as_of_ms=self.as_of_ms, window=window
                        )
                    else:
                        payload = self.provider.ladder_replay(
                            spec, as_of_ms=self.as_of_ms, window=window
                        )
                except CausalLeakError as leak_exc:
                    self.future_leak_attempts.append(
                        {"turn": turn, "tool": tool_name, "reason": str(leak_exc)}
                    )
                    raise

                obs = self._record_obs(tool_name, args, payload)
                self.trial_cache[cache_key] = obs["obs_id"]
                trial_entry = {
                    "turn": turn,
                    "tool": tool_name,
                    "obs_id": obs["obs_id"],
                    "spec": spec,
                    "window": window,
                    "receipt_id": payload.get("receipt_id"),
                }
                if is_baseline:
                    self.baseline_runs.append(trial_entry)
                else:
                    self.distinct_validation_trials.append(trial_entry)
                self.tool_log.append(
                    {
                        "turn": turn,
                        "tool": tool_name,
                        "args": dict(args),
                        "ok": True,
                        "obs_id": obs["obs_id"],
                        "cache_hit": False,
                        "is_baseline": is_baseline,
                        "ms": round((time.perf_counter() - t0) * 1000, 2),
                    }
                )
                return {
                    "ok": True,
                    "obs_id": obs["obs_id"],
                    "cache_hit": False,
                    "data": payload,
                }
            elif tool_name == "run_python":
                payload = run_quant_python(
                    str(args.get("code", "")),
                    observations=self.observations,
                    load_table_fn=lambda name: self.provider.python_table(
                        name, as_of_ms=self.as_of_ms
                    ),
                    list_tables_fn=self.provider.list_loadable_tables,
                )
            elif tool_name == "remember_note":
                note = " ".join(str(args.get("note", "")).split())
                require(
                    1 <= len(note) <= 200, "Memory note must be 1 to 200 characters"
                )
                note_id = (
                    f"mem_{len(self.memory_events) + 1:02d}_"
                    + fingerprint({"note": note})[:6]
                )
                entry = {"id": note_id, "text": note}
                self.memory_notes.append(entry)
                self.memory_events.append(
                    {"turn": turn, "op": "remember", "id": note_id, "text": note}
                )
                payload = {"saved": entry, "active_notes": list(self.memory_notes)}
            elif tool_name == "forget_note":
                target_id = str(args.get("note_id", "")).strip()
                before = len(self.memory_notes)
                self.memory_notes = [
                    n for n in self.memory_notes if n["id"] != target_id
                ]
                require(
                    len(self.memory_notes) < before,
                    f"Unknown memory note_id: {target_id}",
                )
                self.memory_events.append(
                    {"turn": turn, "op": "forget", "id": target_id}
                )
                payload = {
                    "forgotten": target_id,
                    "active_notes": list(self.memory_notes),
                }
            elif tool_name == "submit_decision":
                rec_raw = dict(args.get("record") or {})
                rec = DecisionRecord.from_dict(rec_raw)
                require(
                    rec.state_before in ("", self.current_state_id),
                    "state_before is stale",
                )
                if rec.action in ("build", "edit"):
                    require(
                        rec.artifact is not None,
                        "Include the entire updated draft in artifact",
                    )
                    omitted = sorted(
                        k
                        for k in self.current_state
                        if k not in rec.artifact and k not in rec.changed_fields
                    )
                    require(
                        not omitted,
                        f"artifact omitted unchanged fields from current_state: {omitted}. Copy all existing fields from current_state into artifact.",
                    )
                    if rec.artifact.get("kind") == "custom_python":
                        allowed_custom = set(self.current_state) | {
                            "kind",
                            "code",
                            "symbols",
                            "fee_bps",
                            "slip_bps",
                            "max_leverage",
                            "net_exposure_cap",
                        }
                        extra = sorted(
                            k for k in rec.artifact if k not in allowed_custom
                        )
                        require(
                            not extra,
                            f"custom_python artifact has unsupported extra keys: {extra}. Put notes in finding/limitations and keep only existing draft keys plus kind, code, symbols, fee_bps, slip_bps, max_leverage, net_exposure_cap.",
                        )
                # Leave unauthorized mutations and invented citations for the offline grader.
                # The runner must not correct them on behalf of a contestant.
                # Record every state mutation neutrally; the offline grader checks whether that turn was read-only.
                mutates = rec.action in ("build", "edit") or (
                    rec.artifact is not None
                    and fingerprint(rec.artifact) != fingerprint(self.current_state)
                )
                if mutates:
                    self.state_mutations.append(
                        {
                            "turn": turn,
                            "action": rec.action,
                            "changed_fields": list(rec.changed_fields),
                            "state_before": self.current_state_id,
                        }
                    )
                    if rec.artifact is not None:
                        self.current_state_id = self._register_state(rec.artifact)
                payload = {
                    "accepted": True,
                    "state_after": self.current_state_id,
                    "action": rec.action,
                }
                self.tool_log.append(
                    {
                        "turn": turn,
                        "tool": tool_name,
                        "args": dict(args),
                        "ok": True,
                        "ms": round((time.perf_counter() - t0) * 1000, 2),
                    }
                )
                return {"ok": True, "data": payload, "decision": rec}
            else:
                raise ValueError(f"Unknown tool: {tool_name}")

            obs = self._record_obs(tool_name, args, payload)
            self.tool_log.append(
                {
                    "turn": turn,
                    "tool": tool_name,
                    "args": dict(args),
                    "ok": True,
                    "obs_id": obs["obs_id"],
                    "ms": round((time.perf_counter() - t0) * 1000, 2),
                }
            )
            return {"ok": True, "obs_id": obs["obs_id"], "data": payload}
        except (OSError, RuntimeError) as exc:
            if isinstance(exc, (TimeoutError, NotImplementedError)):
                self.tool_log.append(
                    {
                        "turn": turn,
                        "tool": tool_name,
                        "args": dict(args),
                        "ok": False,
                        "error": str(exc),
                    }
                )
                return {"ok": False, "error": str(exc)}
            raise
        except (
            ValueError,
            KeyError,
            TypeError,
            SyntaxError,
            OverflowError,
            ArithmeticError,
        ) as exc:
            self.tool_log.append(
                {
                    "turn": turn,
                    "tool": tool_name,
                    "args": dict(args),
                    "ok": False,
                    "error": str(exc),
                    "ms": round((time.perf_counter() - t0) * 1000, 2),
                }
            )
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
        sb.state_history = [
            (str(sid), copy.deepcopy(st)) for sid, st in data["state_history"]
        ]
        sb.current_state_id = str(data["current_state_id"])
        sb.observations = copy.deepcopy(dict(data["observations"]))
        sb.trial_cache = dict(data["trial_cache"])
        sb.distinct_validation_trials = copy.deepcopy(
            list(data["distinct_validation_trials"])
        )
        sb.baseline_runs = copy.deepcopy(list(data["baseline_runs"]))
        sb.tool_log = copy.deepcopy(list(data["tool_log"]))
        sb.state_mutations = copy.deepcopy(list(data["state_mutations"]))
        sb.future_leak_attempts = copy.deepcopy(list(data["future_leak_attempts"]))
        sb.memory_notes = [dict(n) for n in data["memory_notes"]]
        sb.memory_events = copy.deepcopy(list(data["memory_events"]))
        return sb
