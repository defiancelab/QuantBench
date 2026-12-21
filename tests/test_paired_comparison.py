"""The comparison is paired across models and clusters requests from one generation."""

import unittest
from unittest.mock import patch

from defiance_quant_bench.weights import RESEARCH_SKILLS
from scripts.paired_comparison import compare, stability


def outcomes(first=0.0, second=0.0):
    rows = {}
    for group, market in enumerate(("crypto_perps", "cash_equities")):
        for skill in RESEARCH_SKILLS:
            cid = f"{skill}-{group}"
            rows[cid] = (skill, market, cid, 50.0)
        for i in range(10):
            rows[f"P-{group}-{i}"] = (
                "parsing",
                market,
                f"B-{group}",
                (first, second)[group],
            )
    return rows


class ComparisonTests(unittest.TestCase):
    def test_equal_paired_runs_have_no_spurious_spread(self):
        rows = outcomes(0, 100)
        score = stability(rows, dict(reversed(list(rows.items()))), draws=200)
        self.assertEqual(score["middle_95pct_resampled_points"], [0.0, 0.0])
        self.assertEqual(score["by_skill"]["parsing"]["same"], 20)
        self.assertEqual(score["by_skill"]["parsing"]["blocks"], 2)

    def test_batch_clustering_direction_and_market_dependence(self):
        base, new = outcomes(), outcomes(100)
        data = stability(base, new, draws=1000)
        self.assertEqual(data, stability(base, new, draws=1000))
        self.assertEqual(data["candidate_minus_reference"], 6)
        self.assertEqual(data["middle_95pct_resampled_points"], [0.0, 12.0])
        self.assertEqual(data["by_skill"]["parsing"]["higher"], 10)
        self.assertEqual(data["omit_one_market"]["crypto_perps"]["difference"], 0)
        self.assertEqual(data["omit_one_market"]["cash_equities"]["difference"], 12)
        self.assertEqual(
            stability(new, base, draws=1000)["candidate_minus_reference"], -6
        )

    def test_missing_skill_does_not_silently_reweight(self):
        base, new = outcomes(), outcomes(100)
        for target in (base, new):
            target["diagnosis-1"] = ("diagnosis", "crypto_perps", "diagnosis-1", 50.0)
        data = stability(base, new, draws=50)
        self.assertIsNone(data["omit_one_market"]["crypto_perps"]["difference"])

    def test_mismatched_or_incomplete_runs_fail(self):
        base, new = outcomes(), outcomes()
        new.pop("P-0-1")
        with patch(
            "scripts.paired_comparison.load_run",
            side_effect=[
                ("same", {"run_id": "a", "provider": "offline-control"}, base),
                ("same", {"run_id": "b", "provider": "real"}, base),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "Keep controls"):
                compare("a", "b")
        with self.assertRaisesRegex(ValueError, "Different questions"):
            stability(base, new)
        with self.assertRaisesRegex(ValueError, "equal-size"):
            stability(new, new)
        with patch(
            "scripts.paired_comparison.load_run",
            side_effect=[
                ("one", {"run_id": "a"}, base),
                ("two", {"run_id": "b"}, base),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "Different panels"):
                compare("a", "b")
        with patch(
            "scripts.paired_comparison.load_run",
            return_value=("one", {"run_id": "a"}, base),
        ):
            with self.assertRaisesRegex(ValueError, "distinct runs"):
                compare("a", "a")
