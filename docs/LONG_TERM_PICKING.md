# Long-Term Picking

One-month investment selection carries 15% of the next Quant Bench score while keeping [Edition 1](METHODOLOGY.md) reproducible. All four markets use existing Defiance S3 archive data under `archive/flow/`, frozen into `snapshots/picking-v1/` (5.50 MB across four gzipped market archives plus a SHA-256 manifest pinned in `defiance_quant_bench/resources/input-pins.json`).

## Scorecard

| Skill | Next-edition share | Scope | Edition 1 baseline |
| --- | --- | --- | --- |
| Build a strategy (`build`) | 50% | 40 research families | 40% |
| Fill and parameter optimization (`optimize`) | 25% | 9 data-driven optimization families (`PM-X1`, `CP-03`, `CP-06`, `SP-02`, `SP-12`, `MA-09`, `SC-02`, `LP-03`, `LP-04`) | Part of `iteration` (25%) and `build` |
| Long-term investment (`long_term_picking`) | 15% | 4 markets x 12 monthly rounds (56 calls) | n/a |
| Tool audit and data grounding (`diagnosis_grounding`) | 2.5% | 13 families (9 `diagnosis` plus 4 `grounding`, grouped under Tool Use and Memory 5%) | `diagnosis` 15% plus `grounding` 8% |
| Long-horizon session memory (`memory`) | 2.5% | 2 families (`CM-02`, `MA-03`, 10 to 12 turns, grouped under Tool Use and Memory 5%) | Part of `iteration` (25%) |
| Parse trader instructions (`parsing`) | 2.5% | 30 hardest stratified requests (3 batches of 10, grouped under Instruction Following 5%) | 12% |
| User feedback, edits and bad-advice traps (`editing`) | 2.5% | 7 families (`FX-06`, `SP-10`, `CE-10`, `CP-04`, `PM-05`, `CE-04`, `LP-06`, grouped under Instruction Following 5%) | Part of `iteration` (25%) |

Inside Long-Term Picking, the four markets are weighted **stocks 50% (7.5% of total), crypto 25% (3.75% of total), commodities 12.5% (1.875% of total), and prediction markets 12.5% (1.875% of total)**. Rounds are averaged within each market before applying market weights. Raw per-round verdicts are retained for offline reweighting. If any market is missing or incomplete, the track is marked incomplete with no headline score. Missing weights are never redistributed.

## Frozen protocol (`picking-v1`)

1. All four markets share the exact same 12 monthly evaluation cutoffs (`2025-12-15` through `2026-11-15` UTC, exiting one month later from `2026-01-15` through `2026-12-15` UTC). Development rounds finish on or before `2025-12-15` with zero overlap.
2. Each round builds a point-in-time anonymized universe view containing only bars at or before the cutoff. OHLCV histories are rebased to `100.0` at the start of the visible window, timestamps become integer day indices (`0..T-1`), dollar volumes become relative indices plus quartile liquidity bands (`tier_1` through `tier_4`), categories become opaque group labels, and asset IDs (`A001..`) are deterministically re-permuted every round.
3. Per market, a model gets two calls on development data to write and refine `def screen(universe):` inside the offline Docker container (`defiance-quant-bench-python:local-v2`, `--network=none`, `--read-only`). The screener code and SHA-256 digest are locked before any evaluation round opens.
4. For each of the 12 evaluation rounds, the controller runs the locked screener locally inside Docker, records its mechanical top-K portfolio, and gives the model one call to pick exactly K equal-weight assets from the shortlist. Total budget is **56 calls per model** (`4 markets x (2 dev + 12 eval)`) with pre-call spend journaling and a hard USD cap.

| Market | Pick count (K) | Shortlist max | Execution and costs | Frozen archive (`snapshots/picking-v1/`) |
| --- | --- | --- | --- | --- |
| `stocks` | 10 | 25 | Next trading day open entry, 1-month open exit, 10 bps round-trip | 157 US stocks, 6 dev rounds, 12 eval rounds (120 eligible per round) |
| `crypto` | 5 | 20 | Next UTC day open entry, 1-month open exit, 20 bps round-trip | 147 Binance spot coins, 6 dev rounds, 12 eval rounds (80 eligible per round) |
| `commodities` | 3 | 8 | Next trading day open entry, 1-month open exit, 10 bps round-trip | 16 pure commodity funds, 6 dev rounds, 12 eval rounds (16 eligible per round) |
| `events` | 3 | 10 | Executable ask entry plus Kalshi taker fee, early settlements into cash, open exits at executable bid | 122 Kalshi contracts, 1 dev round, 12 eval rounds (10 to 60 eligible per round) |

## Scoring formula (`picking-score-v1`)

For every round, net returns are computed directly from the frozen price and quote series for all N eligible assets and compared against 2,000 deterministic equal-sized K-asset portfolios drawn without replacement from the same eligible set.

- Genuine model errors (invalid JSON, wrong pick count, duplicate IDs, unknown asset IDs, or a failed screener) score `0.0` on that round.
- Valid rounds score `0.70 * empirical_percentile + 0.30 * 50 * (1 + tanh((ret - bench_mean) / max(bench_std, 0.01)))`, centered at `50.0` for random picking.
- Each market reports its mean round score, compounded 12-month final-picks return, compounded mechanical screener return, incremental value (`final - screener`), compounded benchmark return, monthly max drawdown, and round hit rate.

## Archive provenance and audit findings

All four markets were built strictly from existing Defiance S3 archives under `archive/flow/` with `scripts/build_picking_edition.py`.

- **Stocks (`alpaca-equities/`)** Deduplicated 280 duplicate UTC-midnight versus New York session rows across 157 liquid non-ETF equities (including the December 2026 `AAPL` overlap), verified split continuity and OHLC bounds, and ranked by point-in-time trailing 30-day dollar volume at each cutoff. Retrospective survivorship bias applies because `equity_catalog.parquet` tracks active December 2026 listings.
- **Crypto (`crypto-universe/`)** Restricted to single-venue Binance spot daily history, excluded 49 Binance tokenized equity `*B` tickers (`NVDAB`, `TSLAB`, `SOXLB`, and similar), 16 non-Binance-spot entries, 7 stablecoins, wrapped duplicates, and gold tokens (`PAXG`, `XAUT`, `WBTC`, `USDC`), and 1 redenominated duplicate, then ranked by point-in-time trailing 30-day USD volume at each cutoff.
- **Commodities (`alpaca-equities/` pure commodity ETFs)** Auditing `databento-cme/` showed `COPPER` begins only on October 16, 2026, `PLATINUM` and `COFFEE` contain 12 to 22 unadjusted continuous-series jumps over 5%, and no contract identity or roll calendar is stored. To guarantee verified tradable roll returns across all 12 monthly rounds, the archive uses 16 distinct non-leveraged physical and futures-backed commodity funds (`GLD`, `SLV`, `PPLT`, `PALL`, `CPER`, `USO`, `BNO`, `UNG`, `UGA`, `DBA`, `WEAT`, `CORN`, `SOYB`, `CANE`, `PDBC`, `URA`), excluding `COMT` after catching its unadjusted `-35.4%` December 2026 cash distribution cliff.
- **Events (`pm-registry/`, `pm-bars/KALSHI/`)** Uses Kalshi hourly executable bid/ask bars (`bid_close`/`ask_close` in 2025, `yes_bid_close`/`yes_ask_close` in 2026) with point-in-time eligibility at each cutoff, cash settlement on early resolution, and executable bid exit on open contracts (never inferring fills from last trade). Polymarket `pm-bars` were excluded because CLOB `prices-history` starts November 5, 2026 without executable bid/ask quotes, and `book-features` start in December 2026.

## Run and verify offline

```sh
python3 -B -m defiance_quant_bench.cli picking-verify
python3 -B -m unittest tests/test_long_term_picking.py -v
python3 -B -m defiance_quant_bench.cli picking-demo
```

Preview and run a live 56-call API evaluation (requires explicit budget approval and `--live`), then grade offline and optionally combine with a complete Edition 1 run.

```sh
python3 -B -m defiance_quant_bench.cli picking-run \
  --provider openrouter --model "$MODEL_ID" --effort high

python3 -B -m defiance_quant_bench.cli picking-grade runs/<picking-run-id> \
  --combine-edition1 runs/<edition1-run-id>

python3 -B -m defiance_quant_bench.cli compare --next-edition \
  runs/<ed1-a>:runs/<pick-a> runs/<ed1-b>:runs/<pick-b> \
  --out leaderboard.md --out-json leaderboard.json
```

## Contamination and readiness

Report retrospective scores (`mode = "retrospective"`) separately from prospective forecasts (`mode = "prospective"`). Masking and a vendor cutoff cannot rule out memorization on historical dates. Only label a forecast prospective when the decision was locked before its outcome occurred. See [ForecastBench](https://www.forecastbench.org/about/) and [DatedGPT](https://arxiv.org/abs/2603.11838).
