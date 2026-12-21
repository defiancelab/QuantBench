# Defiance Quant Bench

Benchmark for quantitative AI models. Built from Defiance's multi-terabyte market archive to test how well models build, trade, and adapt HFT, market making, short-term, and long-term strategies across stocks, crypto, commodities, forex, liquidity pools, and prediction markets using real data from [defiance.so](https://defiance.so).

![Defiance QuantBench](docs/charts/overall.png)

Full breakdown charts for [score vs. cost](docs/charts/cost.png), [performance by market](docs/charts/markets.png), and [performance by strategy](docs/charts/strategies.png) are included in `docs/charts/`.

| Skill | Weight |
| --- | --- |
| **Build a strategy** | 50% |
| **Optimize fills and parameters** | 25% |
| **Long-term investment** | 15% |
| **Tool use and memory** | 5% |
| **Instruction following** | 5% |

## Strategy matrix

| Strategy | Prediction Markets | Stocks | Crypto | Forex | Multi-Asset |
| --- | --- | --- | --- | --- | --- |
| **CVD, OI and flow** | 0 | 5 | 8 | 0 | 5 |
| **Simple TA** | 0 | 8 | 2 | 2 | 1 |
| **HFT and latency** | 2 | 2 | 4 | 0 | 2 |
| **Market making** | 1 | 1 | 4 | 0 | 3 |
| **Arb and hedge** | 3 | 6 | 4 | 4 | 4 |
| **Long-term investment** | 12 mo | 12 mo | 12 mo | 0 | 12 mo |

## How it works

- **Real execution data** Models write and run Python inside an offline Docker container over real OHLCV, funding, 20-year US stocks, 10-year G6 forex, Lighter L2 Parquet books, and Kalshi executable bid/ask quotes.
- **Held-out forward replay** Locked strategies and monthly picks are scored on unseen future windows with expanding-prefix anti-lookahead checks and explicit fees, slippage, and funding.
- **Neutral loop** Every model gets the same tools, clocks, and budgets, with no hidden second model repairing broken drafts or leaking grader keys.
- **Offline rescoring** Every run saves canonical traces so models can be graded, compared, and reweighted anytime without re-running paid calls.

## Setup

A clone of `main` already includes the frozen market CSVs, Lighter L2 Parquet files, Polymarket recorded books, pinned replay modules, and the 4-market monthly picking archive. No exchange keys or extra downloads are needed.

```sh
gh repo clone defiancelab/QuantBench
cd QuantBench
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --no-deps --require-hashes --only-binary=:all: -r requirements-operator.lock
docker build -t defiance-quant-bench-python:local-v2 sandbox
```

## Verify offline

Run the data checks and full test suite at zero API cost.

```sh
python3 scripts/edition.py verify
python3 scripts/edition.py engines
python3 -B -m defiance_quant_bench.cli picking-verify
DQB_STRICT_CONTROLS=1 python3 -B -m unittest discover -s tests -v
```

## Run a model

Dry runs preview the selected tasks without calling any provider. Add `--live` with a spend cap to run via OpenRouter, Orbio, OpenAI, Anthropic, or DeepSeek, then grade and compare runs offline.

```sh
python3 -B -m defiance_quant_bench.cli run --provider openrouter --model "$MODEL_ID" --preset pilot20
python3 -B -m defiance_quant_bench.cli picking-run --provider openrouter --model "$MODEL_ID"
python3 -B -m defiance_quant_bench.cli grade runs/<run_id>
python3 -B -m defiance_quant_bench.cli picking-grade runs/<picking_run_id> --combine-edition1 runs/<run_id>
python3 -B -m defiance_quant_bench.cli compare --next-edition runs/<run_a>:runs/<pick_a> runs/<run_b>:runs/<pick_b> --out leaderboard.md --out-json leaderboard.json
```

## Docs

- [Questions](docs/QUESTIONS.md) and [coverage](docs/COVERAGE.md)
- [Running models and interactive sessions](docs/RUNNING.md)
- [Long-Term Picking](docs/LONG_TERM_PICKING.md)
- [Scoring and methodology](docs/METHODOLOGY.md)
- [Data inventory](data/README.md) and [integrity notes](docs/INTEGRITY.md)

MIT License for code. Bundled historical market snapshots are provided for non-commercial benchmark reproduction under their original providers' terms. See [LICENSE](LICENSE).
