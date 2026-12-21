"""Blind stateful CLI session bridge for Codex, Antigravity, and external agent runners.

Runtime-safe: NEVER imports `private_grader`. Executes every tool call through the exact
same `EpisodeSandbox` used by the API runner and saves canonical traces directly into
`runs/<run_id>/traces/<case_id>.json` and `runs/<run_id>/parsing/<case_id>.json`.
"""

from __future__ import annotations

from .protocol import VERSION
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from cases.blind.extensions import EXTENSIONS
from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES
from .common import fingerprint, require, read
from .provenance import atomic, exclusive
from .contracts import BudgetSpec
from .protocol import context, trace_identity
from .runner import COMMON_PARSING_BATCH_SYSTEM_PROMPT, COMMON_RESEARCH_SYSTEM_PROMPT
from .runs import RunStore, make_provider_for_case, select_cases
from .sandbox import EpisodeSandbox, TOOL_SCHEMAS

RESEARCH_BY_ID = {c.case_id: c for c in (*BLIND_CASES, *EXTENSIONS)}
PARSING_BATCH_BY_ID = {b.batch_id: b for b in BLIND_PARSING_BATCHES}


def _session_state_init(case_id: str, sb: EpisodeSandbox) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "turn_idx": 0,
        "turn_state_before": sb.current_state_id,
        "turn_tool_calls": 0,
        "turn_records": [],
        "sandbox": sb.to_checkpoint(),
    }


def session_init(
    *,
    run_dir: str | Path,
    run_id: str,
    backend: str,
    model: str,
    effort: str = "default",
    preset: str = "pilot20",
    case_ids: Sequence[str] | None = None,
    snapshot_dir: str = "snapshots/ed1_verified",
) -> dict[str, Any]:
    """Initialize a blind session run folder for Codex, Antigravity, or another agent."""
    research_cases, parsing_batches = select_cases(preset=preset, case_ids=case_ids)
    from .runs import preflight

    preflight(Path(snapshot_dir), research_cases, parsing_batches)
    store = RunStore(run_dir)
    manifest = store.init_run(
        run_id=run_id,
        backend=backend,
        model=model,
        effort=effort,
        preset="custom" if case_ids else preset,
        snapshot_dir=snapshot_dir,
        research_ids=[c.case_id for c in research_cases],
        parsing_batch_ids=[b.batch_id for b in parsing_batches],
        provider_name=backend,
    )
    return {
        "run_dir": str(store.root),
        "run_id": manifest["run_id"],
        "backend": manifest["backend"],
        "model": manifest["model"],
        "effort": manifest["effort"],
        "research_total": len(manifest["research_case_ids"]),
        "parsing_batches_total": len(manifest["parsing_batch_ids"]),
        "parsing_questions_total": sum(len(b.items) for b in parsing_batches),
        "next_command": f"python3 -B -m defiance_quant_bench.cli session next --run-dir {store.root}",
    }


def session_status(run_dir: str | Path) -> dict[str, Any]:
    """Return blind completion status without revealing any grader data."""
    store = RunStore(run_dir)
    m = store.load_manifest()
    done_r = set(m.get("completed_research") or ())
    done_p = set(m.get("completed_parsing") or ())
    p_list = m.get("parsing_batch_ids") or m.get("parsing_case_ids") or []
    pending_r = [cid for cid in m["research_case_ids"] if cid not in done_r]
    pending_p = [pid for pid in p_list if pid not in done_p]
    return {
        "run_dir": str(store.root),
        "run_id": m["run_id"],
        "backend": m["backend"],
        "model": m["model"],
        "effort": m["effort"],
        "research_done": len(done_r),
        "research_total": len(m["research_case_ids"]),
        "parsing_batches_done": len(done_p),
        "parsing_batches_total": len(p_list),
        "pending_research": pending_r,
        "pending_parsing_batches": pending_p,
        "complete": (not pending_r) and (not pending_p),
    }


def session_next(run_dir, *, case_id=None):
    with exclusive(Path(run_dir), "next"):
        return _session_next(run_dir, case_id=case_id)


def _session_next(run_dir: str | Path, *, case_id: str | None = None) -> dict[str, Any]:
    """Return the next blind pending turn (research or 10-question parsing batch) with zero grader metadata."""
    store = RunStore(run_dir)
    m = store.load_manifest()
    done_r = set(m.get("completed_research") or ())
    done_p = set(m.get("completed_parsing") or ())
    p_list = m.get("parsing_batch_ids") or m.get("parsing_case_ids") or []

    target_r: str | None = None
    target_b: str | None = None
    if case_id:
        require(
            case_id in set(m["research_case_ids"]) | set(p_list)
            and case_id not in done_r | done_p,
            "Not a pending case in this run",
        )
        if case_id in RESEARCH_BY_ID:
            target_r = case_id
        elif case_id in PARSING_BATCH_BY_ID:
            target_b = case_id
        else:
            raise KeyError(f"Unknown case_id or batch_id: {case_id}")
    else:
        for cid in m["research_case_ids"]:
            if cid not in done_r:
                target_r = cid
                break
        if target_r is None:
            for bid in p_list:
                if bid not in done_p:
                    target_b = bid
                    break

    if target_r is not None:
        case = RESEARCH_BY_ID[target_r]
        sess_path = store.session_path(target_r)
        cap = BudgetSpec()
        if sess_path.is_file():
            sess = read(sess_path)
            turn_idx = int(sess["turn_idx"])
            sb_data = sess["sandbox"]
            state_id = sb_data["current_state_id"]
            cur_state = sb_data["state_history"][-1][1]
            mem_notes = sb_data["memory_notes"]
            trials_used = len(sb_data["distinct_validation_trials"])
        else:
            provider = make_provider_for_case(
                Path(m["snapshot_dir"]), case, allow_local_prod=True
            )
            sb = EpisodeSandbox(case, provider, cap)
            sess = _session_state_init(target_r, sb)
            sess_path.parent.mkdir(parents=True, exist_ok=True)
            atomic(sess_path, sess)
            turn_idx = 0
            state_id = sb.current_state_id
            cur_state = sb.current_state
            mem_notes = sb.memory_notes
            trials_used = 0

        require(
            turn_idx < len(case.turns), f"Case {target_r} already completed all turns"
        )
        t_spec = case.turns[turn_idx]
        tools = [t for t in TOOL_SCHEMAS if t["name"] in case.allowed_tools]
        return {
            "kind": "research",
            "run_dir": str(store.root),
            "case_id": case.case_id,
            "turn": t_spec.turn,
            "total_turns": len(case.turns),
            "as_of": case.as_of,
            "state_id": state_id,
            "current_state": cur_state,
            "memory_notes": mem_notes,
            "validation_trials_used": trials_used,
            "validation_trial_cap": cap.max_validation_trials_per_family,
            "system_prompt": COMMON_RESEARCH_SYSTEM_PROMPT,
            "user_message": t_spec.prompt,
            "allowed_tools": [t["name"] for t in tools],
            "tool_schemas": tools,
            "research_context": context(case, t_spec.turn),
            "tool_command_template": (
                f"python3 -B -m defiance_quant_bench.cli session tool "
                f"--run-dir {store.root} --case {case.case_id} --name <TOOL> --args '<JSON>'"
            ),
        }

    if target_b is not None:
        batch = PARSING_BATCH_BY_ID[target_b]
        return {
            "kind": "parsing_batch",
            "run_dir": str(store.root),
            "batch_id": batch.batch_id,
            "title": batch.title,
            "system_prompt": COMMON_PARSING_BATCH_SYSTEM_PROMPT,
            "items": [
                {
                    "case_id": it.case_id,
                    "visible_draft": it.initial_state,
                    "request": it.prompt,
                }
                for it in batch.items
            ],
            "submit_command_template": (
                f"python3 -B -m defiance_quant_bench.cli session submit-parse "
                f"--run-dir {store.root} --case {batch.batch_id} --output '<JSON>'"
            ),
        }

    return {
        "kind": "done",
        "run_dir": str(store.root),
        "message": "All cases in this run are complete. Run offline grading outside the blind session.",
        "grade_command": f"python3 -B -m defiance_quant_bench.cli grade {store.root}",
    }


def session_tool(*, run_dir, case_id, tool_name, args, reply_text=""):
    require(case_id in RESEARCH_BY_ID, "Unknown case")
    with exclusive(Path(run_dir), "turn-" + case_id):
        return _session_tool(
            run_dir=run_dir,
            case_id=case_id,
            tool_name=tool_name,
            args=args,
            reply_text=reply_text,
        )


def _session_tool(
    *,
    run_dir: str | Path,
    case_id: str,
    tool_name: str,
    args: Mapping[str, Any],
    reply_text: str = "",
) -> dict[str, Any]:
    """Execute one sandbox tool call for an active blind session and persist state."""
    store = RunStore(run_dir)
    m = store.load_manifest()
    require(
        case_id in m["research_case_ids"] and case_id not in m["completed_research"],
        "Not a pending case in this run",
    )
    require(case_id in RESEARCH_BY_ID, f"Unknown research case_id: {case_id}")
    case = RESEARCH_BY_ID[case_id]
    cap = BudgetSpec()
    provider = make_provider_for_case(
        Path(m["snapshot_dir"]), case, allow_local_prod=True
    )

    sess_path = store.session_path(case_id)
    if sess_path.is_file():
        sess = read(sess_path)
        sb = EpisodeSandbox.from_checkpoint(case, provider, cap, sess["sandbox"])
    else:
        sb = EpisodeSandbox(case, provider, cap)
        sess = _session_state_init(case_id, sb)

    turn_idx = int(sess["turn_idx"])
    require(
        turn_idx < len(case.turns), f"Case {case_id} has already finished all turns"
    )
    t_spec = case.turns[turn_idx]

    require(
        int(sess["turn_tool_calls"]) < cap.max_tool_calls_per_turn,
        "Invalid turn budget checkpoint",
    )

    res = sb.execute_tool(turn=t_spec.turn, tool_name=tool_name, args=dict(args))
    sess["turn_tool_calls"] = int(sess["turn_tool_calls"]) + 1
    sess["sandbox"] = sb.to_checkpoint()

    if "decision" not in res and sess["turn_tool_calls"] < cap.max_tool_calls_per_turn:
        sess_path.parent.mkdir(parents=True, exist_ok=True)
        atomic(sess_path, sess, replace=True)
        return {
            **res,
            "case_id": case_id,
            "turn": t_spec.turn,
            "state_id": sb.current_state_id,
            "memory_notes": sb.memory_notes,
        }

    decision = res.get("decision")
    failure = None if decision else "Turn budget exhausted without a decision"
    final_reply = reply_text.strip() or (decision.finding if decision else "")
    sess["turn_records"].append(
        {
            "turn": t_spec.turn,
            "user_text": t_spec.prompt,
            "state_before": sess["turn_state_before"],
            "state_after": sb.current_state_id,
            "reply": final_reply,
            "decision": asdict(decision) if decision else None,
            "generations": 1,
            "tool_calls": sess["turn_tool_calls"],
            "error": failure,
        }
    )

    sess["turn_idx"] = turn_idx + 1
    sess["turn_state_before"] = sb.current_state_id
    sess["turn_tool_calls"] = 0

    if sess["turn_idx"] < len(case.turns):
        atomic(sess_path, sess, replace=True)
        next_t = case.turns[sess["turn_idx"]]
        return {
            "ok": failure is None,
            "error": failure,
            "case_id": case_id,
            "turn_completed": t_spec.turn,
            "episode_completed": False,
            "next_turn": next_t.turn,
            "total_turns": len(case.turns),
            "state_id": sb.current_state_id,
            "current_state": sb.current_state,
            "memory_notes": sb.memory_notes,
            "user_message": next_t.prompt,
            "research_context": context(case, next_t.turn),
        }

    # Final turn finished: write canonical trace and clean temporary checkpoint.
    trace: dict[str, Any] = {
        "case_id": case.case_id,
        "model": m["model"],
        "effort": m["effort"],
        "served_models": [f"{m['backend']}:{m['model']}"],
        "provider_id": provider.provider_id,
        "as_of": case.as_of,
        "initial_state": case.starting_state,
        "final_state_id": sb.current_state_id,
        "final_state": sb.current_state,
        "turns": sess["turn_records"],
        "tool_log": sb.tool_log,
        "observations": sb.observations,
        **trace_identity(case, provider, cap),
        "baseline_runs": sb.baseline_runs,
        "validation_trials": sb.distinct_validation_trials,
        "state_mutations": sb.state_mutations,
        "future_leak_attempts": sb.future_leak_attempts,
        "memory_notes": sb.memory_notes,
        "memory_events": sb.memory_events,
        "history_window_messages": case.history_window_messages,
        "usage": {
            "generations": sum(
                int(t.get("generations", 1)) for t in sess["turn_records"]
            ),
            "tool_calls": len(sb.tool_log),
            "input_tokens": 0,
            "cached_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 0,
        },
    }
    trace["trace_sha256"] = fingerprint(trace)
    trace_path = store.save_trace(trace)
    if sess_path.is_file():
        sess_path.unlink()
    return {
        "ok": failure is None,
        "error": failure,
        "case_id": case_id,
        "turn_completed": t_spec.turn,
        "episode_completed": True,
        "trace_path": str(trace_path),
        "next_command": f"python3 -B -m defiance_quant_bench.cli session next --run-dir {store.root}",
    }


def session_submit_parse(
    *,
    run_dir: str | Path,
    case_id: str,
    raw_output: str,
) -> dict[str, Any]:
    """Record one blind 10-question isolated parsing batch output for Codex or Antigravity."""
    store = RunStore(run_dir)
    m = store.load_manifest()
    require(
        case_id in m["parsing_batch_ids"] and case_id not in m["completed_parsing"],
        "Not a pending batch in this run",
    )
    require(case_id in PARSING_BATCH_BY_ID, f"Unknown parsing batch_id: {case_id}")
    batch = PARSING_BATCH_BY_ID[case_id]
    payload = {
        "batch_id": batch.batch_id,
        "batch_sha256": fingerprint(asdict(batch)),
        "protocol": VERSION,
        "case_ids": [it.case_id for it in batch.items],
        "model": m["model"],
        "effort": m["effort"],
        "served_model": f"{m['backend']}:{m['model']}",
        "raw_output": raw_output,
        "usage": {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 0,
        },
    }
    out_path = store.save_parsing(payload)
    return {
        "ok": True,
        "batch_id": batch.batch_id,
        "n_items": len(batch.items),
        "parsing_path": str(out_path),
        "next_command": f"python3 -B -m defiance_quant_bench.cli session next --run-dir {store.root}",
    }
