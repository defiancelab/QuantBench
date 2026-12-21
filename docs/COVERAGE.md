# Coverage Matrix

Edition 1 holds 70 research cases across 9 markets and 100 isolated parsing questions in 10 batches of 10 (`PB-01` through `PB-10`). Every skill, strategy style, and market cell is covered and verified against both gold references and broken negative controls.

## Research cases by market (70 total)

| Market | Cases | File | Focus |
| --- | --- | --- | --- |
| Crypto perps | 14 | `cases/blind/questions/crypto_perps.json` | OI/CVD/funding squeezes (`CP-01`, `CP-02`, `CP-09`, `CP-10`, `CP-12`), Lighter L2 maker and multi-venue MM (`CP-03`, `CP-04`, `CP-13`), raw fill forensics and param tuning (`CP-06`), CT calls (`CP-05`), HFT IOC/sweep/tape forensics (`CP-07`, `CP-08`, `CP-14`), broad crypto TA (`CP-11`) |
| Stock perps | 12 | `cases/blind/questions/stock_perps.json` | Polymarket GPU odds (`SP-01`), NVDA+Gold raw fill audit and hedge trap (`SP-02`), broad stock TA and rotation (`SP-03`, `SP-04`, `SP-08`, `SP-10`), stock TA raw fill optimization (`SP-12`), US open/close orderflow and HFT gap (`SP-05`, `SP-11`), TSLA weekend funding (`SP-06`), session MM (`SP-07`), chips vs mega-cap RV (`SP-09`) |
| Cash equities | 10 | `cases/blind/questions/cash_equities.json` | 20-year semiconductor alpha vs QQQ (`CE-01`), intern S&P 500 ML lookahead audit (`CE-02`), Truflation/CPI macro (`CE-03`), short borrow and noon recalls (`CE-04`), volume lookahead check (`CE-05`), 20-year multi-stock rotation, TA, stat arb, 60/40 macro, and regime cherry-pick trap (`CE-06` through `CE-10`) |
| Multi-asset | 9 | `cases/blind/questions/multi_asset.json` | Two-account reconciliation (`MA-01`), Lighter 7-asset registry (`MA-02`), 12-turn Dee memory (`MA-03`), simultaneous cross-asset long/short across 10 perps and 20-year pairs (`MA-04`, `MA-05`, `MA-06`), shared-inventory MM (`MA-07`), HFT lead-lag latency cutoff (`MA-08`), raw fill audit and exposure cap tuning (`MA-09`) |
| Forex | 6 | `cases/blind/questions/forex.json` | EUR/JPY forecast, equal-risk carry, funding bleed, and RV leverage edit (`FX-01`, `FX-02`, `FX-03`, `FX-06`), 10-year G6 trend and TA breakout (`FX-04`, `FX-05`) |
| Commodities | 6 | `cases/blind/questions/commodities.json` | Hard-asset vol-defensive allocation (`CM-01`), 10-turn Dee memory (`CM-02`), silver restart reconciliation (`CM-03`), Gold perp COMEX-session MM (`CM-04`), gold/silver/oil RV (`CM-05`), 20-year commodities trend (`CM-06`) |
| Liquidity pools | 6 | `cases/blind/questions/liquidity_pools.json` | Meteora DLMM IL forensics (`LP-01`), hedged SOL LP (`LP-02`), bin-width vol-regime optimizer (`LP-03`), delta-neutral LP funding carry (`LP-04`), toxic-day LVR forensics (`LP-05`), multi-pool allocator and spot 5x refusal (`LP-06`) |
| Prediction markets | 5 | `cases/blind/questions/prediction_markets.json` | Historic Musk tweet-count MM (`PM-01`), FOMC Fed Kalshi+Polymarket+NegRisk (`PM-02`), multi-city weather finder (`PM-03`), LP news-backoff reward farm (`PM-04`), Kalshi Rotten Tomatoes and wrong-ticker guard (`PM-05`) |
| Spot crypto | 2 | `cases/blind/questions/spot_crypto.json` | Spot vol-regime and taker-buy CVD (`SC-01`), SOL-to-ETH hold tuning and fee-removal trap (`SC-02`) |

## Skills and strategy styles

| Skill | Weight | Cases | Strategy style | Weight | Cases |
| --- | --- | --- | --- | --- | --- |
| `build` | 40% | 42 | `cvd_oi_multifactor` | 15% | 9 |
| `iteration` | 25% | 15 | `hft_latency` | 15% | 9 |
| `diagnosis` | 15% | 9 | `market_making` | 15% | 9 |
| `parsing` | 12% | 100 (10x10) | `arb_hedge_rv` | 14% | 12 |
| `grounding` | 8% | 4 | `event_alt` | 11% | 4 |
| | | | `portfolio` | 10% | 10 |
| | | | `stat_ml` | 10% | 7 |
| | | | `simple_ta` | 10% | 10 |

## Isolated parsing bank (100 questions in 10 batches of 10)

All 100 parsing prompts (`P001` through `P100`) live in `cases/blind/questions/parsing.json` across 10 themed batches (`PB-01` through `PB-10`), built from real failure logs in `GLM-PARSING-BENCHMARK-QUERIES-2026-12-20.md`, `BENCHMARK-FAILURE-REGISTRY-2026-12-20.md`, `CRYPTO-WAVE2-ROUNDS7-10-REPORT.md`, `CSQ-FAILURE-LOG-AND-CONVERGENCE-REPORT.md`, and `DEE-8H-REVIEW-2026-12-20/grader/latest-errors.jsonl`.
