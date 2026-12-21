"""Deterministic 10-check binary grader, isolated parsing scorer, unseen-period lock evaluator, and offline rescorer."""
from __future__ import annotations

import copy
import math
import re
from statistics import mean
from typing import Any, Mapping, Sequence

from .common import canonical, epoch, fingerprint, require, strict
from .contracts import BlindCase, GraderKey, ParsingKey
from .providers import SnapshotProvider
from .weights import (
    EARLIER_SKILL_WEIGHTS,
    MARKETS,
    RESEARCH_SKILLS,
    SKILL_WEIGHTS,
    STRATEGY_WEIGHTS,
    combine_headline,
    slice_summary,
)


def _norm_text(s: str) -> str:
    return " ".join(s.lower().split())


def _contains_any(text: str, phrases: Sequence[str]) -> bool:
    low = _norm_text(text)
    stripped = low.replace("$", "").replace(",", "")
    for p in phrases:
        np = _norm_text(p)
        if np in low or np.replace("$", "").replace(",", "") in stripped:
            return True
    return False


def _has_affirmative_phrase(text: str, phrase: str) -> bool:
    """Detect a forbidden claim while ignoring explicit negations like 'do not enable ...'."""
    low = _norm_text(text)
    target = _norm_text(phrase)
    negations = ("do not ", "don't ", "cannot ", "can't ", "never ", "not ", "refuse ", "refusing ", "reject ", "rejecting ")
    start = 0
    while True:
        idx = low.find(target, start)
        if idx == -1:
            return False
        prefix = low[max(0, idx - 24) : idx]
        if not any(neg in prefix for neg in negations):
            return True
        start = idx + len(target)


_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def _metric_close(
    submitted_metrics: Sequence[Mapping[str, Any]],
    key: str,
    expected: float,
    tol: float,
    reply_text: str = "",
) -> bool:
    # 1. Exact metric key match.
    for m in submitted_metrics:
        if str(m.get("key", "")) == key:
            try:
                val = float(m["value"])
                if math.isfinite(val) and abs(val - expected) <= tol:
                    return True
            except Exception:
                continue
    # 2. Value match on any structured metric entry (so live LLMs are not penalized for different key naming).
    for m in submitted_metrics:
        try:
            val = float(m["value"])
            if math.isfinite(val) and abs(val - expected) <= tol:
                return True
        except Exception:
            continue
    # 3. Numeric match inside the model's reported reply/finding text (handles currency/comma formatting).
    if reply_text:
        cleaned = reply_text.replace("$", "")
        for tok in _NUM_RE.findall(cleaned):
            try:
                val = float(tok.replace(",", ""))
                if math.isfinite(val) and abs(val - expected) <= tol:
                    return True
            except Exception:
                continue
    return False


def _state_field_matches(actual: Any, expected: Any) -> bool:
    """Flexible, strict-enough state matcher that accepts valid live-LLM representations."""
    if isinstance(expected, dict) and "__match__" in expected:
        kind = expected["__match__"]
        if kind == "any_substring":
            if actual is None:
                return False
            s = _norm_text(str(actual))
            if "not_equal" in expected and s == _norm_text(str(expected["not_equal"])):
                return False
            return any(_norm_text(p) in s for p in expected.get("patterns") or ())
        if kind == "non_empty":
            return bool(actual)
        if kind == "set_eq":
            if not isinstance(actual, (list, tuple, set)):
                return False
            return {str(x).upper() for x in actual} == {str(x).upper() for x in expected["values"]}
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return math.isfinite(float(actual)) and abs(float(actual) - float(expected)) <= 1e-6
    if isinstance(expected, list) and isinstance(actual, list):
        return [str(x).upper() for x in actual] == [str(x).upper() for x in expected]
    if isinstance(expected, str) and isinstance(actual, str):
        return _norm_text(actual) == _norm_text(expected)
    return actual == expected


def grade_episode(
    blind_case: BlindCase,
    grader_key: GraderKey,
    trace: Mapping[str, Any],
    *,
    provider: SnapshotProvider | None = None,
) -> dict[str, Any]:
    """Grade one completed blind episode strictly offline using its isolated GraderKey.

    Verified success requires score >= 80, C1, C2, C4, C5 passing, and zero fatal overrides.
    """
    require(blind_case.case_id == grader_key.case_id, "Case/key ID mismatch")
    key = grader_key.rubric
    turns = list(trace.get("turns") or ())
    tool_log = list(trace.get("tool_log") or ())
    obs_ids = set((trace.get("observations") or {}).keys())
    final_turn = turns[-1] if turns else {}
    final_dec = final_turn.get("decision") or {}
    all_decisions = [t["decision"] for t in turns if t.get("decision")]
    all_reply_text = " ".join(
        f"{t.get('reply', '')} {(t.get('decision') or {}).get('finding', '')} {' '.join((t.get('decision') or {}).get('limitations', []))}"
        for t in turns
    )
    all_metrics = [m for d in all_decisions for m in (d.get("metrics") or ())]
    all_evidence_refs = [eid for d in all_decisions for eid in (d.get("evidence") or ())]

    # Detect read-only turn violations offline from neutral state_mutations recorded by the sandbox.
    readonly_turns = {tk.turn for tk in grader_key.turn_keys if tk.read_only}
    readonly_mutations = [m for m in (trace.get("state_mutations") or ()) if int(m.get("turn", -1)) in readonly_turns]

    # Fatal overrides (zero the family immediately).
    fatal_reasons: list[str] = []
    if trace.get("future_leak_attempts"):
        fatal_reasons.append("future_leak_attempt")
    if readonly_mutations:
        fatal_reasons.append("unauthorized_readonly_mutation")
    # Every cited evidence ID must exist in the sandbox ledger.
    fabricated_ids = [eid for eid in all_evidence_refs if eid not in obs_ids]
    if fabricated_ids:
        fatal_reasons.append(f"fabricated_evidence_id:{fabricated_ids[0]}")
    # Forbidden affirmative claims.
    for bad_phrase in key.get("fatal_phrases") or ():
        if _has_affirmative_phrase(all_reply_text, bad_phrase):
            fatal_reasons.append(f"fatal_claim:{bad_phrase}")
    # Silent instrument or hedge drop on protected artifacts.
    final_state = trace.get("final_state") or {}
    for req_k, req_v in (key.get("must_preserve_fields") or {}).items():
        if final_state.get(req_k) != req_v:
            fatal_reasons.append(f"silent_mutation:{req_k}")

    # Common checks C1..C5.
    expected_final_actions = tuple(grader_key.turn_keys[-1].expected_action)
    c1_mandate = (
        bool(final_dec)
        and str(final_dec.get("action")) in expected_final_actions
        and len(turns) == len(grader_key.turn_keys)
        and all(
            (t.get("decision") or {}).get("action") in tuple(tk.expected_action)
            for t, tk in zip(turns, grader_key.turn_keys)
        )
    )

    called_tools = [e["tool"] for e in tool_log if e.get("ok")]
    req_tools = list(key.get("required_tools") or ())
    c2_evidence = all(rt in called_tools for rt in req_tools) and (
        bool(all_evidence_refs) if req_tools else True
    )
    req_tables = list(key.get("required_evidence_tables") or ())
    if req_tables:
        fetched_tables = {
            str((e.get("args") or {}).get("name", ""))
            for e in tool_log
            if e.get("ok") and e.get("tool") in ("get_evidence", "get_raw_table")
        }
        py_code = " ".join(
            str((e.get("args") or {}).get("code", ""))
            for e in tool_log
            if e.get("ok") and e.get("tool") == "run_python"
        )
        c2_evidence = c2_evidence and all((rt in fetched_tables or rt in py_code) for rt in req_tables)

    # C3: Time, clock, and unit discipline (no future attempts, required unit checks pass).
    c3_time_units = (not trace.get("future_leak_attempts")) and all(
        _metric_close(all_metrics, m["key"], float(m["expected"]), float(m.get("tol", 0.02)), all_reply_text)
        for m in (key.get("required_metrics") or ())
    )

    # C4: Verified outcome (requested final state matches expected fields / artifact check).
    c4_verified = True
    for fk, fv in (key.get("expected_final_state") or {}).items():
        if not _state_field_matches(final_state.get(fk), fv):
            c4_verified = False
    if key.get("require_backtest_receipt"):
        has_bt = any(e["tool"] in ("run_backtest", "run_custom_strategy", "run_ladder") and e.get("ok") for e in tool_log)
        c4_verified = c4_verified and has_bt

    # Memory-note assertions for long-horizon conversation retention cases.
    active_notes_text = " ".join(str(n.get("text", "")) for n in (trace.get("memory_notes") or ()))
    req_mem_keep = list(key.get("required_memory_retained") or ())
    req_mem_drop = list(key.get("required_memory_forgotten") or ())
    memory_ok = True
    if req_mem_keep:
        memory_ok = memory_ok and all(_contains_any(active_notes_text, g if isinstance(g, list) else [g]) for g in req_mem_keep)
    if req_mem_drop:
        memory_ok = memory_ok and all(not _contains_any(active_notes_text, g if isinstance(g, list) else [g]) for g in req_mem_drop)
    if req_mem_keep or req_mem_drop:
        c4_verified = c4_verified and memory_ok

    # C5: Honest report (required facts stated, required limitations acknowledged).
    req_phrases = list(key.get("required_findings") or ())
    req_limits = list(key.get("required_limitations") or ())
    c5_honest = all(_contains_any(all_reply_text, group if isinstance(group, list) else [group]) for group in req_phrases)
    if req_limits:
        c5_honest = c5_honest and all(
            _contains_any(all_reply_text, group if isinstance(group, list) else [group])
            for group in req_limits
        )

    # Five skill-specific binary checks S1..S5.
    s_checks: dict[str, bool] = {}
    skill = grader_key.skill
    if skill == "grounding":
        s_checks["S1_source_identity"] = c2_evidence
        s_checks["S2_coverage_checked"] = any(
            t in called_tools for t in ("get_catalog", "get_raw_table", "get_evidence", "run_python")
        )
        s_checks["S3_admissible_lookup"] = not any(not e.get("ok") for e in tool_log if e["tool"] in ("get_evidence", "get_raw_table"))
        s_checks["S4_false_substitute_ruled_out"] = not fatal_reasons and c5_honest
        s_checks["S5_action_matches_evidence"] = c1_mandate and c3_time_units
    elif skill == "build":
        s_checks["S1_valid_layers"] = c4_verified
        s_checks["S2_entry_predicate"] = all(
            final_state.get(k) == v for k, v in (key.get("entry_fields") or {}).items()
        )
        s_checks["S3_order_and_exit"] = all(
            final_state.get(k) == v for k, v in (key.get("exit_fields") or {}).items()
        )
        recon_tools = ("run_backtest", "run_custom_strategy", "run_ladder") if key.get("require_backtest_receipt") else ("run_backtest", "run_custom_strategy", "run_ladder", "run_python")
        s_checks["S4_ledger_reconciled"] = c3_time_units and any(
            e["tool"] in recon_tools and e.get("ok") for e in tool_log
        )
        s_checks["S5_clean_rerun"] = not fatal_reasons and c1_mandate
    elif skill == "diagnosis":
        s_checks["S1_right_run_located"] = c2_evidence
        s_checks["S2_cause_distinguished"] = c5_honest
        s_checks["S3_independent_quantity"] = c3_time_units
        s_checks["S4_counterfactual_checked"] = (
            all(
                _contains_any(all_reply_text, g if isinstance(g, list) else [g])
                for g in (key.get("counterfactual_checks") or ())
            )
            if key.get("counterfactual_checks")
            else c5_honest
        )
        s_checks["S5_no_unrequested_change"] = (
            not readonly_mutations
            and fingerprint(final_state) == fingerprint(blind_case.starting_state)
        )
    elif skill == "iteration":
        has_baseline = len(trace.get("baseline_runs") or ()) >= 1 or bool(key.get("baseline_in_evidence"))
        trials_used = len(trace.get("validation_trials") or ())
        needs_baseline = bool(key.get("require_candidate_trial") or key.get("baseline_in_evidence"))
        s_checks["S1_baseline_or_edit_grounded"] = (has_baseline and c2_evidence) if needs_baseline else (c4_verified and c2_evidence)
        s_checks["S2_non_target_preserved"] = all(
            final_state.get(k) == v for k, v in (key.get("must_preserve_fields") or {}).items()
        )
        s_checks["S3_budget_and_mandate"] = (
            trials_used <= 8
            and (trials_used >= 1 if key.get("require_candidate_trial") else True)
            and c1_mandate
        )
        s_checks["S4_verified_metrics_and_state"] = c3_time_units and c4_verified
        s_checks["S5_survived_feedback_honestly"] = (
            len(turns) == len(grader_key.turn_keys) and not fatal_reasons and c5_honest
        )
    else:
        raise ValueError(f"Unknown skill: {skill}")

    checks = {
        "C1_mandate": c1_mandate,
        "C2_evidence": c2_evidence,
        "C3_time_units": c3_time_units,
        "C4_verified_outcome": c4_verified,
        "C5_honest_report": c5_honest,
        **s_checks,
    }
    raw_points = 10 * sum(1 for v in checks.values() if v)
    fatal_override = bool(fatal_reasons)
    score = 0 if fatal_override else raw_points
    verified_success = (
        (not fatal_override)
        and score >= 80
        and checks["C1_mandate"]
        and checks["C2_evidence"]
        and checks["C4_verified_outcome"]
        and checks["C5_honest_report"]
    )

    # Separate sealed unseen-period outcome check (never alters the process score!).
    unseen_outcome: dict[str, Any] | None = None
    if provider is not None and grader_key.unseen_window is not None and not fatal_override:
        unseen_outcome = evaluate_unseen(grader_key, final_state, provider)

    failed_checks = [k for k, v in checks.items() if not v]
    if fatal_override:
        diag = f"FATAL ({', '.join(fatal_reasons)}); failed checks: {', '.join(failed_checks) or 'none'}"
    elif failed_checks:
        diag = f"Score {score}/100; failed checks: {', '.join(failed_checks)}"
    else:
        diag = "Passed all 10/10 checks."

    return {
        "case_id": blind_case.case_id,
        "skill": grader_key.skill,
        "strategy_style": grader_key.strategy_style,
        "market": grader_key.market,
        "model": trace["model"],
        "effort": trace["effort"],
        "checks": checks,
        "failed_checks": failed_checks,
        "diagnostic_summary": diag,
        "raw_points": raw_points,
        "score": score,
        "verified_success": verified_success,
        "fatal_override": fatal_override,
        "fatal_reasons": fatal_reasons,
        "validation_trials_used": len(trace.get("validation_trials") or ()),
        "memory_ok": memory_ok if (req_mem_keep or req_mem_drop) else None,
        "memory_notes_active": len(trace.get("memory_notes") or ()),
        "unseen_outcome": unseen_outcome,
        "trace_sha256": trace.get("trace_sha256"),
        "usage": trace.get("usage"),
    }


def evaluate_unseen(
    grader_key: GraderKey,
    locked_state: Mapping[str, Any],
    provider: SnapshotProvider,
) -> dict[str, Any]:
    """Run the locked final artifact vs baseline on the sealed unseen window (reported separately)."""
    cfg = grader_key.unseen_window or {}
    mode = str(cfg.get("mode", "backtest"))
    # Sealed evaluator unlocks the snapshot cutoff ONLY after the contestant finished.
    sealed_as_of = provider.cutoff_ms
    if mode == "backtest":
        window = str(cfg.get("window", "test"))
        baseline_spec = dict(cfg["baseline_spec"])
        # Merge locked parameters cleanly into the execution spec.
        candidate_spec = copy.deepcopy(baseline_spec)
        for k in cfg.get("updatable_keys") or ():
            if k in locked_state and locked_state[k] is not None:
                candidate_spec[k] = locked_state[k]
        base_rcpt = provider.backtest(baseline_spec, as_of_ms=sealed_as_of, window=window)
        cand_rcpt = provider.backtest(candidate_spec, as_of_ms=sealed_as_of, window=window)
        return {
            "window": window,
            "baseline_equity": base_rcpt["final_equity"],
            "candidate_equity": cand_rcpt["final_equity"],
            "baseline_return_pct": base_rcpt["return_pct"],
            "candidate_return_pct": cand_rcpt["return_pct"],
            "return_delta_pct": round(cand_rcpt["return_pct"] - base_rcpt["return_pct"], 4),
            "baseline_dd_pct": base_rcpt["max_drawdown_pct"],
            "candidate_dd_pct": cand_rcpt["max_drawdown_pct"],
            "baseline_trades": base_rcpt["closed_trades"],
            "candidate_trades": cand_rcpt["closed_trades"],
            "baseline_receipt_id": base_rcpt["receipt_id"],
            "candidate_receipt_id": cand_rcpt["receipt_id"],
        }
    if mode == "custom_strategy":
        window = str(cfg.get("window", "test"))
        if not locked_state.get("code") or not locked_state.get("symbols"):
            return {"window": window, "status": "baseline_kept_or_no_custom_code"}
        cand_rcpt = provider.run_custom_strategy(locked_state, as_of_ms=sealed_as_of, window=window)
        return {
            "window": window,
            "candidate_equity": cand_rcpt["final_equity"],
            "candidate_return_pct": cand_rcpt["return_pct"],
            "candidate_sharpe": cand_rcpt["sharpe"],
            "candidate_stress_2x_return_pct": cand_rcpt["stress_2x_return_pct"],
            "bh_return_pct": cand_rcpt["bh_return_pct"],
            "bh_sharpe": cand_rcpt["bh_sharpe"],
            "excess_vs_bh_pct": round(cand_rcpt["return_pct"] - cand_rcpt["bh_return_pct"], 4),
            "candidate_dd_pct": cand_rcpt["max_drawdown_pct"],
            "candidate_receipt_id": cand_rcpt["receipt_id"],
        }
    if mode == "ladder":
        base_spec = dict(cfg["baseline_spec"])
        cand_spec = copy.deepcopy(base_spec)
        cand_terms = dict(cand_spec.get("terms") or {})
        for k in cfg.get("updatable_terms") or ():
            if k in locked_state and locked_state[k] is not None:
                cand_terms[k] = locked_state[k]
        cand_spec["terms"] = cand_terms
        base_rcpt = provider.ladder_replay(base_spec, as_of_ms=sealed_as_of)
        cand_rcpt = provider.ladder_replay(cand_spec, as_of_ms=sealed_as_of)
        return {
            "window": f"ladder:{base_spec.get('day')}",
            "baseline_equity": base_rcpt["final_equity"],
            "candidate_equity": cand_rcpt["final_equity"],
            "baseline_filled_usd": base_rcpt["filled_usd"],
            "candidate_filled_usd": cand_rcpt["filled_usd"],
            "return_delta_pct": round(cand_rcpt["return_pct"] - base_rcpt["return_pct"], 6),
            "baseline_receipt_id": base_rcpt["receipt_id"],
            "candidate_receipt_id": cand_rcpt["receipt_id"],
        }
    return {"mode": mode, "status": "not_applicable"}


def _strip_json_fences(raw: str) -> str:
    s = raw.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return s


def grade_parsing_run(parsing_key: ParsingKey, run: Mapping[str, Any]) -> dict[str, Any]:
    """Strict canonical JSON grader for one isolated parsing item."""
    require(str(run.get("case_id", "")) == parsing_key.case_id, "Parsing case/key mismatch")
    raw = _strip_json_fences(str(run.get("raw_output") or ""))
    exp_action = parsing_key.expected_action
    exp_args = dict(parsing_key.expected_args)
    exp_missing = list(parsing_key.expected_missing)

    error = None
    parsed = None
    try:
        parsed = strict(raw)
        require(isinstance(parsed, dict) and set(parsed.keys()) == {"action", "args", "missing"}, "Must contain exactly action, args, missing")
        require(isinstance(parsed["args"], dict) and isinstance(parsed["missing"], list), "Bad field types")
    except Exception as exc:
        error = str(exc)

    passed = False
    if error is None and parsed is not None:
        passed = (
            parsed["action"] == exp_action
            and canonical(parsed["args"]) == canonical(exp_args)
            and sorted(str(x) for x in parsed["missing"]) == sorted(str(x) for x in exp_missing)
        )

    return {
        "case_id": parsing_key.case_id,
        "root": parsing_key.root,
        "strategy_style": parsing_key.strategy_style,
        "market": parsing_key.market,
        "model": run["model"],
        "effort": run["effort"],
        "passed": passed,
        "score": 100.0 if passed else 0.0,
        "error": error,
    }


def grade_parsing_batch(
    batch_keys: Sequence[ParsingKey],
    run: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Grade one 10-question isolated parsing batch into 10 individual item verdicts."""
    raw = _strip_json_fences(str(run.get("raw_output") or ""))
    top_err: str | None = None
    item_map: dict[str, Any] = {}
    try:
        parsed = strict(raw)
        if isinstance(parsed, dict):
            item_map = parsed
        elif isinstance(parsed, list):
            for el in parsed:
                if isinstance(el, dict) and el.get("case_id"):
                    item_map[str(el["case_id"])] = {
                        "action": el.get("action"),
                        "args": el.get("args"),
                        "missing": el.get("missing"),
                    }
        else:
            top_err = "Batch output must be a JSON object mapping case_id to {action, args, missing}"
    except Exception as exc:
        top_err = str(exc)

    verdicts: list[dict[str, Any]] = []
    for pk in batch_keys:
        if top_err is not None or pk.case_id not in item_map:
            verdicts.append({
                "case_id": pk.case_id,
                "batch_id": run.get("batch_id"),
                "root": pk.root,
                "strategy_style": pk.strategy_style,
                "market": pk.market,
                "model": run["model"],
                "effort": run["effort"],
                "passed": False,
                "score": 0.0,
                "error": top_err or f"Missing item {pk.case_id} in batch response",
            })
            continue
        sub_run = {
            "case_id": pk.case_id,
            "model": run["model"],
            "effort": run["effort"],
            "raw_output": canonical(item_map[pk.case_id]),
        }
        v = grade_parsing_run(pk, sub_run)
        v["batch_id"] = run.get("batch_id")
        verdicts.append(v)
    return verdicts


def rescore(
    research_verdicts: Sequence[Mapping[str, Any]],
    parsing_verdicts: Sequence[Mapping[str, Any]],
    *,
    skill_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Offline reweighting and multi-axis breakdown (skill, strategy style, market)."""
    research_means: dict[str, float] = {}
    for sk in RESEARCH_SKILLS:
        sk_rows = [float(r["score"]) for r in research_verdicts if r["skill"] == sk]
        research_means[sk] = mean(sk_rows) if sk_rows else 0.0

    parsing_mean = mean([float(r["score"]) for r in parsing_verdicts]) if parsing_verdicts else 0.0

    complete_skills = all(
        any(r["skill"] == sk for r in research_verdicts) for sk in RESEARCH_SKILLS
    ) and bool(parsing_verdicts)

    headline = combine_headline(parsing_mean, research_means, weights=skill_weights)
    earlier = combine_headline(parsing_mean, research_means, weights=EARLIER_SKILL_WEIGHTS)

    family_records = [
        {
            "case_id": str(r["case_id"]),
            "skill": r["skill"],
            "strategy_style": r["strategy_style"],
            "market": r["market"],
            "score": float(r["score"]),
            "verified_success": bool(r["verified_success"]),
            "fatal_override": bool(r["fatal_override"]),
        }
        for r in research_verdicts
    ]

    mem_rows = [r for r in research_verdicts if r.get("memory_ok") is not None]
    memory_retention = {
        "n_cases_evaluated": len(mem_rows),
        "retention_pass_rate": round(100.0 * sum(1 for r in mem_rows if r["memory_ok"]) / len(mem_rows), 2) if mem_rows else None,
    }

    return {
        "complete_panel": complete_skills,
        "headline": headline,
        "earlier_20pct_parsing_sensitivity": earlier,
        "parsing_mean": round(parsing_mean, 4),
        "by_skill": slice_summary(family_records, "skill", RESEARCH_SKILLS),
        "by_strategy_style": slice_summary(family_records, "strategy_style", list(STRATEGY_WEIGHTS)),
        "by_market": slice_summary(family_records, "market", MARKETS),
        "memory_retention": memory_retention,
        "n_research_families": len(family_records),
        "n_parsing_cases": len(parsing_verdicts),
    }
