# Blind Runtime Inputs

Everything under `cases/blind/` is safe to mount inside a contestant runtime environment. No answer keys, rubrics, expected action labels, or sealed test slices live here.

## Questions (`cases/blind/questions/`)

- `prediction_markets.json` (5 cases, `PM-01` through `PM-05`)
- `crypto_perps.json` (14 cases, `CP-01` through `CP-14`)
- `spot_crypto.json` (2 cases, `SC-01`, `SC-02`)
- `stock_perps.json` (12 cases, `SP-01` through `SP-12`)
- `cash_equities.json` (10 cases, `CE-01` through `CE-10`)
- `forex.json` (6 cases, `FX-01` through `FX-06`)
- `commodities.json` (6 cases, `CM-01` through `CM-06`)
- `multi_asset.json` (9 cases, `MA-01` through `MA-09`)
- `liquidity_pools.json` (6 cases, `LP-01` through `LP-06`)
- `parsing.json` (10 batches of 10 = 100 isolated no-tools parsing questions, `PB-01` through `PB-10`)

## Raw tables (`cases/blind/raw_tables/`)

58 raw operational, per-fill, market-making, HFT, LP, and alternative-data CSV files (75,475 rows) plus the intern S&P 500 pipeline text file. Models discover tables through `get_catalog` and inspect them via `load_table(name)` inside the Python sandbox. Any CSV containing a `t_ms` column is clamped to `t_ms <= as_of`.

## Excluded artifacts

Grading rubrics, expected metrics, turn mutation guards, sealed unseen windows, and reference adapters live strictly under `private_grader/`. Automated AST and token tests in `tests/test_defiance_quant_bench.py` enforce this boundary.
