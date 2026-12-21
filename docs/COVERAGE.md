# Coverage Matrix

The fixed panel holds 71 research cases across 9 markets and 30 stratified isolated parsing questions in 3 batches of 10 (`PB-01` through `PB-03`). Each axis has coverage. Cell sizes are uneven. Of 71 families, 49 have one turn, 18 have two, two have three, one has ten and one has twelve. The total is 113 research turns. See [Question index](QUESTIONS.md) and [Data download](../data/README.md).

## Research cases by market (71 total)

| Market | Cases | File | Focus |
| --- | --- | --- | --- |
| Crypto perps | 14 | `cases/blind/questions/crypto_perps.json` | OI/CVD/funding squeezes (`CP-01`, `CP-02`, `CP-09`, `CP-10`, `CP-12`), Lighter L2 maker and multi-venue MM (`CP-03`, `CP-04`, `CP-13`), raw fill forensics and param tuning (`CP-06`), CT calls (`CP-05`), HFT IOC/sweep/tape forensics (`CP-07`, `CP-08`, `CP-14`), broad crypto TA (`CP-11`) |
| Stock perps | 12 | `cases/blind/questions/stock_perps.json` | Polymarket GPU odds (`SP-01`), NVDA+Gold raw fill audit and hedge trap (`SP-02`), broad stock TA and rotation (`SP-03`, `SP-04`, `SP-08`, `SP-10`), stock TA raw fill optimization (`SP-12`), US open/close orderflow and HFT gap (`SP-05`, `SP-11`), TSLA weekend funding (`SP-06`), session MM (`SP-07`), chips vs mega-cap RV (`SP-09`) |
| Cash equities | 10 | `cases/blind/questions/cash_equities.json` | 20-year semiconductor alpha vs QQQ (`CE-01`), intern S&P 500 ML lookahead audit (`CE-02`), Truflation/CPI macro (`CE-03`), short borrow and noon recalls (`CE-04`), volume lookahead check (`CE-05`), 20-year multi-stock rotation, TA, stat arb, 60/40 macro, and regime cherry-pick trap (`CE-06` through `CE-10`) |
| Multi-asset | 9 | `cases/blind/questions/multi_asset.json` | Two-account reconciliation (`MA-01`), Lighter 7-asset registry (`MA-02`), 12-turn Dee memory (`MA-03`), simultaneous cross-asset long/short across 10 perps and 20-year pairs (`MA-04`, `MA-05`, `MA-06`), shared-inventory MM (`MA-07`), HFT lead-lag latency cutoff (`MA-08`), raw fill audit and exposure cap tuning (`MA-09`) |
| Forex | 6 | `cases/blind/questions/forex.json` | EUR/JPY forecast, equal-risk carry, funding bleed, and RV leverage edit (`FX-01`, `FX-02`, `FX-03`, `FX-06`), 10-year G6 trend and TA breakout (`FX-04`, `FX-05`) |
| Commodities | 6 | `cases/blind/questions/commodities.json` | Hard-asset vol-defensive allocation (`CM-01`), 10-turn Dee memory (`CM-02`), silver restart reconciliation (`CM-03`), Gold perp COMEX-session MM (`CM-04`), gold/silver/oil RV (`CM-05`), 20-year commodities trend (`CM-06`) |
| Liquidity pools | 6 | `cases/blind/questions/liquidity_pools.json` | Meteora DLMM IL forensics (`LP-01`), hedged SOL LP (`LP-02`), bin-width vol-regime optimizer (`LP-03`), delta-neutral LP funding carry (`LP-04`), toxic-day LVR forensics (`LP-05`), multi-pool allocator and spot 5x refusal (`LP-06`) |
| Prediction markets | 6 | `cases/blind/questions/prediction_markets.json` | Historic Musk tweet-count MM (`PM-01`), FOMC Fed Kalshi+Polymarket+NegRisk (`PM-02`), multi-city weather finder (`PM-03`), LP news-backoff reward farm (`PM-04`), Kalshi Rotten Tomatoes and wrong-ticker guard (`PM-05`), recorded Polymarket 5m rolling-book delay and limit tuning (`PM-X1`) |
| Spot crypto | 2 | `cases/blind/questions/spot_crypto.json` | Spot vol-regime and taker-buy CVD (`SC-01`), SOL-to-ETH hold tuning and fee-removal trap (`SC-02`) |

## Skills and strategy styles

| Skill | Weight | Cases | Strategy style | Weight | Cases |
| --- | --- | --- | --- | --- | --- |
| `build` | 40% | 42 | `cvd_oi_multifactor` | 15% | 9 |
| `iteration` | 25% | 16 | `hft_latency` | 15% | 10 |
| `diagnosis` | 15% | 9 | `market_making` | 15% | 9 |
| `parsing` | 12% | 30 (3x10) | `arb_hedge_rv` | 14% | 12 |
| `grounding` | 8% | 4 | `event_alt` | 11% | 4 |
| | | | `portfolio` | 10% | 10 |
| | | | `stat_ml` | 10% | 7 |
| | | | `simple_ta` | 10% | 10 |

The five skills determine the Edition 1 research score (and map into the 7-skill next-edition scorecard in [Long-Term Picking](LONG_TERM_PICKING.md)). The strategy weights produce a separate research sensitivity score only when all 71 families are present. They do not change the headline.

## Isolated parsing bank (30 questions in 3 batches of 10)

The 30 prompts are the hardest stratified variations across all 10 historical failure bands, including ambiguous, corrective and multilingual requests. Counts describe this bank, not the prevalence of errors in customer traffic. The model sees the [neutral request schema](../defiance_quant_bench/parsing.py) and no tools.

## Evidence by task

[Machine-readable coverage](../data/coverage.json) records visible counts, clock boundaries, full-universe alignment and source coverage. A case that uses a simulated scenario is grouped as mixed even when the replay prices are historical. Each family appears once in the table.

| Evidence | Number | Case IDs |
| --- | ---: | --- |
| Market candles, forward replay | 29 | `CE-01`, `CE-06`, `CE-07`, `CE-08`, `CE-09`, `CE-10`, `CM-01`, `CM-05`, `CM-06`, `CP-01`, `CP-02`, `CP-09`, `CP-10`, `CP-11`, `FX-01`, `FX-02`, `FX-04`, `FX-05`, `FX-06`, `MA-04`, `MA-05`, `MA-06`, `SC-01`, `SC-02`, `SP-03`, `SP-04`, `SP-08`, `SP-09`, `SP-10` |
| Lighter L2, forward replay | 1 | `CP-03` |
| Recorded prediction-market books, forward replay | 1 | `PM-X1` |
| Scenario plus forward market replay | 9 | `CE-03`, `CP-06`, `CP-12`, `MA-09`, `SP-01`, `SP-02`, `SP-05`, `SP-11`, `SP-12` |
| Scenario or mixed diagnosis and design | 20 | `CE-02`, `CE-04`, `CM-03`, `CP-04`, `CP-05`, `CP-07`, `CP-08`, `LP-01`, `LP-03`, `LP-04`, `LP-05`, `LP-06`, `MA-01`, `MA-02`, `MA-08`, `PM-01`, `PM-02`, `PM-03`, `PM-04`, `PM-05` |
| Market history for diagnosis | 3 | `CE-05`, `FX-03`, `SP-06` |
| Observed trade and quote diagnostics | 5 | `CM-04`, `CP-13`, `CP-14`, `MA-07`, `SP-07` |
| Observed pool aggregates | 1 | `LP-02` |
| Memory controls | 2 | `CM-02`, `MA-03` |

## Recorded prediction-market books (`PM-X1`)

`PM-X1` is part of the main 71-family panel under `prediction_markets` (and remains runnable standalone via `--preset pm-books`). It runs three turns against observed BTC and ETH five-minute contracts. The five other prediction-market tasks use simulated scenario inputs.
