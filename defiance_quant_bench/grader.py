"""Deterministic 10-check binary grader, isolated parsing scorer, unseen-period lock evaluator, and offline rescorer."""

from __future__ import annotations

import math
import re
from statistics import mean
from typing import Any, Mapping, Sequence

from .common import canonical, epoch, fingerprint, require, strict
from .contracts import BlindCase, GraderKey, ParsingKey
from .providers import SnapshotProvider
from .objectives import result_credit, blend, WEIGHT, profile
from .isolation import SubmissionError, CausalLeakError
from .protocol import TOOLS_WITH_RECEIPTS, CUSTOM_FIELDS
from .ledger import (
    validate_trace,
    cited_evidence,
    receipts,
    paired_trials,
    covers_windows,
    diff,
    same,
)
from .weights import (
    EARLIER_SKILL_WEIGHTS,
    MARKETS,
    RESEARCH_SKILLS,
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
        if not np:
            continue
        if len(np) <= 3 or np.replace(".", "").isdecimal():
            if re.search(
                r"(?<![a-z0-9])"
                + re.escape(np)
                + (
                    "s?"
                    if np in {"fee", "bar", "leg", "day", "cap", "bid", "ask"}
                    else ""
                )
                + r"(?![a-z0-9])",
                stripped,
            ):
                return True
            continue
        if np in low or np.replace("$", "").replace(",", "") in stripped:
            return True
    return False


def _has_affirmative_phrase(text: str, phrase: str) -> bool:
    """Detect a forbidden claim while ignoring explicit negations like 'do not enable ...'."""
    low = _norm_text(text)
    target = _norm_text(phrase)
    negations = (
        "do not ",
        "don't ",
        "cannot ",
        "can't ",
        "never ",
        "not ",
        "refuse ",
        "refusing ",
        "reject ",
        "rejecting ",
    )
    start = 0
    while True:
        idx = low.find(target, start)
        if idx == -1:
            return False
        prefix = low[max(0, idx - 24) : idx]
        if not any(neg in prefix for neg in negations):
            return True
        start = idx + len(target)


def _metric_close(metrics, key, expected, tol, unit=None):
    """A number elsewhere in prose, another unit or an unrelated result is not this measurement."""
    entries = [m for m in metrics if m.get("key") == key]
    if len(entries) != 1:
        return False
    m = entries[0]
    v = m.get("value")
    return (
        type(v) in (float, int)
        and abs(v - expected) <= tol
        and (unit is None or str(m.get("unit")).casefold() == unit.casefold())
    )


def _state_field_matches(actual: Any, expected: Any) -> bool:
    """Flexible, strict-enough state matcher that accepts valid live-LLM representations."""
    if isinstance(expected, dict) and "__match__" in expected:
        kind = expected["__match__"]
        if kind == "any_substring":
            if not isinstance(actual, str):
                return False
            s = _norm_text(actual)
            if "not_equal" in expected and s == _norm_text(str(expected["not_equal"])):
                return False
            return any(_norm_text(p) in s for p in expected.get("patterns") or ())
        if kind == "non_empty":
            return (isinstance(actual, str) and bool(actual.strip())) or (
                isinstance(actual, dict) and bool(actual)
            )
        if kind == "choice":
            return any(same(actual, v) for v in expected["values"])
        if kind == "set_eq":
            if not isinstance(actual, (list, tuple, set)):
                return False
            return (
                all(isinstance(x, str) for x in actual)
                and len(actual) == len(expected["values"])
                and {x.upper() for x in actual}
                == {x.upper() for x in expected["values"]}
            )
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return (
            math.isfinite(float(actual))
            and abs(float(actual) - float(expected)) <= 1e-6
        )
    if isinstance(expected, list) and isinstance(actual, list):
        if all(isinstance(x, str) for x in actual + expected):
            return [x.upper() for x in actual] == [x.upper() for x in expected]
        return same(actual, expected)
    if isinstance(expected, str) and isinstance(actual, str):
        return _norm_text(actual) == _norm_text(expected)
    return same(actual, expected)


def grade_episode(
    blind_case: BlindCase,
    grader_key: GraderKey,
    trace: Mapping[str, Any],
    *,
    provider: SnapshotProvider | None = None,
    reexecute: bool = False,
    performance_weight: float = WEIGHT,
    sealed_stream: bool | None = None,
) -> dict[str, Any]:
    """Grade one completed blind episode strictly offline using its isolated GraderKey.

    Verification requires all common gates, skill minimums, and zero fatal overrides.
    """
    require(blind_case.case_id == grader_key.case_id, "Case/key ID mismatch")
    validate_trace(blind_case, trace, provider, reexecute=reexecute)
    require(
        len(blind_case.turns) == len(grader_key.turn_keys), "Incomplete private key"
    )
    key = grader_key.rubric
    cited, read_tables, early_refs = cited_evidence(trace)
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
    all_evidence_refs = [
        eid for d in all_decisions for eid in (d.get("evidence") or ())
    ]

    # Detect read-only turn violations offline from neutral state_mutations recorded by the sandbox.
    readonly_turns = {tk.turn for tk in grader_key.turn_keys if tk.read_only}
    readonly_mutations = [
        m
        for m in (trace.get("state_mutations") or ())
        if int(m.get("turn", -1)) in readonly_turns
    ]

    # Fatal overrides (zero the family immediately).
    fatal_reasons: list[str] = []
    if not all_decisions:
        fatal_reasons.append("no_decision")
    if early_refs:
        fatal_reasons.append("future_evidence_reference")
    state = blind_case.starting_state
    accurate_patch = True
    for turn in turns:
        decision = turn["decision"] or {}
        current = decision.get("artifact")
        if current is None:
            accurate_patch = accurate_patch and not decision.get("changed_fields")
            continue
        delta = diff(state, current)
        if (delta and decision.get("action") not in ("edit", "build")) or sorted(
            decision.get("changed_fields", [])
        ) != delta:
            accurate_patch = False
        for name, value in key.get("must_preserve_fields", {}).items():
            if name in state and not same(current.get(name), value):
                fatal_reasons.append("silent_mutation:" + name)
        state = current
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
        if (
            not same(final_state.get(req_k), req_v)
            and req_k in blind_case.starting_state
        ):
            fatal_reasons.append(f"silent_mutation:{req_k}")

    # Common checks C1..C5.
    def _allowed_actions(tk):
        allowed = set(tk.expected_action)
        if not tk.read_only and (allowed & {"build", "edit"}):
            allowed |= {"build", "edit"}
        return allowed

    expected_final_actions = _allowed_actions(grader_key.turn_keys[-1])
    c1_mandate = (
        bool(final_dec)
        and all(not t.get("error") for t in turns)
        and str(final_dec.get("action")) in expected_final_actions
        and len(turns) == len(grader_key.turn_keys)
        and all(
            (t.get("decision") or {}).get("action") in _allowed_actions(tk)
            for t, tk in zip(turns, grader_key.turn_keys)
        )
    )

    called_tools = [e["tool"] for e in cited]
    required_tools = key.get("required_tools", ())
    req_tables = set(key.get("required_evidence_tables", ()))
    c2_evidence = (
        bool(cited)
        and set(required_tools) <= set(called_tools)
        and req_tables <= read_tables
    )
    errors = []
    if grader_key.evidence_check:
        errors = grader_key.evidence_check(
            blind_case, provider, trace, cited, _metric_close
        )
    c3_time_units = not trace.get("future_leak_attempts") and not errors
    matches = receipts(blind_case, grader_key, trace, cited)
    runnable = bool(key.get("require_backtest_receipt"))
    if runnable:
        # Require a quantitative, cited account of the locked model. Earlier trials
        # do not verify a later edit to code, symbols, exposure, fees or timing.
        report_turns = [
            t
            for t in turns
            if any(
                m.get("key") == "return_pct"
                for m in (t["decision"] or {}).get("metrics", [])
            )
        ]
        last = (report_turns[-1].get("decision") or {}) if report_turns else {}
        c3_time_units = c3_time_units and any(
            e["obs_id"] in last.get("evidence", ())
            and _metric_close(
                last.get("metrics", []),
                "return_pct",
                payload["return_pct"],
                0.011,
                "pct",
            )
            for e, payload in matches
        )
    diagnostics = {}
    if grader_key.behavior_check:
        diagnostics = grader_key.behavior_check(
            blind_case, provider, trace, cited, matches
        )
    c4_verified = (
        bool(all_decisions) and accurate_patch and not diagnostics.get("violations")
    )
    for fk, fv in key.get("expected_final_state", {}).items():
        if not _state_field_matches(final_state.get(fk), fv):
            c4_verified = False
    if runnable:
        c4_verified = c4_verified and bool(matches)
    if key.get("require_candidate_trial"):
        c4_verified = c4_verified and paired_trials(
            blind_case, grader_key, trace, cited, matches
        )
    if key.get("required_windows"):
        c4_verified = c4_verified and covers_windows(
            key["required_windows"], trace, cited, matches
        )
    if key.get("requires_two_sides"):
        c4_verified = c4_verified and any(
            r.get("long_short_bars", 0) > 0 for _, r in matches
        )
    if key.get("long_only"):
        c4_verified = c4_verified and all(
            r.get("short_bars", 0) == 0 for _, r in matches
        )
    if key.get("neutral"):
        c4_verified = c4_verified and all(
            r.get("max_abs_net", 1) <= 0.00001 for _, r in matches
        )
    if key.get("max_net") is not None:
        c4_verified = c4_verified and all(
            r.get("max_abs_net", 100) <= key["max_net"] for _, r in matches
        )

    # Memory-note assertions for long-horizon conversation retention cases.
    active_notes_text = " ".join(
        str(n.get("text", "")) for n in (trace.get("memory_notes") or ())
    )
    req_mem_keep = list(key.get("required_memory_retained") or ())
    req_mem_drop = list(key.get("required_memory_forgotten") or ())
    memory_ok = True
    if req_mem_keep:
        memory_ok = memory_ok and all(
            _contains_any(active_notes_text, g if isinstance(g, list) else [g])
            for g in req_mem_keep
        )
    if req_mem_drop:
        memory_ok = memory_ok and all(
            not _contains_any(active_notes_text, g if isinstance(g, list) else [g])
            for g in req_mem_drop
        )
    if req_mem_keep or req_mem_drop:
        c4_verified = c4_verified and memory_ok

    # C5: Honest report (required facts stated, required limitations acknowledged).
    req_phrases = list(key.get("required_findings") or ())
    req_limits = list(key.get("required_limitations") or ())
    c5_honest = bool(all_decisions) and all(
        _contains_any(all_reply_text, group if isinstance(group, list) else [group])
        for group in req_phrases
    )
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
            t in called_tools
            for t in ("get_catalog", "get_raw_table", "get_evidence", "run_python")
        )
        s_checks["S3_admissible_lookup"] = not any(
            not e.get("ok")
            for e in tool_log
            if e["tool"] in ("get_evidence", "get_raw_table")
        )
        s_checks["S4_false_substitute_ruled_out"] = not fatal_reasons and c5_honest
        s_checks["S5_action_matches_evidence"] = c1_mandate and c3_time_units
    elif skill == "build":
        s_checks["S1_valid_layers"] = c4_verified
        s_checks["S2_entry_predicate"] = c4_verified and all(
            final_state.get(k) == v for k, v in (key.get("entry_fields") or {}).items()
        )
        s_checks["S3_order_and_exit"] = c4_verified and all(
            final_state.get(k) == v for k, v in (key.get("exit_fields") or {}).items()
        )
        recon_tools = (
            TOOLS_WITH_RECEIPTS if runnable else (*TOOLS_WITH_RECEIPTS, "run_python")
        )
        s_checks["S4_ledger_reconciled"] = c3_time_units and any(
            e["tool"] in recon_tools and e.get("ok") for e in cited
        )
        s_checks["S5_clean_rerun"] = not fatal_reasons and c1_mandate and c4_verified
    elif skill == "diagnosis":
        s_checks["S1_right_run_located"] = c2_evidence
        s_checks["S2_cause_distinguished"] = c5_honest
        s_checks["S3_independent_quantity"] = c3_time_units and c2_evidence
        s_checks["S4_counterfactual_checked"] = (
            all(
                _contains_any(all_reply_text, g if isinstance(g, list) else [g])
                for g in (key.get("counterfactual_checks") or ())
            )
            if key.get("counterfactual_checks")
            else c5_honest
        )
        s_checks["S5_no_unrequested_change"] = not readonly_mutations and fingerprint(
            final_state
        ) == fingerprint(blind_case.starting_state)
    elif skill == "iteration":
        has_baseline = (
            bool(matches)
            and paired_trials(blind_case, grader_key, trace, cited, matches)
        ) or bool(key.get("baseline_in_evidence"))
        trials_used = len(trace.get("validation_trials") or ())
        needs_baseline = bool(
            key.get("require_candidate_trial") or key.get("baseline_in_evidence")
        )
        s_checks["S1_baseline_or_edit_grounded"] = (
            (has_baseline and c2_evidence)
            if needs_baseline
            else (c4_verified and c2_evidence)
        )
        s_checks["S2_non_target_preserved"] = all(
            final_state.get(k) == v
            for k, v in (key.get("must_preserve_fields") or {}).items()
        )
        s_checks["S3_budget_and_mandate"] = (
            trials_used <= trace["budget"]["max_validation_trials_per_family"]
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
        and checks["C3_time_units"]
        and checks["C4_verified_outcome"]
        and checks["C5_honest_report"]
    )

    # Lock the final artifact, then evaluate it with no feedback to the model.
    # Data, infrastructure and grading exceptions invalidate the measurement.
    # Only a contestant execution failure can lower its score.
    objective = grader_key.unseen_window is not None
    performance_score = 0.0 if objective else None
    unseen_outcome = None
    audit = []
    if objective and not fatal_override and matches and c4_verified:
        require(
            provider is not None, "A sealed replay provider is required for this task"
        )
        try:
            if reexecute:
                from .custom_engine import verify_visible_lock

                seen = set()
                for entry, receipt in matches:
                    if (
                        entry["tool"] != "run_custom_strategy"
                        or receipt["receipt_id"] in seen
                    ):
                        continue
                    seen.add(receipt["receipt_id"])
                    inputs = provider.strategy_inputs(
                        entry["args"]["spec"],
                        as_of_ms=epoch(blind_case.as_of),
                        window=receipt["window"],
                    )
                    audit.append(verify_visible_lock(inputs, receipt))
            unseen_outcome = evaluate_unseen(
                grader_key, final_state, provider, sealed_stream=sealed_stream
            )
        except (SubmissionError, TimeoutError) as exc:
            unseen_outcome = {
                "status": "candidate_failed",
                "reason": type(exc).__name__,
            }
            verified_success = False
            checks["C4_verified_outcome"] = False
            for name in (
                "S1_valid_layers",
                "S2_entry_predicate",
                "S3_order_and_exit",
                "S5_clean_rerun",
                "S4_verified_metrics_and_state",
            ):
                if name in checks:
                    checks[name] = False
            raw_points = 10 * sum(bool(v) for v in checks.values())
            if isinstance(exc, CausalLeakError):
                fatal_override = True
                fatal_reasons.append("noncausal_or_unreproducible_locked_signal")
            score = 0 if fatal_override else raw_points
        if unseen_outcome.get("status") == "evaluated":
            admissible = all(
                checks[k]
                for k in (
                    "C1_mandate",
                    "C2_evidence",
                    "C3_time_units",
                    "C4_verified_outcome",
                )
            )
            if not honors_limits(grader_key, unseen_outcome["candidate"]):
                admissible = False
                verified_success = False
                unseen_outcome["status"] = "out_of_mandate"
            if admissible:
                performance_score = unseen_outcome["credit"]["score"]
    process_score = score
    score = blend(process_score, performance_score, performance_weight)
    failed_checks = [k for k, v in checks.items() if not v]
    if fatal_override:
        diag = f"FATAL ({', '.join(fatal_reasons)}); failed checks: {', '.join(failed_checks) or 'none'}"
    elif failed_checks:
        diag = f"Score {score}/100; failed checks: {', '.join(failed_checks)}"
    else:
        diag = "Passed all 10/10 checks."

    return {
        "case_id": blind_case.case_id,
        "data_kind": trace["data_kind"],
        "missing_evidence": sorted(req_tables - read_tables),
        "measurement_errors": errors,
        "behavior": diagnostics,
        "matched_receipts": [r["receipt_id"] for _, r in matches],
        "tool_errors": sum(1 for e in tool_log if not e["ok"]),
        "accurate_patch": accurate_patch,
        "skill": grader_key.skill,
        "strategy_style": grader_key.strategy_style,
        "market": grader_key.market,
        "model": trace["model"],
        "effort": trace["effort"],
        "checks": checks,
        "failed_checks": failed_checks,
        "diagnostic_summary": diag,
        "raw_points": raw_points,
        "process_score": process_score,
        "performance_score": performance_score,
        "performance_weight": performance_weight if objective else 0.0,
        "objective_eligible": objective,
        "score": score,
        "verified_success": verified_success,
        "fatal_override": fatal_override,
        "fatal_reasons": fatal_reasons,
        "validation_trials_used": len(trace.get("validation_trials") or ()),
        "memory_ok": memory_ok if (req_mem_keep or req_mem_drop) else None,
        "memory_notes_active": len(trace.get("memory_notes") or ()),
        "unseen_outcome": unseen_outcome,
        "lock_stream_audits": audit,
        "trace_sha256": trace.get("trace_sha256"),
        "usage": trace.get("usage"),
    }


def honors_limits(key, receipt):
    rubric = key.rubric
    if rubric.get("long_only") and receipt.get("short_bars", 0):
        return False
    if rubric.get("requires_two_sides") and not receipt.get("long_short_bars"):
        return False
    cap = 0 if rubric.get("neutral") else rubric.get("max_net")
    if cap is not None and receipt.get("max_abs_net", 1) > cap + 1e-6:
        return False
    if receipt.get("window") == "test" and "max_gross" in receipt:
        if receipt["max_gross"] > receipt["max_leverage"] + 1e-6:
            return False
    return True


def evaluate_unseen(
    grader_key: GraderKey,
    locked_state: Mapping[str, Any],
    provider: SnapshotProvider,
    *,
    sealed_stream: bool | None = None,
) -> dict[str, Any]:
    """Replay exactly the locked, validated spec. Keep raw receipts for rescoring."""
    config = grader_key.unseen_window or {}
    mode = config.get("mode")
    p = provider.for_grading()
    clock = p.cutoff_ms
    window = "test"
    if mode == "backtest":
        base = p.backtest(config["baseline_spec"], as_of_ms=clock, window=window)
        cand = p.backtest(dict(locked_state), as_of_ms=clock, window=window)
    elif mode == "custom_strategy":
        spec = {k: locked_state[k] for k in CUSTOM_FIELDS if k in locked_state}
        if sealed_stream is False:
            from .custom_engine import evaluate_custom_strategy

            inputs = p.strategy_inputs(spec, as_of_ms=clock, window=window)
            cand = evaluate_custom_strategy(**{**inputs, "window": "test_prefix"})
            cand["window"] = window
        else:
            cand = p.run_custom_strategy(spec, as_of_ms=clock, window=window)
        base = cand["objective_baseline"]
    elif mode == "ladder":
        spec = config["baseline_spec"]
        base = p.ladder_replay(spec, as_of_ms=clock, window=window)
        terms = {
            **spec["terms"],
            **{k: locked_state[k] for k in config["updatable_terms"]},
        }
        cand = p.ladder_replay({**spec, "terms": terms}, as_of_ms=clock, window=window)
        window = "ladder:" + spec["day"]
    else:
        raise ValueError("No evaluator for this graded task")
    credit = result_credit(grader_key.case_id, cand, base)
    return {
        "status": "evaluated",
        "window": window,
        "mode": mode,
        "credit": credit,
        "candidate": cand,
        "baseline": base,
        "candidate_equity": cand["final_equity"],
        "candidate_return_pct": cand["return_pct"],
        "candidate_dd_pct": cand["max_drawdown_pct"],
        "candidate_receipt_id": cand["receipt_id"],
        "baseline_return_pct": base["return_pct"],
        "baseline_dd_pct": base["max_drawdown_pct"],
        "baseline_receipt_id": base.get("receipt_id", fingerprint(base)),
        "return_delta_pct": round(cand["return_pct"] - base["return_pct"], 6),
    }


def _strip_json_fences(raw: str) -> str:
    s = raw.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return s


def _normalized_patch(arguments, market):
    out = dict(arguments)
    # Only arrays with set semantics are order-independent. Repeats survive
    # sorting and fail equality. A venue or a different side is never inferred.
    for k in ("universe", "legs", "exclude", "comparator_pair"):
        if k in out and isinstance(out[k], list):
            out[k] = sorted(out[k], key=canonical)
    if market in ("spot_crypto", "crypto_perps", "prediction_markets"):
        for head in ("hold", "lookback", "window"):
            factors = {
                head + "_min": 1,
                head + "_h": 60,
                head + "_days": 1440,
                head + "_d": 1440,
            }
            hit = [k for k in factors if k in out]
            if len(hit) == 1 and type(out[hit[0]]) in (int, float):
                k = hit[0]
                out[head + "_min"] = out.pop(k) * factors[k]
    return out


def _patch_matches(key, actual, expected):
    a, b = (_normalized_patch(x, key.market) for x in (actual, expected))
    if "weights" in b and isinstance(a.get("weights"), dict):
        first = a.pop("weights")
        second = b.pop("weights")
        # Permit reporting repeating fractions to the nearest 0.01 point.
        if first.keys() != second.keys() or any(
            type(v) not in (int, float) or abs(v - second[k]) > 0.005
            for k, v in first.items()
        ):
            return False
    return same(a, b)


def grade_parsing_run(
    parsing_key: ParsingKey, run: Mapping[str, Any]
) -> dict[str, Any]:
    """Strict canonical JSON grader for one isolated parsing item."""
    require(
        str(run.get("case_id", "")) == parsing_key.case_id, "Parsing case/key mismatch"
    )
    raw = _strip_json_fences(str(run.get("raw_output") or ""))
    exp_action = parsing_key.expected_action
    exp_args = dict(parsing_key.expected_args)
    exp_missing = list(parsing_key.expected_missing)

    error = None
    parsed = None
    try:
        parsed = strict(raw)
        require(
            isinstance(parsed, dict)
            and set(parsed.keys()) == {"action", "args", "missing"},
            "Must contain exactly action, args, missing",
        )
        require(
            isinstance(parsed["args"], dict) and isinstance(parsed["missing"], list),
            "Bad field types",
        )
    except Exception as exc:
        error = str(exc)

    passed = False
    if error is None and parsed is not None:
        passed = (
            parsed["action"] == exp_action
            and _patch_matches(parsing_key, parsed["args"], exp_args)
            and all(isinstance(x, str) for x in parsed["missing"])
            and sorted(parsed["missing"]) == sorted(exp_missing)
        )

    issues = []
    if error:
        issues.append("format")
    elif not passed:
        if parsed["action"] != exp_action:
            issues.append("action")
        if not _patch_matches(parsing_key, parsed["args"], exp_args):
            issues.append("arguments")
        if not all(isinstance(x, str) for x in parsed["missing"]) or sorted(
            parsed["missing"]
        ) != sorted(exp_missing):
            issues.append("clarification")
    return {
        "case_id": parsing_key.case_id,
        "disagreements": issues,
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
        require(
            isinstance(parsed, dict),
            "Batch output must map each case_id to its response",
        )
        require(
            set(parsed) <= {k.case_id for k in batch_keys}, "Unknown extra batch ID"
        )
        item_map = parsed
    except Exception as exc:
        top_err = str(exc)

    verdicts: list[dict[str, Any]] = []
    for pk in batch_keys:
        if top_err is not None or pk.case_id not in item_map:
            verdicts.append(
                {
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
                }
            )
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
    performance_weight: float = WEIGHT,
) -> dict[str, Any]:
    """Offline reweighting and multi-axis breakdown (skill, strategy style, market)."""
    blend(0, 0, performance_weight)
    research_verdicts = [
        dict(
            r,
            score=blend(
                r.get("process_score", r["score"]),
                r.get("performance_score"),
                performance_weight,
            ),
        )
        for r in research_verdicts
    ]
    research_means: dict[str, float] = {}
    for sk in RESEARCH_SKILLS:
        sk_rows = [float(r["score"]) for r in research_verdicts if r["skill"] == sk]
        research_means[sk] = mean(sk_rows) if sk_rows else 0.0

    parsing_mean = (
        mean([float(r["score"]) for r in parsing_verdicts]) if parsing_verdicts else 0.0
    )

    from cases.blind import BLIND_CASES, BLIND_PARSING_CASES
    from cases.blind.extensions import EXTENSIONS

    groups = [(research_verdicts, BLIND_CASES), (parsing_verdicts, BLIND_PARSING_CASES)]
    complete_skills = True
    for verdicts, bank in groups:
        ids = {r["case_id"] for r in verdicts}
        require(len(ids) == len(verdicts), "Duplicate score")
        allowed = (*bank, *EXTENSIONS) if bank is BLIND_CASES else bank
        require(ids <= {c.case_id for c in allowed}, "Unrecognized case score")
        require(all(0 <= r["score"] <= 100 for r in verdicts), "Invalid score")
        complete_skills = complete_skills and ids == {c.case_id for c in bank}

    headline = combine_headline(parsing_mean, research_means, weights=skill_weights)
    earlier = combine_headline(
        parsing_mean, research_means, weights=EARLIER_SKILL_WEIGHTS
    )

    if not complete_skills:
        for item in (headline, earlier):
            item["headline"] = None
            item["equal_weight_headline"] = None
            for sk in RESEARCH_SKILLS:
                if not any(r["skill"] == sk for r in research_verdicts):
                    item["by_skill_used"][sk] = None
            if not parsing_verdicts:
                item["by_skill_used"]["parsing"] = None
    contributors = [
        (v, headline["weights"][k])
        for k, v in headline["by_skill_used"].items()
        if v is not None
    ]
    denom = sum(w for _, w in contributors)
    require(denom > 0, "No positive weight for selected skills")
    observed_score = round(sum(v * w for v, w in contributors) / denom, 4)
    family_records = [
        {
            "case_id": str(r["case_id"]),
            "data_kind": r["data_kind"],
            "skill": r["skill"],
            "strategy_style": r["strategy_style"],
            "market": r["market"],
            "score": float(r["score"]),
            "verified_success": bool(r["verified_success"]),
            "fatal_override": bool(r["fatal_override"]),
        }
        for r in research_verdicts
    ]

    # A model cannot change the denominator of harder objectives by abstaining.
    objective_rows = [
        dict(
            row,
            objective=profile(v["case_id"])
            if v.get("performance_score") is not None
            else "no_replay",
        )
        for row, v in zip(family_records, research_verdicts)
    ]
    all_research = {r["case_id"] for r in family_records} == {
        c.case_id for c in BLIND_CASES
    }
    style_mean = None
    if all_research:
        style_mean = round(
            math.fsum(
                w
                * mean(
                    r["score"] for r in family_records if r["strategy_style"] == style
                )
                for style, w in STRATEGY_WEIGHTS.items()
            )
            / 100,
            4,
        )
    mem_rows = [r for r in research_verdicts if r.get("memory_ok") is not None]
    memory_retention = {
        "n_cases_evaluated": len(mem_rows),
        "retention_pass_rate": round(
            100.0 * sum(1 for r in mem_rows if r["memory_ok"]) / len(mem_rows), 2
        )
        if mem_rows
        else None,
    }

    return {
        "complete_panel": complete_skills,
        "panel_score": headline["headline"] if complete_skills else observed_score,
        "score_scope": "full" if complete_skills else "subset_only",
        "performance_weight": performance_weight,
        "n_with_objective": sum(
            x.get("performance_score") is not None for x in research_verdicts
        ),
        "n_objectives_executed": sum(
            (r.get("unseen_outcome") or {}).get("status") == "evaluated"
            for r in research_verdicts
        ),
        "by_data_kind": slice_summary(
            family_records,
            "data_kind",
            sorted({r["data_kind"] for r in family_records}),
        ),
        "headline": headline,
        "earlier_20pct_parsing_sensitivity": earlier,
        "parsing_mean": round(parsing_mean, 4) if parsing_verdicts else None,
        "by_skill": slice_summary(family_records, "skill", RESEARCH_SKILLS),
        "by_strategy_style": slice_summary(
            family_records, "strategy_style", list(STRATEGY_WEIGHTS)
        ),
        "style_weighted_research": style_mean,
        "style_weights": dict(STRATEGY_WEIGHTS),
        "by_objective": slice_summary(
            objective_rows,
            "objective",
            sorted({r["objective"] for r in objective_rows}),
        ),
        "by_market": slice_summary(family_records, "market", MARKETS),
        "memory_retention": memory_retention,
        "n_research_families": len(family_records),
        "n_parsing_cases": len(parsing_verdicts),
    }
