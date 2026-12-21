"""Offline verification suite for the 15% Long-Term Picking next-edition benchmark track.

Verifies frozen archive integrity, anonymization, counterfactual future-mutation invariance
across all four markets, positive vs broken 56-call controls inside Docker, event settlement
and executable-bid accounting, and fail-closed missing-market weight preservation.
"""

from __future__ import annotations

import ast
import copy
import json
import tempfile
import unittest
from pathlib import Path

from defiance_quant_bench.cli import main as cli_main
from defiance_quant_bench.common import canonical, epoch, fingerprint
from defiance_quant_bench.isolation import run_screener
from defiance_quant_bench.provenance import atomic
from defiance_quant_bench.reporting import compare_next_edition
from defiance_quant_bench.session import session_init, session_submit_parse
from defiance_quant_bench.picking import (
    BrokenPickingAdapter,
    DEFAULT_PICKING_SNAPSHOT,
    MARKET_CONFIG,
    PICKING_MARKETS,
    POSITIVE_EVENTS_SCREENER_V2,
    POSITIVE_OHLCV_SCREENER_V2,
    PositivePickingAdapter,
    TOTAL_CALLS_BUDGET,
    build_round_view,
    run_picking_benchmark,
    summarize_shortlist_for_picker,
    verify_picking_dataset,
)
from defiance_quant_bench.picking_grader import (
    aggregate_picking_scorecard,
    asset_round_return,
    grade_picking_run,
    kalshi_fee,
)
from defiance_quant_bench.weights import (
    NEXT_EDITION_EDITING_IDS,
    NEXT_EDITION_MEMORY_IDS,
    NEXT_EDITION_OPTIMIZE_IDS,
    NEXT_EDITION_SKILL_WEIGHTS,
    PICKING_MARKET_WEIGHTS,
    combine_next_edition_headline,
    next_edition_skill_for_case,
    summarize_next_edition_groups,
    validate_weights,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAP_DIR = REPO_ROOT / DEFAULT_PICKING_SNAPSHOT
HAS_PICKING_SNAP = (SNAP_DIR / "manifest.json").is_file()


class LongTermPickingUnitTests(unittest.TestCase):
    def test_runtime_modules_never_import_private_grader(self) -> None:
        for rel in ("defiance_quant_bench/picking.py", "defiance_quant_bench/picking_grader.py"):
            path = REPO_ROOT / rel
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("private_grader"))
                elif isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith("private_grader"))

    def test_weights_and_budget_invariants(self) -> None:
        self.assertEqual(TOTAL_CALLS_BUDGET, 56)
        w7 = validate_weights(NEXT_EDITION_SKILL_WEIGHTS, list(NEXT_EDITION_SKILL_WEIGHTS))
        self.assertEqual(w7["build"], 50.0)
        self.assertEqual(w7["optimize"], 25.0)
        self.assertEqual(w7["long_term_picking"], 15.0)
        self.assertEqual(w7["diagnosis_grounding"], 2.5)
        self.assertEqual(w7["editing"], 2.5)
        self.assertEqual(w7["parsing"], 2.5)
        self.assertEqual(w7["memory"], 2.5)
        mw = validate_weights(PICKING_MARKET_WEIGHTS, list(PICKING_MARKETS))
        self.assertEqual(mw, {"stocks": 50.0, "crypto": 25.0, "commodities": 12.5, "events": 12.5})
        # Verify disjointness and exact partition of all 71 research families
        self.assertFalse(NEXT_EDITION_OPTIMIZE_IDS & NEXT_EDITION_EDITING_IDS)
        self.assertFalse(NEXT_EDITION_OPTIMIZE_IDS & NEXT_EDITION_MEMORY_IDS)
        self.assertFalse(NEXT_EDITION_EDITING_IDS & NEXT_EDITION_MEMORY_IDS)
        from private_grader import GRADER_KEYS

        counts: dict[str, int] = {}
        for cid, gk in GRADER_KEYS.items():
            ne = next_edition_skill_for_case(cid, gk.skill)
            counts[ne] = counts.get(ne, 0) + 1
        self.assertEqual(
            counts,
            {"build": 40, "optimize": 9, "editing": 7, "diagnosis_grounding": 13, "memory": 2},
        )

    def test_missing_market_never_redistributes_weights(self) -> None:
        full_verdicts = {
            m: {
                "complete": True,
                "n_rounds": 12,
                "valid_rounds": 12,
                "market_score": 60.0 + idx * 5.0,
                "mean_percentile": 60.0,
                "hit_rate_pct": 58.33,
                "final_picks_return_pct": 12.0,
                "final_picks_max_dd_pct": 5.0,
                "mechanical_screener_return_pct": 10.0,
                "benchmark_mean_return_pct": 8.0,
                "incremental_value_compounded_pct": 2.0,
            }
            for idx, m in enumerate(PICKING_MARKETS)
        }
        full = aggregate_picking_scorecard(full_verdicts)
        self.assertTrue(full["complete"])
        self.assertIsNotNone(full["overall_score"])
        expected_full = (50.0 * 60.0 + 25.0 * 65.0 + 12.5 * 70.0 + 12.5 * 75.0) / 100.0
        self.assertAlmostEqual(full["overall_score"], expected_full, places=4)

        for drop in PICKING_MARKETS:
            partial = aggregate_picking_scorecard({k: v for k, v in full_verdicts.items() if k != drop})
            self.assertFalse(partial["complete"])
            self.assertIsNone(partial["overall_score"])
            self.assertEqual(partial["missing_markets"], [drop])

        # Verify 7-skill headline combiner buckets raw verdicts and fails closed when incomplete
        ed1_complete = {
            "complete_panel": True,
            "headline": {
                "by_skill_used": {
                    "build": 80.0,
                    "iteration": 70.0,
                    "diagnosis": 90.0,
                    "parsing": 85.0,
                    "grounding": 75.0,
                }
            },
        }
        sample_verdicts = [
            {"case_id": "CP-01", "skill": "build", "score": 80.0},
            {"case_id": "CP-03", "skill": "iteration", "score": 70.0},
            {"case_id": "LP-03", "skill": "build", "score": 70.0},
            {"case_id": "SP-10", "skill": "iteration", "score": 90.0},
            {"case_id": "CM-02", "skill": "iteration", "score": 60.0},
            {"case_id": "CP-07", "skill": "diagnosis", "score": 88.0},
            {"case_id": "MA-01", "skill": "grounding", "score": 88.0},
        ]
        comb = combine_next_edition_headline(
            ed1_complete, full, research_verdicts=sample_verdicts
        )
        self.assertTrue(comb["complete"])
        expected_hl = (
            50 * 80
            + 25 * 70
            + 15 * expected_full
            + 2.5 * 88
            + 2.5 * 90
            + 2.5 * 85
            + 2.5 * 60
        ) / 100.0
        self.assertAlmostEqual(comb["headline"], round(expected_hl, 4), places=4)

        comb_incomplete = combine_next_edition_headline(
            ed1_complete,
            aggregate_picking_scorecard({k: v for k, v in full_verdicts.items() if k != "events"}),
            research_verdicts=sample_verdicts,
        )
        self.assertFalse(comb_incomplete["complete"])
        self.assertIsNone(comb_incomplete["headline"])

    def test_event_settlement_and_executable_bid_accounting(self) -> None:
        cut = epoch("2026-06-15T00:00:00Z")
        ex = epoch("2026-07-15T00:00:00Z")
        rnd = {"round_id": "eval_07", "cutoff_utc": "2026-06-15T00:00:00Z", "exit_utc": "2026-07-15T00:00:00Z"}
        mdata = {
            "market": "events",
            "series": {
                "EARLY_YES": {
                    "resolved": True,
                    "settled_ms": cut + 10 * 86_400_000,
                    "outcome": 1,
                    "bars": [[cut - 86_400_000, 0.38, 0.40, 100, 500], [cut + 3_600_000, 0.39, 0.40, 100, 500]],
                },
                "EARLY_NO": {
                    "resolved": True,
                    "settled_ms": cut + 5 * 86_400_000,
                    "outcome": 0,
                    "bars": [[cut - 86_400_000, 0.48, 0.50, 100, 500], [cut + 3_600_000, 0.49, 0.50, 100, 500]],
                },
                "OPEN_BID": {
                    "resolved": False,
                    "settled_ms": 0,
                    "outcome": None,
                    "bars": [
                        [cut + 3_600_000, 0.48, 0.50, 100, 500],
                        [ex + 3_600_000, 0.60, 0.63, 100, 500],
                    ],
                },
                "NO_EXIT_BID": {
                    "resolved": False,
                    "settled_ms": 0,
                    "outcome": None,
                    "bars": [[cut + 3_600_000, 0.48, 0.50, 100, 500]],
                },
            },
        }
        yes_r = asset_round_return(mdata, rnd, "EARLY_YES")
        self.assertEqual(yes_r["exit_kind"], "settled_yes")
        self.assertAlmostEqual(yes_r["net_return"], 1.0 / (0.40 + kalshi_fee(0.40)) - 1.0, places=6)

        no_r = asset_round_return(mdata, rnd, "EARLY_NO")
        self.assertEqual(no_r["exit_kind"], "settled_no")
        self.assertAlmostEqual(no_r["net_return"], -1.0, places=6)

        open_r = asset_round_return(mdata, rnd, "OPEN_BID")
        self.assertEqual(open_r["exit_kind"], "executable_bid")
        expected_open = (0.60 - kalshi_fee(0.60)) / (0.50 + kalshi_fee(0.50)) - 1.0
        self.assertAlmostEqual(open_r["net_return"], expected_open, places=6)

        miss_r = asset_round_return(mdata, rnd, "NO_EXIT_BID")
        self.assertEqual(miss_r["exit_kind"], "no_executable_bid")
        self.assertAlmostEqual(miss_r["net_return"], -1.0, places=6)

    def test_next_edition_group_reconciliation_and_3table_leaderboard(self) -> None:
        from private_grader import GRADER_KEYS, PARSING_KEYS

        # 1. Verify exact 95-point partition reconciliation on a complete 71-family + 4-market panel
        research_verdicts = []
        for idx, (cid, gk) in enumerate(sorted(GRADER_KEYS.items())):
            score = 55.0 + ((idx * 7) % 41)
            research_verdicts.append(
                {
                    "case_id": cid,
                    "skill": gk.skill,
                    "strategy_style": gk.strategy_style,
                    "market": gk.market,
                    "score": score,
                }
            )
        pick_verdicts = {
            m: {
                "complete": True,
                "n_rounds": 12,
                "valid_rounds": 12,
                "market_score": 60.0 + idx * 4.0,
                "mean_percentile": 60.0,
                "hit_rate_pct": 58.33,
                "final_picks_return_pct": 12.0,
                "final_picks_max_dd_pct": 5.0,
                "mechanical_screener_return_pct": 10.0,
                "benchmark_mean_return_pct": 8.0,
                "incremental_value_compounded_pct": 2.0,
            }
            for idx, m in enumerate(PICKING_MARKETS)
        }
        pick_card = aggregate_picking_scorecard(pick_verdicts)
        ed1_card = {
            "complete_panel": True,
            "headline": {"by_skill_used": {"parsing": 92.0}},
        }
        comb = combine_next_edition_headline(
            ed1_card, pick_card, research_verdicts=research_verdicts
        )
        self.assertTrue(comb["complete"])
        groups = summarize_next_edition_groups(research_verdicts, pick_card)

        sg = groups["by_strategy_group"]
        mg = groups["by_market_group"]
        self.assertAlmostEqual(sum(v["weight_pct"] for v in sg.values()), 97.5, places=3)
        self.assertAlmostEqual(sum(v["weight_pct"] for v in mg.values()), 97.5, places=3)

        sg_reconciled = (
            sum(v["weight_pct"] * v["score"] for v in sg.values()) + 2.5 * 92.0
        ) / 100.0
        mg_reconciled = (
            sum(v["weight_pct"] * v["score"] for v in mg.values()) + 2.5 * 92.0
        ) / 100.0
        self.assertAlmostEqual(sg_reconciled, comb["headline"], places=3)
        self.assertAlmostEqual(mg_reconciled, comb["headline"], places=3)

        # 2. Verify compare_next_edition + CLI --next-edition emits clean 3-table Markdown
        with tempfile.TemporaryDirectory(prefix="dqb-ne-cmp-") as td:
            from cases.blind import BLIND_PARSING_BATCHES

            root = Path(td)
            pb01 = next(b for b in BLIND_PARSING_BATCHES if b.batch_id == "PB-01")
            gold_pb01 = {
                it.case_id: {
                    "action": PARSING_KEYS[it.case_id].expected_action,
                    "args": dict(PARSING_KEYS[it.case_id].expected_args),
                    "missing": list(PARSING_KEYS[it.case_id].expected_missing),
                }
                for it in pb01.items
            }
            ed1_a = root / "ed1-a"
            ed1_b = root / "ed1-b"
            pick_a = root / "pick-a"
            pick_b = root / "pick-b"
            for rdir, rid, model, effort, payload in (
                (ed1_a, "run-a", "model-alpha", "high", canonical(gold_pb01)),
                (
                    ed1_b,
                    "run-b",
                    "model-beta",
                    "medium",
                    '{"P001":{"action":"ask","args":{},"missing":["asset"]}}',
                ),
            ):
                session_init(
                    run_dir=rdir,
                    run_id=rid,
                    backend="codex",
                    model=model,
                    effort=effort,
                    case_ids=["PB-01"],
                    snapshot_dir="snapshots/ed1_verified",
                )
                session_submit_parse(run_dir=rdir, case_id="PB-01", raw_output=payload)

            for pdir, model, effort, offset in (
                (pick_a, "model-alpha", "high", 10.0),
                (pick_b, "model-beta", "medium", 0.0),
            ):
                pdir.mkdir(parents=True, exist_ok=True)
                pman = {
                    "protocol": "picking-v1",
                    "mode": "retrospective",
                    "model": model,
                    "effort": effort,
                    "provider": "offline-control",
                    "markets": list(PICKING_MARKETS),
                    "dataset_manifest_sha256": "abc123",
                    "api_config": None,
                }
                atomic(pdir / "picking_manifest.json", pman)
                pv = {
                    m: {
                        "complete": True,
                        "n_rounds": 12,
                        "valid_rounds": 12,
                        "market_score": 55.0 + offset + idx * 2.0,
                        "mean_percentile": 55.0 + offset,
                        "hit_rate_pct": 58.33,
                        "final_picks_return_pct": 10.0,
                        "final_picks_max_dd_pct": 5.0,
                        "mechanical_screener_return_pct": 8.0,
                        "benchmark_mean_return_pct": 6.0,
                        "incremental_value_compounded_pct": 2.0,
                    }
                    for idx, m in enumerate(PICKING_MARKETS)
                }
                atomic(pdir / "picking_scorecard.json", aggregate_picking_scorecard(pv))

            out_md = root / "leaderboard.md"
            out_json = root / "leaderboard.json"
            rc = cli_main(
                [
                    "compare",
                    "--next-edition",
                    f"{ed1_b}:{pick_b}",
                    f"{ed1_a}:{pick_a}",
                    "--out",
                    str(out_md),
                    "--out-json",
                    str(out_json),
                ]
            )
            self.assertEqual(rc, 0)
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            charts = payload["charts"]
            self.assertEqual(charts["schema"], "quant-bench-charts-v1")
            self.assertEqual(charts["overall"][0]["label"], "model-alpha (high)")
            self.assertIn("crypto", charts["by_market_skill"]["model-alpha (high)"])
            self.assertIn("prediction_markets", charts["by_market_skill"]["model-alpha (high)"])
            self.assertIn("model-alpha (high)", charts["long_term_picking"])
            md = out_md.read_text(encoding="utf-8")
            self.assertIn("## Overall", md)
            self.assertIn("## By strategy", md)
            self.assertIn("## By market", md)
            self.assertIn(
                "| Model | Overall | Build (50%) | Optimize (25%) | Invest (15%) | Tool Use and Memory (5%) | Instruction Following (5%) | Cost |",
                md,
            )
            self.assertIn(
                "| Model | Overall | CVD and flow | Simple TA | HFT and latency | Market making | Arb and hedge | Long-term |",
                md,
            )
            self.assertIn(
                "| Model | Overall | Prediction Markets | Stocks | Crypto | Forex | Multi-Asset |",
                md,
            )
            self.assertLess(md.index("model-alpha (high)"), md.index("model-beta (medium)"))
            self.assertIn("| model-alpha (high) | 71.50 | n/a | n/a | 66.75 | n/a | 100.00 |", md)
            self.assertIn("| model-beta (medium) | 48.64 | n/a | n/a | 56.75 | n/a | 0.00 |", md)
            for forbidden in ("·", "—", "–", "→"):
                self.assertNotIn(forbidden, md)
            for line in md.splitlines():
                if not line.startswith("| ---"):
                    self.assertNotIn(":", line)

            # Fail closed on mixed picking presence or mismatched mode
            with self.assertRaisesRegex(ValueError, "Long-Term Picking"):
                compare_next_edition([f"{ed1_a}:{pick_a}", str(ed1_b)])

            pman_bad = json.loads((pick_b / "picking_manifest.json").read_text(encoding="utf-8"))
            pman_bad["mode"] = "prospective"
            (pick_b / "picking_manifest.json").write_text(json.dumps(pman_bad), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "identical protocol"):
                compare_next_edition([f"{ed1_a}:{pick_a}", f"{ed1_b}:{pick_b}"])


@unittest.skipUnless(HAS_PICKING_SNAP, "requires frozen snapshots/picking-v1")
class LongTermPickingFrozenDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = verify_picking_dataset(SNAP_DIR)

    def test_frozen_4market_integrity_exclusions_and_coverage(self) -> None:
        ds = self.dataset
        self.assertEqual(len(ds["manifest"]["eval_cutoffs"]), 12)
        for m in PICKING_MARKETS:
            mdata = ds["markets"][m]
            self.assertEqual(len(mdata["eval_rounds"]), 12)
            self.assertGreaterEqual(len(mdata["dev_rounds"]), 1)
            for rnd in mdata["eval_rounds"]:
                self.assertGreater(len(rnd["eligible"]), MARKET_CONFIG[m]["pick_count"])

        # Crypto excludes stablecoins, gold tokens, wrapped duplicates, and Binance tokenized *B stocks
        crypto_syms = set(ds["markets"]["crypto"]["series"].keys())
        for forbidden in ("USDT", "USDC", "FDUSD", "PAXG", "XAUT", "WBTC", "WETH", "NVDAB", "TSLAB", "SOXLB", "AAPLB"):
            self.assertNotIn(forbidden, crypto_syms)

        # Commodities uses 16 distinct non-leveraged commodity funds (excluding COMT cliff)
        comm_syms = set(ds["markets"]["commodities"]["series"].keys())
        self.assertEqual(len(comm_syms), 16)
        self.assertNotIn("COMT", comm_syms)

    def test_anonymization_hides_dates_names_and_absolute_prices(self) -> None:
        for m in PICKING_MARKETS:
            mdata = self.dataset["markets"][m]
            u1, map1 = build_round_view(mdata, mdata["eval_rounds"][0])
            u2, map2 = build_round_view(mdata, mdata["eval_rounds"][1])
            blob = json.dumps(u1)
            self.assertNotIn("2025-", blob)
            self.assertNotIn("2026-", blob)
            if m != "events":
                # Check rebasing to 100.0 and zero real ticker leakage
                for a in u1["assets"][:10]:
                    self.assertEqual(a["bars"][0][0], 0)
                    self.assertAlmostEqual(a["bars"][0][4], 100.0, places=3)
                for sym in ("AAPL", "NVDA", "BTC", "ETH", "GLD", "USO"):
                    self.assertNotIn(f'"{sym}"', blob)
            # Shared assets receive different opaque asset_ids across rounds
            shared = set(map1.values()) & set(map2.values())
            inv1 = {v: k for k, v in map1.items()}
            inv2 = {v: k for k, v in map2.items()}
            different = sum(1 for sym in shared if inv1[sym] != inv2[sym])
            self.assertGreater(different, len(shared) * 0.5)

    def test_counterfactual_future_mutation_cannot_affect_past_picks(self) -> None:
        """Mutate ALL future bars and event outcomes after eval_06 cutoff; past views, screeners, and picks must stay identical."""
        for m in PICKING_MARKETS:
            orig_mdata = self.dataset["markets"][m]
            rnd = orig_mdata["eval_rounds"][5]  # eval_06 (mid-year)
            cut_ms = epoch(rnd["cutoff_utc"])

            mutated = copy.deepcopy(orig_mdata)
            mutated_bars = 0
            for sym, s in mutated["series"].items():
                if m == "events":
                    if int(s.get("settled_ms") or 0) > cut_ms and s.get("outcome") in (0, 1):
                        s["outcome"] = 1 - int(s["outcome"])
                    for row in s["bars"]:
                        if int(row[0]) > cut_ms:
                            row[1] = 0.01
                            row[2] = 0.99
                            mutated_bars += 1
                else:
                    for row in s["bars"]:
                        if int(row[0]) > cut_ms:
                            for j in (1, 2, 3, 4, 5):
                                row[j] = round(float(row[j]) * 10.0, 4)
                            mutated_bars += 1
            self.assertGreater(mutated_bars, 0, f"Expected future bars to mutate for {m}")

            u_orig, map_orig = build_round_view(orig_mdata, rnd)
            u_mut, map_mut = build_round_view(mutated, rnd)
            self.assertEqual(map_orig, map_mut)
            self.assertEqual(fingerprint(u_orig), fingerprint(u_mut))

            # Execute actual Docker screener on both and verify bit-for-bit identical output!
            code = POSITIVE_EVENTS_SCREENER_V2 if m == "events" else POSITIVE_OHLCV_SCREENER_V2
            s_orig = run_screener(code, u_orig, shortlist_max=MARKET_CONFIG[m]["shortlist_max"])
            s_mut = run_screener(code, u_mut, shortlist_max=MARKET_CONFIG[m]["shortlist_max"])
            self.assertEqual(s_orig, s_mut)

            # Verify identical shortlist summary fed to picker LLM
            self.assertEqual(
                summarize_shortlist_for_picker(u_orig, s_orig),
                summarize_shortlist_for_picker(u_mut, s_mut),
            )

    def test_positive_and_broken_56_call_controls_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dqb-pick-test-") as td:
            root = Path(td)

            # 1. Full 4-market 56-call positive control + resume idempotency
            pos_dir = root / "positive"
            pos_run = run_picking_benchmark(
                run_dir=pos_dir,
                adapter=PositivePickingAdapter(),
                snapshot_dir=SNAP_DIR,
            )
            self.assertEqual(pos_run["calls"], 56)
            self.assertFalse(pos_run["stopped_at_cost_cap"])
            self.assertEqual(pos_run["markets_completed"], list(PICKING_MARKETS))

            # Re-running resumes cleanly with 0 extra calls
            resumed = run_picking_benchmark(
                run_dir=pos_dir,
                adapter=PositivePickingAdapter(),
                snapshot_dir=SNAP_DIR,
            )
            self.assertEqual(resumed["calls"], 56)

            graded = grade_picking_run(pos_dir, snapshot_dir=SNAP_DIR)
            sc = graded["scorecard"]
            self.assertTrue(sc["complete"])
            self.assertEqual(sc["mode"], "retrospective")
            self.assertIsNotNone(sc["overall_score"])
            self.assertGreater(sc["overall_score"], 0.0)
            self.assertLessEqual(sc["overall_score"], 100.0)
            for m in PICKING_MARKETS:
                self.assertTrue(sc["by_market"][m]["complete"])
                self.assertEqual(sc["by_market"][m]["valid_rounds"], 12)
                self.assertIsNotNone(sc["by_market"][m]["incremental_value_compounded_pct"])
            report_text = Path(graded["report_path"]).read_text(encoding="utf-8")
            self.assertNotIn("·", report_text)
            self.assertNotIn("—", report_text)

            # 2. Broken controls must score exactly 0.0 (zero false passes)
            for mode in ("duplicate_picks", "unknown_asset", "wrong_count", "crashing_screener", "forbidden_import"):
                bdir = root / f"broken-{mode}"
                run_picking_benchmark(
                    run_dir=bdir,
                    adapter=BrokenPickingAdapter(mode=mode),
                    snapshot_dir=SNAP_DIR,
                    markets=("commodities", "events"),
                )
                bgr = grade_picking_run(bdir, snapshot_dir=SNAP_DIR)
                self.assertFalse(bgr["scorecard"]["complete"])
                self.assertIsNone(bgr["scorecard"]["overall_score"])
                for m in ("commodities", "events"):
                    self.assertEqual(bgr["markets"][m]["valid_rounds"], 0)
                    self.assertEqual(bgr["markets"][m]["market_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
