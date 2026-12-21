# Blind Runtime Questions and Raw Tables

Everything under `cases/blind/` is safe to mount inside a contestant runtime environment.

## Questions by category (`cases/blind/questions/`)

Edit questions directly in these JSON files. Every prompt is written in natural trader language with zero answer keys, zero raw table-name hints, and zero grading rubrics:

- `questions/prediction_markets.json` (12 cases: `PM-01` through `PM-12`)
- `questions/crypto_perps.json` (12 cases: `CP-01` through `CP-12`)
- `questions/stock_perps.json` (6 cases: `SP-01` through `SP-06`)
- `questions/cash_equities.json` (5 cases: `CE-01` through `CE-05`)
- `questions/spot_crypto.json` (4 cases: `SC-01` through `SC-04`)
- `questions/forex.json` (3 cases: `FX-01` through `FX-03`)
- `questions/commodities.json` (3 cases: `CM-01` through `CM-03`, including 10-turn memory)
- `questions/multi_asset.json` (3 cases: `MA-01` through `MA-03`, including 12-turn memory)
- `questions/liquidity_pools.json` (2 cases: `LP-01`, `LP-02`)
- `questions/parsing.json` (40 isolated no-tools parsing cases: `P01` through `P40`)

## Raw row-level tables (`cases/blind/raw_tables/`)

44 raw operational and alt-data CSVs (48,135 rows) plus the intern S&P 500 pipeline file. Zero pre-computed summaries or editorial verdicts. Models discover table names through `get_catalog` and run Python analytics (`load_table(name)`) inside the sandbox to compute aggregates, lags, markouts, missing rows, and reconciliations themselves.

## What must NEVER live here

- Grading rubrics, expected metrics, fatal phrases, or `read_only` turn labels.
- Sealed unseen windows or post-cutoff slices.
- Gold reference solutions or broken negative controls.

All grader-only artifacts live separately in `private_grader/`, which is never imported by `defiance_quant_bench.runner` or `defiance_quant_bench.sandbox` and is guarded by automated anti-leakage tests in `tests/test_defiance_quant_bench.py`.
