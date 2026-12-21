# Defiance Quant Bench

Defiance Quant Bench evaluates foundation models on real quantitative research and trading systems work across prediction markets, crypto perpetuals, spot crypto, stock perpetuals, cash equities, forex, commodities, multi-asset portfolios, and liquidity pools.

Prompts sound like real traders (short, vague, ambitious, or pushing bad edits). Models never get raw data stuffed into prompts; just like Dee in production, they run scripts inside an isolated read-only Python sandbox (`run_python` + `load_table`, `run_custom_strategy`, `run_ladder`, `run_backtest`) over 84 real market series (292,742 rows including 20-year daily US stocks/ETFs, 10-year G6 forex, 180-day hourly crypto/stock/FX/commodity perps, Binance spot CVD, and trade tapes), local Lighter L2 book and tick Parquet shards (2.2 GB), and 54 raw row-level operational, market-making, HFT, LP, and alt-data CSV logs. Strategies are verified against automated lookahead prefix checks, 2x cost stress, 10 to 12 turn Dee memory retention, and sealed unseen forward windows (30d on perps and full unseen 2026 calendar year on 20-year equities and 10-year forex).

## Status

Edition 1 local development build (70 research cases + 100 hard parsing questions delivered in 10 batches of 10). No paid model runs have been executed and no leaderboard results are published yet.

## Runtime vs grader isolation

Runtime inputs and grading secrets live in separate top-level directories with automated AST and anti-leakage tests enforced in CI:

| Directory | Visible to contestant at runtime | Contents |
|---|---|---|
| `defiance_quant_bench/` | Yes (runtime engine) | Neutral agent loop, Python research sandbox, causal-prefix anti-lookahead engine, clock guards, snapshot and local production providers, offline grader helpers |
| `cases/blind/questions/` | Yes (blind prompts by category) | 9 market category JSON files (70 research cases) plus `parsing.json` (10 batches of 10 = 100 hard parsing questions). Single natural trader prompt per turn, zero answer keys, zero table-name hints |
| `cases/blind/raw_tables/` | Yes (raw row-level logs) | 58 raw operational, per-fill, MM, HFT, LP, and alt-data CSV logs plus raw code files; models inspect them inside the Python sandbox via `load_table(name)` strictly clamped to `t_ms <= as_of` |
| `private_grader/` | Never (offline grader only) | Rubrics, expected metrics, `read_only` turn labels, misleading-feedback flags, sealed 30-day `unseen_window` slices, gold references, and broken negative controls |

`defiance_quant_bench.runner` and `defiance_quant_bench.sandbox` accept only `BlindCase` and `BlindParsingCase` objects and never import `private_grader`.

## Quickstart

```bash
# Verify the committed S&P 500 example snapshot
python3 -B -m defiance_quant_bench.cli verify defiance_quant_bench/resources/example

# Verify the frozen 180-day multi-market snapshot (51 series, 144,215 rows)
python3 -B -m defiance_quant_bench.cli verify snapshots/ed1_big

# Inspect the 50-case coverage matrix
python3 -B -m defiance_quant_bench.cli coverage

# Run all offline unit tests, anti-leakage guards, causal prefix trap, and 50+40 gold/broken checks
python3 -B -m unittest discover -s tests -v

# Run the full 50+40 offline demo ($0 API cost)
python3 -B -m defiance_quant_bench.cli demo --snapshot snapshots/ed1_big
```

## Scoring weights

All raw binary verdicts per family are saved separately so scores can be reweighted offline without paying to rerun any model.

### Five skills (100% total)

| Skill | Weight | Cases | What it grades |
|---|---:|---:|---|
| Strategy building (`build`) | 40% | 42 | Designing and coding causal, fee-realistic strategies from scratch on raw market, flow, 20-year equity, FX, MM, HFT, and LP data with 2x cost stress and sealed unseen OOS |
| Optimization and feedback (`iteration`) | 25% | 15 | Strategy tuning, keep-baseline and anti-overfit discipline, surgical user edits, bad-advice pushback, and 10 to 12 turn Dee memory retention |
| Diagnosis and forensics (`diagnosis`) | 15% | 9 | Root-cause audits on raw IOC clocks, LVR toxic days, lead-lag cutoffs, lookahead bugs, and carry drag without mutating drafts |
| Parsing (`parsing`, isolated, no tools) | 12% | 100 (10x10) | Exact action, units, boundaries, boolean gates, refusal discipline, and multilingual parity across 100 hard failure prompts in 10 batches of 10 |
| Data and tool grounding (`grounding`) | 8% | 4 | Source identity, venue coverage, two-account and restart inventory reconciliation, and Meteora DLMM gap accounting |

### Eight primary strategy styles (100% total)

| Strategy style | Weight | Cases |
|---|---:|---:|
| CVD, OI, and multi-factor signals | 15% | 9 |
| HFT and execution latency | 15% | 9 |
| Market making | 15% | 9 |
| Arbitrage, hedging, and relative value | 14% | 12 |
| Event-driven and alternative data | 11% | 4 |
| Portfolio construction | 10% | 10 |
| Statistical learning and forecasting | 10% | 7 |
| Simple technical analysis | 10% | 10 |

Independent breakdowns are also reported across all nine market categories (prediction markets, crypto perps, spot crypto, stock perps, cash equities, forex, commodities, multi-asset, and liquidity pools), keeping cash and derivative instruments separate and showing empty cells explicitly.

## Documentation

- [Running via API, Codex, and Antigravity](docs/RUNNING.md)
- [Blind runner entry-point skill](skills/run-quant-bench/SKILL.md)
- [All 50 research + 40 parsing questions](docs/QUESTIONS.md)
- [Questions by category](cases/blind/README.md)
- [Private grader isolation contract](private_grader/README.md)
- [Methodology and protocol](docs/METHODOLOGY.md)
- [Coverage matrix](docs/COVERAGE.md)

## License

MIT. See [LICENSE](LICENSE).
