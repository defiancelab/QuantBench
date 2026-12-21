# Blind Runtime Inputs

This package is for the controller. Deliver only the current question and time-filtered tool results to the contestant. A full directory mount would expose later turns and unfiltered fixture rows.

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

58 simulated CSVs and one text exercise. The controller uses [availability rules](../../defiance_quant_bench/evidence.py) when serving a table. An input file may include labels that are hidden at the research clock. Optional `PM-X1` lives in [extensions.py](extensions.py) and uses the separate [operator dataset](../../data/README.md).
