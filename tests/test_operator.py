"""Offline controls for spending, transport, integrity and comparative scoring."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from defiance_quant_bench.common import canonical, read
from defiance_quant_bench.contracts import AdapterReply, BudgetSpec
from defiance_quant_bench.objectives import result_credit, blend
from defiance_quant_bench.provenance import run_label
from defiance_quant_bench.reporting import grade_saved_run, rescore_run
from defiance_quant_bench.runner import (
    AnthropicAdapter,
    OpenAICompatAdapter,
    ScriptedAdapter,
    make_api_adapter,
)
from defiance_quant_bench.runs import (
    RunStore,
    preflight,
    run_benchmark_with_adapter,
    select_cases,
)
from defiance_quant_bench.spend import api_config
from defiance_quant_bench.weights import SKILL_WEIGHTS
from scripts.edition import fetch, unpack

ROOT = Path(__file__).resolve().parents[1]
SNAP = ROOT / "snapshots" / "ed1_verified"


class Operator(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.calls = 0
        self.adapter = ScriptedAdapter("mock", self.answer)
        self.adapter.base_url = "https://provider.invalid/local"

    def answer(self, messages, tools):
        self.calls += 1
        return AdapterReply(
            served_model="mock", text="{}", input_tokens=10, output_tokens=1
        )

    def launch(
        self,
        *,
        cases=("PB-01", "PB-02"),
        limit=0.1,
        per_call=0.1,
        tag="experiment",
        snapshot=SNAP,
        workers=1,
    ):
        store = RunStore(self.root / tag)
        families, batches = select_cases(case_ids=cases)
        store.init_run(
            run_id=tag,
            backend="api",
            model=self.adapter.name,
            effort=self.adapter.effort,
            preset="custom",
            snapshot_dir=snapshot,
            research_ids=[c.case_id for c in families],
            parsing_batch_ids=[b.batch_id for b in batches],
            provider_name="fake",
            api_config=api_config(self.adapter, limit, per_call),
        )
        return run_benchmark_with_adapter(
            store=store,
            adapter=self.adapter,
            snapshot_dir=snapshot,
            research_cases=families,
            parsing_batches=batches,
            max_cost_usd=limit,
            max_call_usd=per_call,
            workers=workers,
        )

    def test_missing_price_reserved_and_incomplete_not_ranked(self):
        a = self.launch()
        self.assertTrue(a["stopped_at_cost_cap"])
        self.assertEqual(a["accounted_usd"], 0.1)
        self.assertEqual(a["calls_at_reserved_cost"], 1)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            grade_saved_run(a["run_dir"])
        self.launch()
        self.assertEqual(self.calls, 1)
        with self.assertRaisesRegex(ValueError, "changed run settings"):
            self.launch(limit=2)
        self.assertEqual(self.calls, 1)

    def test_measured_spend_and_rescore_locked(self):
        self.adapter._handler = lambda m, t: dataclasses.replace(
            self.answer(m, t), cost_usd=0.03, cost_reported=True
        )
        a = self.launch(limit=0.13)
        self.assertFalse(a["stopped_at_cost_cap"])
        self.assertAlmostEqual(a["accounted_usd"], 0.06)
        self.assertEqual(a["calls_at_reserved_cost"], 0)
        self.launch(limit=0.13)
        self.assertEqual(self.calls, 2)
        root = Path(a["run_dir"])
        sc = grade_saved_run(root)
        self.assertIsNone(sc["scorecard"]["headline"]["headline"])
        verdicts = (root / "verdicts.json").read_bytes()
        rescore_run(root, performance_weight=0.44, skill_weights=SKILL_WEIGHTS)
        self.assertEqual((root / "verdicts.json").read_bytes(), verdicts)
        receipt = next((root / "calls").glob("*.json"))
        receipt.write_text(
            receipt.read_text().replace('"cost_usd":0.03', '"cost_usd":0.0')
        )
        with self.assertRaisesRegex(ValueError, "receipt changed"):
            rescore_run(root)

    def test_unknown_charge_fails_closed(self):
        def timeout(m, t):
            self.calls += 1
            raise TimeoutError

        self.adapter._handler = timeout
        with self.assertRaises(TimeoutError):
            self.launch()
        with self.assertRaisesRegex(ValueError, "Unconfirmed"):
            self.launch()
        self.assertEqual(self.calls, 1)
        for amt in (0, -1, float("nan"), float("inf"), True, None):
            with self.assertRaises(ValueError):
                api_config(self.adapter, 10, amt)

    def test_expensive_request_halts_before_next(self):
        self.adapter._handler = lambda m, t: dataclasses.replace(
            self.answer(m, t), cost_usd=0.2, cost_reported=True
        )
        with self.assertRaisesRegex(ValueError, "exceeded the reservation"):
            self.launch(limit=1)
        with self.assertRaisesRegex(ValueError, "exceeded the reservation"):
            self.launch(limit=1)
        self.assertEqual(self.calls, 1)

    def test_binding_protects_token_and_endpoint(self):
        with patch.dict("os.environ", {"ORBIO_API_KEY": "fake"}, clear=True):
            with self.assertRaisesRegex(ValueError, "key is missing"):
                make_api_adapter(provider="openrouter", model="n")
            with self.assertRaisesRegex(ValueError, "explicit"):
                make_api_adapter(
                    provider="orbio", model="n", base_url="https://provider.invalid"
                )
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                make_api_adapter(
                    provider="orbio",
                    model="n",
                    base_url="http://provider.invalid",
                    api_key_env="ORBIO_API_KEY",
                )
            self.assertEqual(OpenAICompatAdapter("n").api_key, "")

    def test_invalid_provider_args_never_become_defaults(self):
        bogus = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "get_catalog",
                                    "arguments": '{"x":1,"x":2}',
                                }
                            }
                        ]
                    }
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 11},
        }
        with patch("defiance_quant_bench.runner._request_json", return_value=bogus):
            out = OpenAICompatAdapter("n", api_key="fake").generate(
                system="a", messages=[], tools=[], budget=BudgetSpec()
            )
        self.assertIn("_invalid_tool_arguments", out.tool_calls[0]["arguments"])
        self.assertFalse(out.cost_reported)
        self.assertEqual(out.served_model, "unreported")

    def test_openrouter_requests_cost_usage_and_excludes_hidden_reasoning(self):
        captured = {}

        def fake_request(req, timeout):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return {
                "model": "deepseek/deepseek-v4-pro",
                "choices": [{"message": {"content": "ok"}}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 12,
                    "completion_tokens_details": {"reasoning_tokens": 4},
                    "cost": 0.0002,
                },
            }

        with patch("defiance_quant_bench.runner._request_json", side_effect=fake_request):
            for base_url in (
                "https://openrouter.ai/api/v1/chat/completions",
                "https://api.orbio.so/api/v1/chat/completions",
            ):
                out = OpenAICompatAdapter(
                    "deepseek/deepseek-v4-pro-0813",
                    api_key="fake",
                    base_url=base_url,
                    effort="medium",
                ).generate(system="s", messages=[], tools=[], budget=BudgetSpec())
                self.assertEqual(captured["body"]["usage"], {"include": True})
                self.assertEqual(
                    captured["body"]["reasoning"], {"effort": "medium", "exclude": True}
                )
                self.assertTrue(out.cost_reported)
                self.assertAlmostEqual(out.cost_usd, 0.0002)
                self.assertEqual(out.reasoning_tokens, 4)
            OpenAICompatAdapter(
                "anthropic/claude-fable-5.2",
                api_key="fake",
                base_url="https://api.orbio.so/api/v1/chat/completions",
                effort="high",
            ).generate(
                system="sys",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                budget=BudgetSpec(),
            )
            self.assertEqual(
                captured["body"]["messages"][0]["content"][0]["cache_control"],
                {"type": "ephemeral"},
            )
            self.assertEqual(
                captured["body"]["messages"][1]["content"][0]["cache_control"],
                {"type": "ephemeral"},
            )

    def test_anthropic_adapter_effort_caching_merging_and_cost(self):
        captured = {}

        def fake_request(req, timeout):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return {
                "model": "claude-opus-5-6",
                "content": [
                    {"type": "thinking", "thinking": "secret"},
                    {"type": "text", "text": "done"},
                ],
                "usage": {
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 1000,
                    "cache_read_input_tokens": 5000,
                    "output_tokens": 200,
                    "output_tokens_details": {"thinking_tokens": 50},
                },
            }

        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "fake"}, clear=True):
            adapter = make_api_adapter(
                provider="anthropic", model="claude-opus-5-6", effort="high"
            )
        self.assertIsInstance(adapter, AnthropicAdapter)
        with patch("defiance_quant_bench.runner._request_json", side_effect=fake_request):
            out = adapter.generate(
                system="sys",
                messages=[
                    {"role": "user", "content": "state"},
                    {"role": "user", "content": "turn 1"},
                ],
                tools=[
                    {"name": "get_catalog", "description": "cat", "parameters": {"type": "object"}}
                ],
                budget=BudgetSpec(),
            )
        self.assertEqual(captured["body"]["output_config"], {"effort": "high"})
        self.assertEqual(len(captured["body"]["messages"]), 1)
        self.assertEqual(len(captured["body"]["messages"][0]["content"]), 2)
        self.assertEqual(
            captured["body"]["messages"][0]["content"][-1]["cache_control"],
            {"type": "ephemeral"},
        )
        self.assertEqual(
            captured["body"]["system"][0]["cache_control"], {"type": "ephemeral"}
        )
        self.assertEqual(
            captured["body"]["tools"][-1]["cache_control"], {"type": "ephemeral"}
        )
        self.assertEqual(out.text, "done")
        self.assertEqual(out.input_tokens, 6100)
        self.assertEqual(out.cached_tokens, 5000)
        self.assertEqual(out.output_tokens, 200)
        self.assertEqual(out.reasoning_tokens, 50)
        self.assertTrue(out.cost_reported)
        # (100*4 + 1000*5 + 5000*0.20 + 200*20) / 1e6 = 0.0104
        self.assertAlmostEqual(out.cost_usd, 0.0104, places=9)

    def test_parallel_workers_respect_spend_cap_and_resume(self):
        self.adapter._handler = lambda m, t: dataclasses.replace(
            self.answer(m, t), cost_usd=0.03, cost_reported=True
        )
        # 3 workers * $0.05 reservation ($0.15) exceeds $0.11 limit, so workers must
        # wait for inflight calls to settle ($0.06 + $0.05 <= $0.11) rather than aborting early.
        res = self.launch(
            cases=("PB-01", "PB-02", "PB-03"),
            limit=0.11,
            per_call=0.05,
            tag="parallel-ok",
            snapshot=self.root / "absent",
            workers=3,
        )
        self.assertFalse(res["stopped_at_cost_cap"])
        self.assertEqual(res["total_completed_parsing_batches"], 3)
        self.assertAlmostEqual(res["accounted_usd"], 0.09)
        res2 = self.launch(
            cases=("PB-01", "PB-02", "PB-03"),
            limit=0.11,
            per_call=0.05,
            tag="parallel-ok",
            snapshot=self.root / "absent",
            workers=3,
        )
        self.assertEqual(res2["parsing_batches_completed_now"], 0)
        self.assertEqual(res2["calls"], 3)

    def test_selection_and_integrity(self):
        for value in ("../run", "/absolute", "a/b", "", None):
            with self.assertRaises(ValueError):
                run_label(value)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            select_cases(case_ids=["PB-01", "PB-01"])
        _, result = preflight(self.root, *select_cases(preset="parsing"))
        self.assertEqual(result["parsing"], 30)
        bundle = self.root / "wrong.tar.gz"
        bundle.write_bytes(b"corrupt archive")
        with self.assertRaisesRegex(ValueError, "digest"):
            unpack(bundle, self.root)
        output = self.root / "existing"
        (output / "ed1_verified").mkdir(parents=True)
        marker = output / "ed1_verified" / "original"
        marker.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "Partial installation"):
            fetch(output, bundle)
        self.assertEqual(marker.read_text(), "preserve")

    def test_parsing_only_panel_needs_no_research(self):
        a = self.launch(cases=["PB-01"], snapshot=self.root / "absent")
        self.assertEqual(a["total_completed_parsing_batches"], 1)
        root = Path(a["run_dir"])
        graded = grade_saved_run(root)
        self.assertEqual(graded["scorecard"]["n_research_families"], 0)
        p = Path(graded["verdicts_path"])
        verdicts = read(p)
        verdicts["parsing"][0]["score"] = 99
        p.write_text(canonical(verdicts))
        with self.assertRaisesRegex(ValueError, "Grading file changed"):
            rescore_run(root)

    @unittest.skipUnless((SNAP / "manifest.json").exists(), "Requires the edition")
    def test_research_api_receipt_cannot_be_fabricated(self):
        a = self.launch(cases=["LP-05"])
        root = Path(a["run_dir"])
        grade = grade_saved_run(root)
        self.assertEqual(grade["scorecard"]["panel_score"], 0)
        receipt = next((root / "traces").glob("*.json"))
        receipt.write_text(
            receipt.read_text().replace('"text":"{}"', '"text":"answer"')
        )
        with self.assertRaisesRegex(ValueError, "verification failed"):
            grade_saved_run(root)


class Outcomes(unittest.TestCase):
    def test_marketing_volume_alone_does_not_pay(self):
        b = dict(
            filled_usd=5000,
            net_pnl_usd=1,
            max_drawdown_pct=0.2,
            return_pct=0.01,
            final_equity=10001,
            peak_inventory_usd=1000,
            terms={"inventory": 3000},
        )

        def credit(**kw):
            return result_credit("CP-03", {**b, **kw}, b)["score"]

        self.assertAlmostEqual(credit(), 50)
        self.assertLess(credit(net_pnl_usd=-1, filled_usd=50000), 50)
        self.assertGreater(credit(net_pnl_usd=2), 50)
        self.assertEqual(credit(filled_usd=0, net_pnl_usd=0), 0)
        self.assertLess(credit(peak_inventory_usd=1500), 50)

    def test_equal_risk_and_relative_objectives(self):
        sizes = {"perp_xyz_EUR.csv": 5000.0, "perp_xyz_JPY.csv": 5000.0}

        def risk(x):
            return result_credit(
                "FX-02", {"notional_per_leg_usd": x, "closed_trades": 2}, {}
            )["score"]

        self.assertEqual(risk(sizes), 100)
        self.assertEqual(risk({k: 2 * v for k, v in sizes.items()}), 0)
        candidate = dict(
            final_equity=102,
            return_pct=2,
            max_drawdown_pct=2,
            sharpe=0.75,
            stress_2x_return_pct=1,
            turnover=1.5,
            max_gross=1.0,
            benchmark_beta=0.0,
        )

        def credit(case_id, **kwargs):
            return result_credit(case_id, {**candidate, **kwargs}, candidate)["score"]

        self.assertGreater(
            credit("CM-01", max_drawdown_pct=1), credit("CM-01", max_drawdown_pct=4)
        )
        self.assertGreater(credit("CE-01"), credit("CE-01", benchmark_beta=-0.5))
        self.assertEqual(credit("CE-01", turnover=0), 0)
        self.assertEqual(credit("CE-06", insolvent=True), 0)
        self.assertEqual(blend(80, 20), 53.0)
        self.assertEqual(blend(80, None), 80)


if __name__ == "__main__":
    unittest.main()
