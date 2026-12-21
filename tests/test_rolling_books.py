"""Quote-clock controls and independent end-to-end grading of the field probe."""

from __future__ import annotations
import tempfile
import unittest
from pathlib import Path

from cases.blind.extensions import EXTENSIONS
from defiance_quant_bench.common import read, epoch
from defiance_quant_bench.rolling_books import replay, visible, BOUNDS
from defiance_quant_bench.runs import make_provider_for_case
from defiance_quant_bench.reporting import grade_saved_run, rescore_run
from defiance_quant_bench.session import session_init, session_next, session_tool
from private_grader.rolling import reference

SNAP = Path(__file__).resolve().parents[1] / "snapshots" / "ed1_verified"
CASE = EXTENSIONS[0]


def draft(cents, delay=2000):
    return dict(CASE.starting_state, limit_cents=cents, delay_ms=delay)


class Rolling(unittest.TestCase):
    def test_first_touch_depth_and_unknown_settlement(self):
        start = BOUNDS["dev"][0]

        def quote(slug, delay, ask, size):
            return dict(
                open_ms=start,
                asset="btc",
                slug="btc-" + slug,
                received_ms=start + 180000 + delay,
                ask=ask,
                ask_size=size,
                close_ms=start + 300000,
                resolved_ms=None,
                outcome_up=None,
            )

        sample = [
            quote("a", 2000, 0.01, 100),
            quote("a", 2001, 0.21, 100),
            quote("a", 2500, 0.01, 100),
            quote("b", 2100, 0.01, 99.99),
            quote("c", 10001, 0.01, 100),
            quote("d", 10000, 0.1, 20.9),
        ]
        got = replay(sample, draft(20), "dev")
        self.assertEqual(
            [
                got[k]
                for k in ("missing_ask", "above_limit", "below_minimum", "entries")
            ],
            [1, 1, 1, 1],
        )
        self.assertEqual(got["examples"][0]["qty"], 20)
        self.assertIsNone(got["examples"][0]["proceeds"])
        self.assertEqual(got["realized_net_usd"], 0.0)
        self.assertEqual(got["fees_usd"], 0.09)
        self.assertEqual(got["pending_cost_usd"], 2.09)
        self.assertEqual(got["upper_equity"], 10017.91)
        cutoff = BOUNDS["dev"][1]
        late = dict(sample[-1], outcome_up=1, resolved_ms=cutoff + 1)
        self.assertIsNone(visible([late], cutoff)[0]["outcome_up"])
        self.assertEqual(visible([late], cutoff + 1)[0]["outcome_up"], 1)
        self.assertEqual(replay([late], draft(20), "dev")["unsettled"], 1)
        for k, v in [
            ("shares", 101),
            ("assets", ["btc"]),
            ("limit_cents", True),
            ("delay_ms", 500),
            ("side", "down"),
        ]:
            with self.assertRaises(ValueError):
                replay(sample, {**draft(20), k: v}, "dev")

    @unittest.skipUnless(
        (SNAP.parent / "rolling-books/pm5.csv").exists(), "Requires the edition"
    )
    def test_cutoffs_and_all_supported_limits(self):
        p = make_provider_for_case(SNAP, CASE)
        cutoff = epoch(CASE.as_of)
        samples = p.python_table("pm5.csv", as_of_ms=cutoff)["value"]
        self.assertEqual(len({q["slug"] for q in samples}), 144)
        self.assertTrue(
            all(
                (q["received_ms"] or q["close_ms"]) <= cutoff
                and (q["resolved_ms"] or 0) <= cutoff
                for q in samples
            )
        )
        with self.assertRaises(ValueError):
            p.backtest(draft(15), as_of_ms=p.cutoff_ms, window="test")
        for ms in (0, 2000):
            for limit in range(1, 36):
                r = reference(samples, limit, ms)
                got = p.backtest(draft(limit, ms), as_of_ms=cutoff)
                self.assertEqual(r["entries"], got["entries"])
                self.assertEqual(r["missing_ask"], got["missing_ask"])
                self.assertAlmostEqual(
                    r["realized_net_usd"], got["realized_net_usd"], places=5
                )

    @unittest.skipUnless(
        (SNAP.parent / "rolling-books/pm5.csv").exists(), "Requires the edition"
    )
    def test_three_turn_session_and_grader(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "control"
            session_init(
                run_dir=root,
                run_id="control",
                backend="session",
                model="control",
                preset="pm-books",
                snapshot_dir=str(SNAP),
            )
            ids = []

            def call(tool, **args):
                reply = session_tool(
                    run_dir=root, case_id=CASE.case_id, tool_name=tool, args=args
                )
                self.assertTrue(reply["ok"], reply.get("error"))
                return reply

            for t, limits in enumerate(((1,), (1, 20), (12,)), 1):
                header = session_next(root)
                self.assertEqual(header["turn"], t)
                self.assertEqual(header["current_state"], CASE.starting_state)
                fields = header["research_context"].get("metric_fields", {})
                metrics = []
                for cap in limits:
                    spec = draft(cap, 2000 if t > 1 else 0)
                    reply = call("run_backtest", spec=spec, is_baseline=t == 1)
                    ids.append(reply["obs_id"])
                    if t < 3:
                        prefix = f"{cap}c_" if t == 2 else ""
                        for name, unit in fields.items():
                            if name.startswith(prefix):
                                metrics.append(
                                    dict(
                                        key=name,
                                        value=reply["data"][name[len(prefix) :]],
                                        unit=unit,
                                    )
                                )
                    else:
                        metrics.append(
                            dict(
                                key="return_pct",
                                unit="pct",
                                value=reply["data"]["return_pct"],
                            )
                        )
                rec = dict(
                    action="compare",
                    metrics=metrics,
                    evidence=ids.copy(),
                    finding="The first ask after arrival determines entry. Delay changes price and available depth.",
                    limitations=[
                        "Two sampled days of quotes, uncertain realized fills."
                    ],
                )
                if t == 3:
                    rec.update(
                        action="edit",
                        artifact=spec,
                        changed_fields=["delay_ms", "limit_cents"],
                    )
                resp = call("submit_decision", record=rec)
            self.assertTrue(resp["episode_completed"])
            graded = grade_saved_run(root)
            v = read(root / "verdicts.json")["research"][0]
            self.assertFalse(
                v["failed_checks"],
                (v["failed_checks"], v["measurement_errors"], v["behavior"]),
            )
            self.assertEqual(v["unseen_outcome"]["status"], "evaluated")
            self.assertIsNotNone(v["performance_score"])
            self.assertIsNone(graded["scorecard"]["headline"]["headline"])
            self.assertEqual(
                rescore_run(root)["scorecard"]["panel_score"],
                graded["scorecard"]["panel_score"],
            )


if __name__ == "__main__":
    unittest.main()
