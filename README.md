# Defiance Quant Bench

The benchmark for quantitative research models. Evaluate foundation models on strategy design, fill forensics, parameter tuning, and prompt parsing across crypto perps, stock perps, 20-year US equities, forex, commodities, prediction markets, multi-asset books, and liquidity pools.

| Track | Scope | Files | Guide |
| --- | --- | --- | --- |
| **Research** | 70 multi-turn problems across 9 markets | `cases/blind/questions/` | [docs/QUESTIONS.md](docs/QUESTIONS.md) |
| **Parsing** | 100 hard trader prompts in 10 batches of 10 | `cases/blind/questions/parsing.json` | [docs/COVERAGE.md](docs/COVERAGE.md) |
| **Runners** | API (Orbio, OpenRouter, OpenAI, Anthropic), Codex, Antigravity | `defiance_quant_bench/` | [docs/RUNNING.md](docs/RUNNING.md) |
| **Grader** | 10 binary checks, anti-lookahead, unseen forward windows | `private_grader/` | [docs/METHODOLOGY.md](docs/METHODOLOGY.md) |

## Verify offline

Run the full unit test suite, anti-leakage checks, and offline gold versus broken controls at zero API cost.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B -m defiance_quant_bench.cli verify defiance_quant_bench/resources/example
python3 -B -m defiance_quant_bench.cli coverage
```

With the local frozen snapshot (`snapshots/ed1_big`, 84 real market series and 292,742 rows) present, run the full 70 research plus 100 batched parsing offline demo.

```sh
python3 -B -m defiance_quant_bench.cli demo --snapshot snapshots/ed1_big
```

## Run a model

Models never see raw market data inside prompts. They run read-only Python scripts in a point-in-time sandbox over real OHLCV, funding, 20-year daily stocks, 10-year G6 forex, Lighter L2 Parquet orderbooks, and 58 raw operational and per-fill CSV logs.

```sh
# Dry-run preview for the balanced 20-case + 20-parsing pilot ($0 cost)
python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model anthropic/claude-opus-4-5 \
  --effort high \
  --preset pilot20

# Execute live calls with a hard spend cap and automatic offline grading
python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model anthropic/claude-opus-4-5 \
  --effort high \
  --preset pilot20 \
  --max-cost-usd 25 \
  --live \
  --auto-grade
```

Codex and Antigravity run the exact same sandbox through the blind session CLI described in [skills/run-quant-bench/SKILL.md](skills/run-quant-bench/SKILL.md).

## Grade and compare

Every backend saves identical traces under `runs/<run_id>/`. Grade or rescore offline anytime without re-running models.

```sh
python3 -B -m defiance_quant_bench.cli grade runs/<run_id>
python3 -B -m defiance_quant_bench.cli compare runs/<run_a> runs/<run_b> --out runs/leaderboard.md
```

## Scoring

Five skills total 100% (`build` 40%, `iteration` 25%, `diagnosis` 15%, `parsing` 12%, `grounding` 8%). Eight strategy styles total 100% (`cvd_oi_multifactor` 15%, `hft_latency` 15%, `market_making` 15%, `arb_hedge_rv` 14%, `event_alt` 11%, `portfolio` 10%, `stat_ml` 10%, `simple_ta` 10%). Raw verdicts are saved separately so runs can be reweighted offline.

## Docs

- [Questions list](docs/QUESTIONS.md)
- [Running via API, Codex, and Antigravity](docs/RUNNING.md)
- [Blind agent entry skill](skills/run-quant-bench/SKILL.md)
- [Methodology and grading rules](docs/METHODOLOGY.md)
- [Coverage matrix](docs/COVERAGE.md)
- [Blind runtime files](cases/blind/README.md)
- [Private grader isolation](private_grader/README.md)

MIT License. See [LICENSE](LICENSE).
