"""Falsification controls for accounting, evidence, causal clocks and incomplete panels."""

from __future__ import annotations

import copy
import unittest
from pathlib import Path

from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES
from defiance_quant_bench.common import fingerprint, HOUR
from defiance_quant_bench.custom_engine import _simulate, align, verify_visible_lock
from defiance_quant_bench.grader import (
    _state_field_matches,
    grade_episode,
    rescore,
    grade_parsing_batch,
)
from defiance_quant_bench.isolation import compute_weights, CausalLeakError
from defiance_quant_bench.ledger import candidate_matches, cited_evidence
from defiance_quant_bench.protocol import trace_digest
from defiance_quant_bench.runs import make_provider_for_case
from defiance_quant_bench.runner import ScriptedAdapter, run_episode
from private_grader import GRADER_KEYS, PARSING_KEYS, build_gold_adapter

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "snapshots" / "ed1_verified"
HAS = (SNAP / "manifest.json").exists()


class Accounting(unittest.TestCase):
    def simulate(
        self,
        w,
        rate=0.001,
        last=110,
        carry=0.0,
        first_tradable=True,
        last_tradable=True,
    ):
        bars = [
            {"open": 13.0},
            {"open": 100.0, "funding": carry, "trades": int(first_tradable)},
            {"open": float(last), "trades": int(last_tradable)},
        ]
        return _simulate({"a": bars}, {"a": [w, 0.0, 0.0]}, [0], rate, 1.0, 8760, 1.0)[
            0
        ]

    def test_no_same_bar_and_both_sides_pay_friction_and_funding(self):
        a = self.simulate(1, carry=0.0002)
        b = self.simulate(-1, carry=0.0002)
        self.assertEqual(a["final_equity"], 10977)
        self.assertEqual(b["final_equity"], 8981)
        for r in (a, b):
            self.assertEqual(r["turnover"], 2.1)
            self.assertEqual(r["fee_and_slip_usd"], 21.0)
            self.assertEqual(r["rebalance_events"], 2)
        self.assertEqual(a["funding_usd"], -b["funding_usd"])
        self.assertEqual(
            a["net_by_symbol_usd"]["a"] + b["net_by_symbol_usd"]["a"], -42.0
        )

    def test_flat_and_missing_and_exhausted_are_distinct(self):
        a = self.simulate(1, first_tradable=False)
        self.assertEqual(a["unfilled_targets"], 1)
        self.assertEqual(a["rebalance_events"], 0)
        self.assertEqual(a["final_equity"], 10000)
        b = self.simulate(1, last_tradable=False)
        self.assertEqual(b["rebalance_events"], 1)
        self.assertTrue(b["unliquidated"])
        self.assertFalse(self.simulate(0)["unliquidated"])
        c = self.simulate(-1, last=210.0)
        self.assertTrue(c["insolvent"])
        self.assertEqual(c["final_equity"], 0)
        self.assertEqual(c["max_drawdown_pct"], 100.0)

    def test_trade_clocks_and_funding_availability(self):
        rows = [
            dict(open=1.0, t=i * HOUR, posted_ms=i * HOUR, funding=0.0)
            for i in range(75)
        ]

        def run(rr):
            return align({"perp_X.csv": rr}, 0, 75 * HOUR, 8760)

        self.assertEqual(len(run(rows)[3]), 73)
        for broken in [
            rows[:10] + rows[11:],
            rows + [rows[-1]],
            rows[:-1] + [dict(rows[-1], funding=None)],
            [dict(rows[0], posted_ms=HOUR)] + rows[1:],
        ]:
            with self.assertRaises(ValueError):
                run(broken)

    def test_wrong_shape_does_not_pass(self):
        for bogus in (True, 1, " ", [], None):
            self.assertFalse(_state_field_matches(bogus, {"__match__": "non_empty"}))
        equiv = {"__match__": "set_eq", "values": ["BTC", "SOL"]}
        self.assertTrue(_state_field_matches(["SOL", "btc"], equiv))
        self.assertFalse(_state_field_matches(["SOL", "BTC", "SOL"], equiv))
        self.assertFalse(_state_field_matches([True], [1]))

    def test_untested_parameters_and_silent_additions(self):
        spec = dict(symbols=["X"], code="code", fee_bps=5, slip_bps=1, max_leverage=1)
        initial = dict(
            universe=["X"], venue="market", fee_bps=5, slip_bps=1, max_leverage=2
        )
        entry = dict(tool="run_custom_strategy", args=dict(spec=spec))
        payload = dict(spec, window="in_sample", net_exposure_cap=1)

        def passes(**change):
            state = {**initial, "kind": "custom_python", **spec, **change}
            return candidate_matches(
                "custom_strategy", {}, state, entry, payload, initial
            )

        self.assertTrue(passes())
        for edit in [
            dict(code="new"),
            dict(symbols=["X", "X"]),
            dict(venue="elsewhere"),
            dict(fee_bps=0),
            dict(slip_bps=0),
            dict(ignored_signal=True),
            dict(max_leverage=3),
            dict(max_leverage=True),
        ]:
            self.assertFalse(passes(**edit), edit)

    def test_evidence_from_a_later_turn_never_counts(self):
        cite = {"decision": {"evidence": ["x"]}, "turn": 1}
        tool = {"turn": 2, "ok": True, "tool": "get_catalog", "args": {}, "obs_id": "x"}
        good, tables, bad = cited_evidence({"turns": [cite], "tool_log": [tool]})
        self.assertEqual((good, tables, bad), ([], set(), ["x"]))

    def test_parsing_roster_incomplete_or_duplicate(self):
        batch = BLIND_PARSING_BATCHES[0]
        keys = [PARSING_KEYS[it.case_id] for it in batch.items]
        cid = keys[0].case_id
        for raw in ('{"' + cid + '":{},"' + cid + '":{}}', '{"extra":{}}', "{}"):
            results = grade_parsing_batch(
                keys,
                dict(
                    batch_id=batch.batch_id,
                    model="negative",
                    effort="default",
                    raw_output=raw,
                    case_ids=[k.case_id for k in keys],
                ),
            )
            self.assertEqual(len(results), 10)
            self.assertFalse(any(x["score"] for x in results))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            rescore([], [results[0], results[0]])
        with self.assertRaisesRegex(ValueError, "positive weight"):
            rescore(
                [],
                results,
                skill_weights=dict(
                    parsing=0, grounding=20, build=40, iteration=25, diagnosis=15
                ),
            )


@unittest.skipUnless(HAS, "requires research tools")
class GraderControls(unittest.TestCase):
    def test_one_intermediate_decision_cannot_read_the_next_bar(self):
        bars = {"a": [dict(t=i * HOUR, open=10.0 + i) for i in range(100)]}
        # All nine fast checks see the same answer. The full reconstruction
        # must also verify what the strategy would have done at bar 26 itself.
        code = (
            "def compute_weights(bars):\n"
            "    v=[0.0 for r in bars['a']]\n"
            "    if len(v)>27: v[26]=0.5\n"
            "    return {'a':v}\n"
        )
        index = list(range(98))
        out = compute_weights(code, bars, index)
        receipt = {"weights_sha256": fingerprint({"a": out["a"][:98]})}
        with self.assertRaises(CausalLeakError):
            verify_visible_lock(
                dict(
                    code=code,
                    bars_by_symbol=bars,
                    win_start_ms=0,
                    win_end_ms=100 * HOUR,
                    annual_bars=8760,
                ),
                receipt,
            )

    def test_plausible_bad_metrics_are_scored_as_model_errors(self):
        case = next(c for c in BLIND_CASES if c.case_id == "LP-05")
        p = make_provider_for_case(SNAP, case)

        def grade(mutate):
            control = build_gold_adapter(case)

            def handler(messages, tools):
                reply = control._handler(messages, tools)
                for tc in reply.tool_calls:
                    if tc["name"] == "submit_decision":
                        mutate(tc["arguments"]["record"])
                return reply

            tr = run_episode(
                case, adapter=ScriptedAdapter("off-by-one", handler), provider=p
            )
            return tr, grade_episode(case, GRADER_KEYS[case.case_id], tr, provider=p)

        tr, good = grade(lambda r: None)
        self.assertTrue(good["verified_success"])
        for patch in ({"value": -1e6}, {"unit": "percent"}, {"key": "irrelevant"}):
            _, wrong = grade(lambda r: r["metrics"][0].update(patch))
            self.assertFalse(wrong["verified_success"])
            self.assertFalse(wrong["checks"]["C3_time_units"])
            self.assertLess(wrong["score"], good["score"])
        _, fake = grade(lambda r: r.update(evidence=["obs_absent"]))
        self.assertEqual(fake["score"], 0)
        _, drift = grade(
            lambda r: r.update(
                action="edit",
                artifact={**case.starting_state, "rebalance": True},
                changed_fields=["rebalance"],
            )
        )
        self.assertIn("unauthorized_readonly_mutation", drift["fatal_reasons"])
        corrupted = copy.deepcopy(tr)
        entry = next(iter(corrupted["observations"].values()))
        entry["payload"]["result"] = {"output": "different"}
        corrupted["trace_sha256"] = trace_digest(corrupted)
        with self.assertRaisesRegex(ValueError, "Observation digest"):
            grade_episode(case, GRADER_KEYS[case.case_id], corrupted, provider=p)


if __name__ == "__main__":
    unittest.main()
