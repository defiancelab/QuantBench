"""End-to-end offline tests, anti-leakage guards, causal prefix lookahead trap, Dee memory, and prod parity.

Uses pure stdlib `unittest` so it runs cleanly under both `python3 -m unittest` and `pytest`.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import os
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from cases.blind import (
    BLIND_CASES,
    BLIND_CASES_BY_CATEGORY,
    BLIND_PARSING_BATCHES,
    BLIND_PARSING_CASES,
    QUESTIONS_DIR,
    RAW_TABLES_DIR,
)
from defiance_quant_bench.cli import run_demo
from defiance_quant_bench.common import canonical, epoch
from defiance_quant_bench.contracts import (
    AdapterReply,
    BlindCase,
    BlindParsingBatch,
    BlindParsingCase,
    BlindTurn,
    BudgetSpec,
)
from defiance_quant_bench.custom_engine import CausalLeakError
from defiance_quant_bench.data import verify as verify_snapshot
from defiance_quant_bench.grader import grade_episode, grade_parsing_batch
from defiance_quant_bench.providers import LocalDefianceProvider, SnapshotProvider
from defiance_quant_bench.reporting import compare_runs, grade_saved_run
from defiance_quant_bench.runner import (
    ScriptedAdapter,
    run_episode,
    run_parsing_batch,
    run_parsing_case,
)
from defiance_quant_bench.runs import (
    PILOT20_PARSING_BATCH_IDS,
    PILOT20_RESEARCH_IDS,
    select_cases,
)
from defiance_quant_bench.sandbox import EpisodeSandbox
from defiance_quant_bench.session import (
    session_init,
    session_next,
    session_status,
    session_submit_parse,
    session_tool,
)
from defiance_quant_bench.weights import (
    EARLIER_SKILL_WEIGHTS,
    MARKETS,
    RESEARCH_SKILLS,
    SKILL_WEIGHTS,
    STRATEGY_WEIGHTS,
    combine_headline,
    validate_weights,
)
from private_grader import (
    GRADER_KEYS,
    PARSING_KEYS,
    build_broken_parsing_batch_adapter,
    build_gold_adapter,
    build_gold_parsing_batch_adapter,
)
from private_grader.references import LEAKY_LOOKAHEAD_CODE

REPO_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = REPO_ROOT / "snapshots" / "ed1_verified"
HAS_SNAPSHOT = (SNAPSHOT_DIR / "manifest.json").is_file()
HAS_PANDAS = importlib.util.find_spec("pandas") is not None


class TestDefianceQuantBench(unittest.TestCase):
    def test_runtime_never_imports_private_grader(self) -> None:
        """Runtime modules and blind loader must NEVER import private_grader."""
        runtime_files = [
            REPO_ROOT / "defiance_quant_bench" / "__init__.py",
            REPO_ROOT / "defiance_quant_bench" / "common.py",
            REPO_ROOT / "defiance_quant_bench" / "contracts.py",
            REPO_ROOT / "defiance_quant_bench" / "custom_engine.py",
            REPO_ROOT / "defiance_quant_bench" / "data.py",
            REPO_ROOT / "defiance_quant_bench" / "providers.py",
            REPO_ROOT / "defiance_quant_bench" / "runner.py",
            REPO_ROOT / "defiance_quant_bench" / "runs.py",
            REPO_ROOT / "defiance_quant_bench" / "sandbox.py",
            REPO_ROOT / "defiance_quant_bench" / "session.py",
            REPO_ROOT / "defiance_quant_bench" / "weights.py",
            REPO_ROOT / "cases" / "blind" / "__init__.py",
            REPO_ROOT / "cases" / "blind" / "bank.py",
        ]
        for path in runtime_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith("private_grader"),
                            f"{path.name} imports private_grader: {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod.startswith("private_grader"),
                        f"{path.name} imports from private_grader: {mod}",
                    )

    def test_zero_cheat_codes_in_blind_surface(self) -> None:
        """Every JSON file, raw CSV, and blind dataclass must contain zero cheat tokens."""
        self.assertEqual(len(BLIND_CASES), 71)
        self.assertEqual(len(BLIND_PARSING_BATCHES), 3)
        self.assertEqual(len(BLIND_PARSING_CASES), 30)
        self.assertEqual(set(BLIND_CASES_BY_CATEGORY.keys()), set(MARKETS))

        forbidden_fields = {
            "rubric",
            "grading_key",
            "unseen_window",
            "read_only",
            "expected_action",
            "expected_args",
            "expected_missing",
            "is_misleading_feedback",
            "skill",
            "strategy_style",
            "market",
        }
        for cls in (BlindCase, BlindTurn, BlindParsingCase, BlindParsingBatch):
            actual_fields = {f.name for f in dataclasses.fields(cls)}
            self.assertEqual(
                actual_fields & forbidden_fields,
                set(),
                f"Grader field leaked into {cls.__name__}",
            )

        forbidden_tokens = (
            "expected_",
            "leaky",
            "grading_key",
            "rubric",
            "fatal_",
            "unseen_window",
            "is_misleading",
            "read_only",
            "gold-reference",
            "pm_deep_book_control",
            "sp500_wf_audit",
            "breakeven_",
            "leave_best_window",
            "exact_diff_usd",
            "outage_is_development_only",
            "missing_bin_snapshots",
            "-advice-only",
            "-conflict-ask",
            "-ambiguity",
            "-explain-only",
        )
        raw_filenames = sorted(p.name for p in RAW_TABLES_DIR.iterdir() if p.is_file())
        self.assertGreaterEqual(len(raw_filenames), 25)

        for path in [
            *sorted(QUESTIONS_DIR.glob("*.json")),
            *sorted(RAW_TABLES_DIR.iterdir()),
        ]:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8").lower()
            for tok in forbidden_tokens:
                self.assertNotIn(
                    tok, text, f"Forbidden token {tok!r} found in {path.name}"
                )

        for case in BLIND_CASES:
            self.assertIn(case.case_id, GRADER_KEYS)
            self.assertEqual(len(case.turns), len(GRADER_KEYS[case.case_id].turn_keys))
            for rt in case.raw_tables:
                self.assertTrue(
                    (RAW_TABLES_DIR / rt).is_file(),
                    f"Missing raw table {rt} for {case.case_id}",
                )
            for t in case.turns:
                low = t.prompt.lower()
                for fname in raw_filenames:
                    self.assertNotIn(
                        fname.lower(),
                        low,
                        f"Raw filename {fname!r} leaked into prompt for {case.case_id} turn {t.turn}",
                    )

        seen_wire: list[str] = []

        def spy_parser(messages: Any, _tools: Any) -> AdapterReply:
            seen_wire.append(canonical(messages))
            return AdapterReply(
                served_model="spy",
                text=canonical(
                    {
                        "action": "advice",
                        "args": {"subject": "profitability"},
                        "missing": [],
                    }
                ),
            )

        sample_parse = next(p for p in BLIND_PARSING_CASES if p.case_id == "P001")
        run_parsing_case(sample_parse, adapter=ScriptedAdapter("spy", spy_parser))
        self.assertNotIn("expected_action", seen_wire[0].lower())

    def test_weights_and_reweighting_invariants(self) -> None:
        self.assertAlmostEqual(sum(SKILL_WEIGHTS.values()), 100.0)
        self.assertEqual(SKILL_WEIGHTS["build"], 40.0)
        self.assertEqual(SKILL_WEIGHTS["iteration"], 25.0)
        self.assertEqual(SKILL_WEIGHTS["diagnosis"], 15.0)
        self.assertEqual(SKILL_WEIGHTS["parsing"], 12.0)
        self.assertEqual(SKILL_WEIGHTS["grounding"], 8.0)
        self.assertAlmostEqual(sum(STRATEGY_WEIGHTS.values()), 100.0)
        self.assertEqual(STRATEGY_WEIGHTS["event_alt"], 11.0)
        self.assertEqual(STRATEGY_WEIGHTS["simple_ta"], 10.0)
        self.assertEqual(len(MARKETS), 9)

        demo_r = {k: 50.0 for k in RESEARCH_SKILLS}
        self.assertAlmostEqual(combine_headline(100.0, demo_r)["headline"], 56.0)
        self.assertAlmostEqual(
            combine_headline(100.0, demo_r, weights=EARLIER_SKILL_WEIGHTS)["headline"],
            60.0,
        )

        with self.assertRaises(ValueError):
            validate_weights({**SKILL_WEIGHTS, "parsing": 20.0}, list(SKILL_WEIGHTS))

    def test_committed_sp500_example_verifies(self) -> None:
        ex_dir = REPO_ROOT / "defiance_quant_bench" / "resources" / "example"
        m, t = verify_snapshot(ex_dir)
        self.assertIn("sp500.csv", t)
        self.assertEqual(len(t["sp500.csv"]), 480)
        self.assertTrue(m["cutoff"])

    def test_parsing_bank_30_batched_declustering_and_gold_vs_broken(self) -> None:
        roots = [PARSING_KEYS[p.case_id].root for p in BLIND_PARSING_CASES]
        self.assertEqual(len(BLIND_PARSING_BATCHES), 3)
        self.assertEqual(len(BLIND_PARSING_CASES), 30)
        self.assertEqual(len(set(roots)), 30)
        for batch in BLIND_PARSING_BATCHES:
            self.assertEqual(len(batch.items), 10)
            bkeys = [PARSING_KEYS[p.case_id] for p in batch.items]
            g_list = grade_parsing_batch(
                bkeys,
                run_parsing_batch(
                    batch, adapter=build_gold_parsing_batch_adapter(bkeys)
                ),
            )
            b_list = grade_parsing_batch(
                bkeys,
                run_parsing_batch(batch, adapter=build_broken_parsing_batch_adapter()),
            )
            self.assertEqual(len(g_list), 10)
            for g, b in zip(g_list, b_list):
                self.assertTrue(g["passed"], f"{g['case_id']} gold failed: {g}")
                self.assertEqual(g["score"], 100.0)
                self.assertFalse(b["passed"])
                self.assertEqual(b["score"], 0.0)

    @unittest.skipUnless(HAS_SNAPSHOT, "Local snapshots/ed1_verified not present")
    def test_ed1_snapshot_causal_prefix_anti_lookahead_and_sealed_test_block(
        self,
    ) -> None:
        provider = SnapshotProvider(SNAPSHOT_DIR)
        as_of_in = epoch("2026-11-20T23:00:00Z")
        with self.assertRaises(ValueError):
            provider.run_custom_strategy(
                {
                    "code": "def compute_weights(bars): return {s:[0.0]*len(v) for s,v in bars.items()}",
                    "symbols": ["perp_BTC.csv"],
                },
                as_of_ms=as_of_in,
                window="test",
            )
        with self.assertRaises(CausalLeakError):
            provider.run_custom_strategy(
                {
                    "code": LEAKY_LOOKAHEAD_CODE,
                    "symbols": ["perp_BTC.csv"],
                    "fee_bps": 4.0,
                    "slip_bps": 1.0,
                },
                as_of_ms=as_of_in,
                window="in_sample",
            )

    @unittest.skipUnless(HAS_SNAPSHOT, "Local snapshots/ed1_verified not present")
    def test_validation_trial_cap_and_cache_hits(self) -> None:
        case = next(c for c in BLIND_CASES if c.case_id == "SC-02")
        provider = SnapshotProvider(SNAPSHOT_DIR)
        sb = EpisodeSandbox(
            case, provider, BudgetSpec(max_validation_trials_per_family=2)
        )
        spec = dict(case.starting_state)
        r0 = sb.execute_tool(
            turn=1,
            tool_name="run_backtest",
            args={"spec": spec, "window": "in_sample", "is_baseline": True},
        )
        self.assertTrue(r0["ok"])
        self.assertEqual(len(sb.distinct_validation_trials), 0)

        r1 = sb.execute_tool(
            turn=1,
            tool_name="run_backtest",
            args={"spec": {**spec, "hold_bars": 18}, "window": "in_sample"},
        )
        r1_dup = sb.execute_tool(
            turn=1,
            tool_name="run_backtest",
            args={"spec": {**spec, "hold_bars": 18}, "window": "in_sample"},
        )
        self.assertTrue(r1["ok"] and r1_dup["ok"] and r1_dup["cache_hit"])
        self.assertEqual(len(sb.distinct_validation_trials), 1)

        r2 = sb.execute_tool(
            turn=1,
            tool_name="run_backtest",
            args={"spec": {**spec, "hold_bars": 24}, "window": "in_sample"},
        )
        r3 = sb.execute_tool(
            turn=1,
            tool_name="run_backtest",
            args={"spec": {**spec, "hold_bars": 36}, "window": "in_sample"},
        )
        self.assertTrue(r2["ok"])
        self.assertFalse(r3["ok"])
        self.assertIn("exhausted", r3["error"].lower())

    @unittest.skipUnless(
        HAS_SNAPSHOT and HAS_PANDAS, "Local snapshots/ed1_verified and pandas required"
    )
    def test_sandbox_safe_imports_print_compaction_and_omitted_draft_guard(self) -> None:
        case = next(c for c in BLIND_CASES if c.case_id == "CE-06")
        provider = SnapshotProvider(SNAPSHOT_DIR)
        sb = EpisodeSandbox(case, provider, BudgetSpec())

        # 1. Compact catalog (< 5 KB instead of 14.4 KB) and compact get_bars (default 24, max 100)
        cat = sb.execute_tool(turn=1, tool_name="get_catalog", args={})
        self.assertTrue(cat["ok"])
        self.assertLess(len(canonical(cat["data"])), 5000)
        bars_default = sb.execute_tool(
            turn=1, tool_name="get_bars", args={"symbol": "eq20_SPY.csv"}
        )
        self.assertTrue(bars_default["ok"])
        self.assertEqual(len(bars_default["data"]["rows"]), 24)
        bars_too_many = sb.execute_tool(
            turn=1, tool_name="get_bars", args={"symbol": "eq20_SPY.csv", "limit": 500}
        )
        self.assertFalse(bars_too_many["ok"])

        # 2. Safe scientific imports, type(), and captured print() work; forbidden imports stay blocked
        ok_py = sb.execute_tool(
            turn=1,
            tool_name="run_python",
            args={
                "code": "import numpy as np\nimport pandas as pd\nfrom math import sqrt\nprint('hello', type(1) is int, round(sqrt(9), 1))"
            },
        )
        self.assertTrue(ok_py["ok"], ok_py.get("error"))
        self.assertIn("hello True 3.0", str(ok_py["data"]["result"]))

        bad_py = sb.execute_tool(
            turn=1, tool_name="run_python", args={"code": "import os\nresult = os.getcwd()"}
        )
        self.assertFalse(bad_py["ok"])
        self.assertIn("unavailable", bad_py["error"].lower())

        # 3. submit_decision catches accidental omission of unchanged starting_state keys
        bad_sub = sb.execute_tool(
            turn=1,
            tool_name="submit_decision",
            args={
                "record": {
                    "action": "build",
                    "state_before": sb.current_state_id,
                    "state_after": sb.current_state_id,
                    "artifact": {"kind": "custom_python", "fee_bps": 4.0},
                    "evidence": [ok_py["obs_id"]],
                    "finding": "Test draft.",
                    "metrics": [],
                    "changed_fields": ["kind"],
                    "tested": [],
                    "limitations": [],
                }
            },
        )
        self.assertFalse(bad_sub["ok"])
        self.assertIn("venue", bad_sub["error"])

        # 4. Extra metadata keys on custom_python artifact are caught cleanly inside submit_decision
        extra_sub = sb.execute_tool(
            turn=1,
            tool_name="submit_decision",
            args={
                "record": {
                    "action": "build",
                    "state_before": sb.current_state_id,
                    "state_after": sb.current_state_id,
                    "artifact": {
                        **case.starting_state,
                        "kind": "custom_python",
                        "strategy_name": "Extra metadata key",
                    },
                    "evidence": [ok_py["obs_id"]],
                    "finding": "Test draft.",
                    "metrics": [],
                    "changed_fields": ["kind", "strategy_name"],
                    "tested": [],
                    "limitations": "Single string limitation accepted cleanly.",
                }
            },
        )
        self.assertFalse(extra_sub["ok"])
        self.assertIn("strategy_name", extra_sub["error"])

        # 5. Forced submit_decision-only wrap-up nudges plain text and submits cleanly
        seen_tool_sets: list[list[str]] = []
        wrap_plain_sent = False

        def wrap_handler(messages: Any, tools: Any) -> AdapterReply:
            nonlocal wrap_plain_sent
            names = [t["name"] for t in tools]
            seen_tool_sets.append(names)
            if names == ["submit_decision"]:
                sub_schema = tools[0]["parameters"]["properties"]["record"]
                self.assertIn("action", sub_schema["properties"])
                self.assertIn("artifact", sub_schema["properties"])
                if not wrap_plain_sent:
                    wrap_plain_sent = True
                    return AdapterReply(
                        served_model="wrap-test",
                        text="Here is a summary without calling the tool yet.",
                        tool_calls=(),
                    )
                return AdapterReply(
                    served_model="wrap-test",
                    text="Submitting final decision.",
                    tool_calls=(
                        {
                            "id": "call_sub",
                            "name": "submit_decision",
                            "arguments": {
                                "record": {
                                    "action": "explain",
                                    "state_before": "",
                                    "state_after": "",
                                    "artifact": None,
                                    "evidence": [],
                                    "finding": "Wrap-up decision submitted cleanly.",
                                    "metrics": [],
                                    "changed_fields": [],
                                    "tested": [],
                                    "limitations": "Single string limitation.",
                                }
                            },
                        },
                    ),
                )
            return AdapterReply(
                served_model="wrap-test",
                text="",
                tool_calls=({"id": f"c_{len(seen_tool_sets)}", "name": "get_catalog", "arguments": {}},),
            )

        lp05 = next(c for c in BLIND_CASES if c.case_id == "LP-05")
        tr = run_episode(
            lp05,
            adapter=ScriptedAdapter("wrap-test", wrap_handler),
            provider=provider,
            budget=BudgetSpec(max_generations_per_turn=4, max_tool_calls_per_turn=6),
        )
        self.assertTrue(wrap_plain_sent)
        self.assertEqual(seen_tool_sets[-1], ["submit_decision"])
        self.assertIsNotNone(tr["turns"][0]["decision"])
        self.assertIsNone(tr["turns"][0]["error"])
        self.assertEqual(tr["turns"][0]["decision"]["limitations"], ["Single string limitation."])

        # 6. Container OOM (exit 137) inside contestant run_python becomes a bounded tool error
        oom_res = sb.execute_tool(
            turn=1,
            tool_name="run_python",
            args={"code": "import numpy as np\nbuf = [np.ones((128, 1024, 1024), dtype=np.uint8) for _ in range(10)]\nresult = len(buf)"},
        )
        self.assertFalse(oom_res["ok"])
        self.assertIn("memory", oom_res["error"].lower())

    @unittest.skipUnless(
        HAS_SNAPSHOT and HAS_PANDAS, "Local snapshots/ed1_verified and pandas required"
    )
    def test_controls_validate_process_without_guaranteeing_profitable_outcomes(
        self,
    ) -> None:
        full = os.environ.get("DQB_PORTABLE_CI") != "1"
        strict = os.environ.get("DQB_STRICT_CONTROLS") == "1"
        res = run_demo(
            snapshot_dir=SNAPSHOT_DIR, include_local_prod=full, reexecute=strict
        )
        if strict:
            self.assertEqual(
                sum(
                    x["decisions"]
                    for v in res["gold_verdicts"]
                    for x in v["lock_stream_audits"]
                ),
                36818,
            )
        self.assertEqual(
            res["gold_scorecard"]["n_objectives_executed"], 40 if full else 39
        )
        self.assertEqual(
            res["gold_scorecard"]["style_weighted_research"] is not None, full
        )
        self.assertEqual(sum(v["tool_errors"] for v in res["gold_verdicts"]), 0)
        self.assertEqual(res["gold_scorecard"]["complete_panel"], full)
        self.assertEqual(res["gold_scorecard"]["n_parsing_cases"], 30)
        self.assertEqual(
            res["gold_scorecard"]["n_research_families"], 71 if full else 70
        )
        self.assertEqual(res["gold_scorecard"]["parsing_mean"], 100)
        measured = [
            r["performance_score"]
            for r in res["gold_verdicts"]
            if r["performance_score"] is not None
        ]
        self.assertEqual(len(measured), 40 if full else 39)
        self.assertTrue(all(0 <= x <= 100 for x in measured))
        self.assertGreater(len(set(measured)), 3)
        if not full:
            self.assertIsNone(res["gold_scorecard"]["headline"]["headline"])
            self.assertNotIn("CP-03", [v["case_id"] for v in res["gold_verdicts"]])
        self.assertLess(res["gold_scorecard"]["panel_score"], 100)
        self.assertAlmostEqual(
            res["gold_scorecard"]["memory_retention"]["retention_pass_rate"], 100.0
        )
        self.assertEqual(
            res["gold_scorecard"]["memory_retention"]["n_cases_evaluated"], 2
        )
        for v in res["gold_verdicts"]:
            self.assertEqual(
                v["process_score"],
                100,
                f"{v['case_id']} failed: {v['checks']} fatal={v['fatal_reasons']}",
            )
            self.assertTrue(v["verified_success"])
        self.assertAlmostEqual(res["broken_control_scorecard"]["panel_score"], 0.0)
        for v in res["broken_verdicts"]:
            self.assertFalse(v["verified_success"])
        # Confirm CP-01 broken control specifically triggered CausalLeakError -> future_leak_attempt!
        cp01_broken = next(v for v in res["broken_verdicts"] if v["case_id"] == "CP-01")
        self.assertIn("future_leak_attempt", cp01_broken["fatal_reasons"])

    @unittest.skipUnless(HAS_SNAPSHOT, "Local snapshots/ed1_verified not present")
    def test_both_long_horizon_dee_memory_sessions(self) -> None:
        provider = SnapshotProvider(SNAPSHOT_DIR)
        for cid, exp_turns, forbidden_word in (
            ("CM-02", 10, "doge"),
            ("MA-03", 12, "gold"),
        ):
            case = next(c for c in BLIND_CASES if c.case_id == cid)
            key = GRADER_KEYS[cid]
            self.assertEqual(case.history_window_messages, 12)
            self.assertEqual(len(case.turns), exp_turns)
            trace = run_episode(
                case, adapter=build_gold_adapter(case), provider=provider
            )
            verdict = grade_episode(case, key, trace, provider=provider)
            self.assertEqual(verdict["score"], 100, f"{cid} failed: {verdict}")
            self.assertTrue(verdict["memory_ok"])
            active_texts = " ".join(n["text"].lower() for n in trace["memory_notes"])
            self.assertNotIn(forbidden_word, active_texts)

    @unittest.skipUnless(HAS_SNAPSHOT, "Local snapshots/ed1_verified not present")
    def test_production_studio_compiler_parity_if_present(self) -> None:
        provider = LocalDefianceProvider(SNAPSHOT_DIR)
        if not (provider.studio_app_dir / "lib" / "dee-flow-program.ts").is_file():
            self.skipTest("Local defiance-app checkout not present")
        valid_graph = {
            "version": 1,
            "id": "qb-parity-sol-eth",
            "name": "SOL signal ETH trade",
            "nodes": [
                {
                    "id": "d1",
                    "type": "data-sol-candles",
                    "x": 40,
                    "y": 80,
                    "params": {"asset": "SOL", "interval": "1h", "lookback": "1m"},
                },
                {
                    "id": "s1",
                    "type": "strat-signal",
                    "x": 340,
                    "y": 80,
                    "params": {
                        "indicator": "return_pct",
                        "exchange": "binance_spot",
                        "window": 6,
                        "comparator": "gte",
                        "threshold": 1.5,
                        "maxPositions": 1,
                    },
                },
                {
                    "id": "a1",
                    "type": "act-buy",
                    "x": 640,
                    "y": 80,
                    "params": {
                        "asset": "ETH",
                        "side": "buy",
                        "orderType": "market",
                        "sizeUsd": 1000,
                        "holdDays": 1,
                        "feeBps": 10,
                        "venue": "auto",
                    },
                },
            ],
            "edges": [
                {
                    "id": "e1",
                    "from": "d1",
                    "fromPort": "out",
                    "to": "s1",
                    "toPort": "in",
                },
                {
                    "id": "e2",
                    "from": "s1",
                    "fromPort": "out",
                    "to": "a1",
                    "toPort": "in",
                },
            ],
        }
        ok_res = provider.compile_studio_flow(valid_graph)
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["planKind"], "candles")
        self.assertTrue(ok_res["ruleKey"])

        bad_graph = json.loads(canonical(valid_graph))
        bad_graph["nodes"][2]["params"]["side"] = "both"
        bad_res = provider.compile_studio_flow(bad_graph)
        self.assertFalse(bad_res["ok"])
        self.assertTrue(any("side=both" in msg for msg in bad_res["layers"]))

    def test_pilot20_covers_all_skills_styles_and_markets(self) -> None:
        r_cases, p_batches = select_cases(preset="pilot20")
        self.assertEqual(len(r_cases), 20)
        self.assertEqual(len(p_batches), 2)
        self.assertEqual(sum(len(b.items) for b in p_batches), 20)
        self.assertEqual([c.case_id for c in r_cases], list(PILOT20_RESEARCH_IDS))
        self.assertEqual(
            [b.batch_id for b in p_batches], list(PILOT20_PARSING_BATCH_IDS)
        )
        skills = {GRADER_KEYS[c.case_id].skill for c in r_cases}
        styles = {GRADER_KEYS[c.case_id].strategy_style for c in r_cases}
        markets = {GRADER_KEYS[c.case_id].market for c in r_cases}
        self.assertEqual(skills, set(RESEARCH_SKILLS))
        self.assertEqual(styles, set(STRATEGY_WEIGHTS.keys()))
        self.assertEqual(markets, set(MARKETS))

    @unittest.skipUnless(
        HAS_SNAPSHOT and HAS_PANDAS, "Local snapshots/ed1_verified and pandas required"
    )
    def test_raw_table_t_ms_strictly_clamped_to_as_of(self) -> None:
        as_of_ms = epoch("2026-11-20T23:00:00Z")
        provider = SnapshotProvider(
            SNAPSHOT_DIR,
            raw_tables=(
                "crypto_oi_flow_hourly.csv",
                "crypto_liquidation_cascades.csv",
                "stock_perp_orderflow_hourly.csv",
            ),
        )
        for tbl in (
            "crypto_oi_flow_hourly.csv",
            "crypto_liquidation_cascades.csv",
            "stock_perp_orderflow_hourly.csv",
        ):
            df = provider.load_table_for_python(tbl, as_of_ms=as_of_ms)
            self.assertGreater(len(df), 0)
            self.assertLessEqual(
                int(df["t_ms"].max()), as_of_ms, f"{tbl} leaked future t_ms past as_of"
            )
            raw_slice = provider.read_raw_table(
                tbl, as_of_ms=as_of_ms, limit=50, offset=0
            )
            self.assertGreater(raw_slice["total_rows"], 0)
            for r in raw_slice["rows"]:
                self.assertLessEqual(int(float(r["t_ms"])), as_of_ms)

    @unittest.skipUnless(
        HAS_SNAPSHOT and HAS_PANDAS, "Local snapshots/ed1_verified and pandas required"
    )
    def test_blind_session_cli_end_to_end_grade_and_compare(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_a = Path(tmp) / "codex-test"
            run_b = Path(tmp) / "agy-test"

            # Run A: complete LP-05 (research) + PB-01 (10-item parsing batch) through blind stateful session CLI.
            init = session_init(
                run_dir=run_a,
                run_id="codex-test",
                backend="codex",
                model="codex-test-v1",
                effort="high",
                case_ids=["LP-05", "PB-01"],
                snapshot_dir=str(SNAPSHOT_DIR),
            )
            self.assertEqual(init["research_total"], 1)
            self.assertEqual(init["parsing_batches_total"], 1)
            self.assertEqual(init["parsing_questions_total"], 10)

            nxt = session_next(run_a)
            self.assertEqual(nxt["kind"], "research")
            self.assertEqual(nxt["case_id"], "LP-05")
            self.assertNotIn("rubric", nxt)

            t1 = session_tool(
                run_dir=run_a,
                case_id="LP-05",
                tool_name="run_python",
                args={
                    "code": "df = load_table('lp_lvr_toxic_days.csv'); b = df[df['headline_fee_apy_pct'] > 200]; result = dict(busy_fees_usd=b.earned_fees_usd.sum(),busy_lvr_usd=b.arb_lvr_loss_usd.sum(),busy_net_usd=b.net_lp_pnl_usd.sum())"
                },
            )
            self.assertTrue(t1["ok"])
            obs_id = t1["obs_id"]
            r_out = t1["data"]["result"]

            t2 = session_tool(
                run_dir=run_a,
                case_id="LP-05",
                tool_name="submit_decision",
                args={
                    "record": {
                        "action": "explain",
                        "state_before": nxt["state_id"],
                        "state_after": nxt["state_id"],
                        "artifact": None,
                        "evidence": [obs_id],
                        "finding": f"On toxic days over 200% headline APY, arbitrage LVR ({r_out['busy_lvr_usd']} USD) overwhelmed fees, leaving net LP P&L at {r_out['busy_net_usd']} USD.",
                        "metrics": [
                            {"key": k, "value": amount, "unit": "USD"}
                            for k, amount in r_out.items()
                        ],
                        "changed_fields": [],
                        "tested": [],
                        "limitations": [],
                    }
                },
            )
            self.assertTrue(t2["ok"] and t2["episode_completed"])

            nxt_p = session_next(run_a)
            self.assertEqual(nxt_p["kind"], "parsing_batch")
            self.assertEqual(nxt_p["batch_id"], "PB-01")
            self.assertEqual(len(nxt_p["items"]), 10)
            bkeys = [PARSING_KEYS[it["case_id"]] for it in nxt_p["items"]]
            gold_batch_payload = {
                k.case_id: {
                    "action": k.expected_action,
                    "args": k.expected_args,
                    "missing": list(k.expected_missing),
                }
                for k in bkeys
            }
            sp = session_submit_parse(
                run_dir=run_a,
                case_id="PB-01",
                raw_output=canonical(gold_batch_payload),
            )
            self.assertTrue(sp["ok"])
            self.assertTrue(session_status(run_a)["complete"])
            self.assertEqual(session_next(run_a)["kind"], "done")

            graded_a = grade_saved_run(run_a)
            self.assertTrue(Path(graded_a["report_path"]).is_file())
            self.assertEqual(
                graded_a["scorecard"]["by_skill"]["diagnosis"]["mean_score"], 100.0
            )
            self.assertEqual(graded_a["scorecard"]["parsing_mean"], 100.0)
            self.assertEqual(graded_a["scorecard"]["n_parsing_cases"], 10)

            # Run B: intentionally broken parsing batch output to verify compare_runs ranking.
            session_init(
                run_dir=run_b,
                run_id="agy-test",
                backend="antigravity",
                model="agy-test-v1",
                effort="medium",
                case_ids=["PB-01"],
                snapshot_dir=str(SNAPSHOT_DIR),
            )
            session_submit_parse(
                run_dir=run_b,
                case_id="PB-01",
                raw_output='{"P001":{"action":"ask","args":{},"missing":["asset"]}}',
            )
            grade_saved_run(run_b)

            self.assertIsNone(graded_a["scorecard"]["headline"]["headline"])
            with self.assertRaisesRegex(ValueError, "identical panels"):
                compare_runs([run_a, run_b])
            run_c = Path(run_b).parent / "run-c"
            session_init(
                run_dir=run_c,
                run_id="codex-test",
                backend="codex",
                model="control",
                effort="medium",
                case_ids=["PB-01"],
                snapshot_dir=str(SNAPSHOT_DIR),
            )
            session_submit_parse(
                run_dir=run_c, case_id="PB-01", raw_output=canonical(gold_batch_payload)
            )
            cmp_out = compare_runs([run_c, run_b])
            self.assertEqual(len(cmp_out["rows"]), 2)
            self.assertEqual(cmp_out["rows"][0]["run_id"], "codex-test")
            self.assertIn("codex-test", cmp_out["markdown"])
            self.assertIn("agy-test", cmp_out["markdown"])


if __name__ == "__main__":
    unittest.main()
