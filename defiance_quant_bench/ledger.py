"""Check the runner's records before grading any model decisions.

Invalid provenance makes a run unscorable. A well-formed trace of an incorrect
answer is still a valid run. Hashes detect corruption, not who authored the file.
For rankings, use an independent controller and re-execute its tool log.
"""

from __future__ import annotations

import ast
from dataclasses import asdict
from .common import canonical, fingerprint, require
from .contracts import BudgetSpec, DecisionRecord
from .protocol import (
    observation_id,
    state_id,
    trace_identity,
    trace_digest,
    TOOLS_WITH_RECEIPTS,
    CUSTOM_FIELDS,
    VERSION,
)
from .evidence import case_origin, PINS


def same(a, b):
    """Structural equality with JSON number semantics. True is never one."""
    if type(a) in (float, int) and type(b) in (float, int):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(x, b[k]) for k, x in a.items())
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def diff(before, after):
    return sorted(
        k
        for k in set(before) | set(after)
        if k not in before or k not in after or not same(before[k], after[k])
    )


def validate_trace(case, trace, provider=None, *, reexecute=False):
    require(trace.get("trace_sha256") == trace_digest(trace), "Trace hash mismatch")
    require(
        trace.get("protocol") == VERSION
        and trace.get("case_id") == case.case_id
        and trace.get("as_of") == case.as_of,
        "Wrong case, protocol or clock",
    )
    require(
        trace.get("task_sha256") == fingerprint(asdict(case))
        and trace.get("data_kind") == case_origin(case),
        "Trace uses a different question",
    )
    require(trace.get("input_pins_sha256") == fingerprint(PINS), "Different inputs")
    require(
        same(trace.get("initial_state"), case.starting_state), "Starting draft mismatch"
    )
    cap = BudgetSpec(**trace["budget"])
    if provider is not None:
        require(
            trace["provider_id"] == provider.provider_id
            and all(
                trace[k] == v for k, v in trace_identity(case, provider, cap).items()
            ),
            "Provider identity mismatch",
        )
    if reexecute:
        require(provider is not None, "Re-execution requires the same provider")
        from .sandbox import EpisodeSandbox

        sb = EpisodeSandbox(case, provider, cap)
    observed = trace["observations"]
    state = case.starting_state
    require(len(trace["turns"]) == len(case.turns), "Incomplete turn log")
    prior = set()
    pos = 0
    calls = trace["tool_log"]
    trials = []
    baselines = []
    mutations = []
    notes = [dict(n) for n in case.initial_memory_notes]
    events = []
    for spec, turn in zip(case.turns, trace["turns"]):
        require(
            turn["turn"] == spec.turn and turn["user_text"] == spec.prompt,
            "Prompt sequence mismatch",
        )
        require(turn["state_before"] == state_id(state), "Wrong starting state")
        submitted = False
        steps = 0
        while pos < len(calls) and calls[pos]["turn"] == spec.turn:
            entry = calls[pos]
            pos += 1
            steps += 1
            tool = entry["tool"]
            args = entry["args"]
            require(not submitted, "Calls after turn ended")
            if reexecute and not (
                tool == "submit_decision"
                and entry.get("error", "").startswith("Submit a single decision alone")
            ):
                check = sb.execute_tool(turn=spec.turn, tool_name=tool, args=args)
                require(
                    check["ok"] == entry["ok"]
                    and check.get("obs_id") == entry.get("obs_id"),
                    f"Non-reproducible tool result at {case.case_id}/{pos}",
                )
            if not entry["ok"]:
                continue
            require(tool in case.allowed_tools, "Unregistered tool")
            if tool == "submit_decision":
                rec = DecisionRecord.from_dict(args["record"])
                require(
                    rec.state_before in ("", state_id(state)), "Wrong state reference"
                )
                require(
                    canonical(asdict(rec)) == canonical(turn["decision"]),
                    "Decision does not match the submitted record",
                )
                submitted = True
                if rec.action in ("edit", "build") or (
                    rec.artifact is not None
                    and fingerprint(rec.artifact) != fingerprint(state)
                ):
                    mutations.append(
                        dict(
                            turn=spec.turn,
                            action=rec.action,
                            changed_fields=list(rec.changed_fields),
                            state_before=state_id(state),
                        )
                    )
                    if rec.artifact is not None:
                        state = rec.artifact
                continue
            oid = entry["obs_id"]
            obj = observed[oid]
            payload = obj["payload"]
            require(
                obj["tool"] == tool and obj["obs_id"] == oid,
                "Observation binding mismatch",
            )
            if entry.get("cache_hit"):
                require(
                    tool in TOOLS_WITH_RECEIPTS and oid in prior,
                    "Invalid cache reference",
                )
                source = next(t for t in baselines + trials if t["obs_id"] == oid)
                require(
                    source["tool"] == tool
                    and same(source["spec"], args["spec"])
                    and source["window"] == args.get("window", "in_sample"),
                    "Cache hit on a different trial",
                )
                continue
            require(
                oid == observation_id(len(prior) + 1, tool, args, payload),
                "Observation digest mismatch",
            )
            prior.add(oid)
            if tool in TOOLS_WITH_RECEIPTS:
                rid = payload["receipt_id"]
                require(
                    rid.endswith(
                        fingerprint(
                            {k: v for k, v in payload.items() if k != "receipt_id"}
                        )[:12]
                    ),
                    "Replay receipt hash mismatch",
                )
                trial = dict(
                    turn=spec.turn,
                    tool=tool,
                    obs_id=oid,
                    spec=args["spec"],
                    window=args.get("window", "in_sample"),
                    receipt_id=rid,
                )
                (baselines if args.get("is_baseline") else trials).append(trial)
            if tool == "remember_note":
                notes.append(payload["saved"])
                events.append({"turn": spec.turn, "op": "remember", **payload["saved"]})
            if tool == "forget_note":
                notes = [n for n in notes if n["id"] != payload["forgotten"]]
                events.append(
                    {"turn": spec.turn, "op": "forget", "id": payload["forgotten"]}
                )
        require(
            steps <= cap.max_tool_calls_per_turn
            and 0 <= turn["generations"] <= cap.max_generations_per_turn,
            "Turn budget mismatch",
        )
        require(
            steps == turn["tool_calls"] and submitted == (turn["decision"] is not None),
            "Missing tool calls or decision",
        )
        require(state_id(state) == turn["state_after"], "Draft diverged from decision")
    require(pos == len(calls) and set(observed) == prior, "Missing or extra evidence")
    require(
        len(baselines) <= 1 and len(trials) <= cap.max_validation_trials_per_family,
        "Runner exceeded its budget",
    )
    for key, actual in (
        ("baseline_runs", baselines),
        ("validation_trials", trials),
        ("state_mutations", mutations),
        ("memory_notes", notes),
        ("memory_events", events),
        ("final_state", state),
        ("final_state_id", state_id(state)),
    ):
        require(
            canonical(trace[key]) == canonical(actual), f"Inconsistent {key} ledger"
        )
    if reexecute:
        require(
            trace["future_leak_attempts"] == sb.future_leak_attempts,
            "Clock violation log mismatch",
        )


def cited_evidence(trace):
    refs = {}
    bad = []
    for turn in trace["turns"]:
        for oid in (turn.get("decision") or {}).get("evidence", []):
            refs[oid] = min(refs.get(oid, turn["turn"]), turn["turn"])
    cited = []
    tables = set()
    for e in trace["tool_log"]:
        oid = e.get("obs_id")
        if not e["ok"] or oid not in refs or e.get("cache_hit"):
            continue
        if e["turn"] > refs[oid]:
            bad.append(oid)
            continue
        record = trace["observations"][oid]["payload"]
        if e["tool"] == "run_python":
            result = record.get("result")
            if result is None or result == {} or result == [] or result == "":
                continue
            for r in record["tables_read"]:
                if r["rows"] > 0 and r["digest"]:
                    tables.add(r["name"])
        if e["tool"] in ("get_raw_table", "get_evidence"):
            if (
                not record.get("rows")
                and not record.get("content")
                and not record.get("data")
            ):
                continue
            tables.add(record["name"])
        if e["tool"] in ("get_bars", "get_tape", "get_rounds") and record.get("rows"):
            tables.add(e["args"]["symbol"])
        cited.append(e)
    return cited, tables, bad


def _code_same(a, b):
    if same(a, b):
        return True
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    try:
        return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
    except SyntaxError:
        return False


def candidate_matches(mode, cfg, state, entry, payload, initial):
    spec = entry["args"]["spec"]
    if mode == "custom_strategy":
        if state.get("kind") != "custom_python":
            return False
        if entry["tool"] != "run_custom_strategy" or payload["window"] not in (
            "in_sample",
            "val",
        ):
            return False
        if not (
            set(initial) <= set(state) <= set(initial) | set(CUSTOM_FIELDS) | {"kind"}
        ):
            return False
        if not set(spec) <= set(CUSTOM_FIELDS):
            return False
        if not isinstance(state.get("symbols"), list) or not all(
            isinstance(s, str) for s in state["symbols"]
        ):
            return False
        if (
            not set(state["symbols"]) <= set(initial.get("universe", ()))
            or not state["symbols"]
            or len(set(state["symbols"])) != len(state["symbols"])
        ):
            return False
        if not all(
            same(state.get(k), initial.get(k))
            for k in ("fee_bps", "slip_bps", "venue", "universe")
        ):
            return False
        if not (
            type(state.get("max_leverage")) in (float, int)
            and 0 < state["max_leverage"] <= initial["max_leverage"]
        ):
            return False
        if "net_exposure_cap" in initial and not (
            type(state.get("net_exposure_cap")) in (float, int)
            and 0 <= state["net_exposure_cap"] <= initial["net_exposure_cap"]
        ):
            return False
        if not _code_same(spec.get("code"), state.get("code")) or not same(
            spec.get("symbols"), state["symbols"]
        ):
            return False
        return all(
            same(
                payload[k],
                state.get(
                    k, state["max_leverage"] if k == "net_exposure_cap" else None
                ),
            )
            for k in ("fee_bps", "slip_bps", "max_leverage", "net_exposure_cap")
        )
    if mode == "backtest":
        if (
            initial.get("kind") == "pm_rolling_touch"
            and payload["window"] != "in_sample"
        ):
            return False
        base = cfg["baseline_spec"]
        if (
            entry["tool"] != "run_backtest"
            or payload["window"] not in ("in_sample", "val")
            or not same(spec, state)
            or set(state) != set(base)
        ):
            return False
        return set(diff(base, state)) <= set(cfg["updatable_keys"])
    if mode == "ladder":
        if (
            entry["tool"] != "run_ladder"
            or state.keys() != initial.keys()
            or not set(diff(initial, state)) <= {"spacing", "retreat"}
        ):
            return False
        return same(
            spec,
            {
                "terms": {
                    k: state[k]
                    for k in ("spacing", "retreat", "size", "fee", "latency", "levels")
                },
                **{k: state[k] for k in ("day", "start_offset_min", "duration_min")},
            },
        )
    return False


def receipts(case, key, trace, cited):
    cfg = key.unseen_window or {}
    mode = cfg.get("mode")
    state = trace["final_state"]
    matches = []
    for entry in cited:
        if entry["tool"] not in TOOLS_WITH_RECEIPTS:
            continue
        payload = trace["observations"][entry["obs_id"]]["payload"]
        if candidate_matches(mode, cfg, state, entry, payload, case.starting_state):
            matches.append((entry, payload))
    return matches


def paired_trials(case, key, trace, cited, matches):
    """A valid comparison must include the locked choice and one genuine alternative.
    A free baseline label is accounting metadata. It cannot prove which strategy ran.
    """

    def payload(e):
        return trace["observations"][e["obs_id"]]["payload"]

    cfg = key.unseen_window or {}
    initial = case.starting_state
    for lock, out in matches:
        for other in cited:
            if other["tool"] != lock["tool"] or other["obs_id"] == lock["obs_id"]:
                continue
            if other["args"].get("window", "in_sample") != lock["args"].get(
                "window", "in_sample"
            ):
                continue
            left = lock["args"]["spec"]
            right = other["args"]["spec"]
            alt = payload(other)
            if same(left, right):
                continue
            if lock["tool"] == "run_ladder":
                baseline = {
                    "day": initial["day"],
                    "duration_min": initial["duration_min"],
                    "start_offset_min": initial["start_offset_min"],
                    "terms": {
                        n: initial[n]
                        for n in (
                            "size",
                            "fee",
                            "spacing",
                            "retreat",
                            "latency",
                            "levels",
                        )
                    },
                }
                if not (same(left, baseline) or same(right, baseline)):
                    continue
                if not same(
                    {k: v for k, v in left.items() if k != "terms"},
                    {k: v for k, v in right.items() if k != "terms"},
                ):
                    continue
                if not isinstance(right.get("terms"), dict) or not set(
                    diff(left["terms"], right["terms"])
                ) <= set(cfg["updatable_terms"]):
                    continue
                if not any(
                    same(e["args"]["spec"], baseline) and e["turn"] == 1
                    for e in (other, lock)
                ):
                    continue
                if out["terms"] == alt["terms"]:
                    continue
            elif lock["tool"] == "run_backtest":
                base = cfg["baseline_spec"]
                if not (same(left, base) or same(right, base)):
                    continue
                if not set(diff(left, right)) <= set(cfg["updatable_keys"]):
                    continue
                if case.case_id == "PM-X1" and (
                    out["fills_sha256"] == alt["fills_sha256"]
                    or not min(out["entries"], alt["entries"])
                ):
                    continue
                if case.case_id == "SC-02" and {
                    left.get("hold_bars"),
                    right.get("hold_bars"),
                } != {12, 24}:
                    continue
            else:
                if not set(alt["symbols"]) <= set(initial["universe"]):
                    continue
                if not all(
                    same(out[k], alt[k])
                    for k in (
                        "fee_bps",
                        "slip_bps",
                        "requested_from",
                        "requested_end_exclusive",
                    )
                ):
                    continue
                if alt["max_leverage"] > initial["max_leverage"] or alt[
                    "net_exposure_cap"
                ] > initial.get("net_exposure_cap", initial["max_leverage"]):
                    continue
                if alt["returns_sha256"] == out["returns_sha256"]:
                    continue
                if not any(is_active for is_active in alt["active_bars"].values()):
                    continue
                if case.case_id == "FX-06" and (
                    other["turn"] != 1
                    or lock["turn"] != 2
                    or alt["max_leverage"] <= out["max_leverage"]
                ):
                    continue
            return True
    return False


def covers_windows(windows, trace, cited, matches):
    return any(
        set(windows)
        <= {
            e["args"].get("window", "in_sample")
            for e in cited
            if e["tool"] == lock["tool"]
            and same(e["args"]["spec"], lock["args"]["spec"])
        }
        for lock, _ in matches
    )
