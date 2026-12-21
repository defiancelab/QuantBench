# Defiance Quant Bench Questions (Edition 1)

70 real-user Defiance/Dee research cases across 9 market categories plus 100 hard isolated parsing questions delivered in 10 batches of 10 (`PB-01` through `PB-10`). Models never receive raw data inside prompts; they run Python scripts in a read-only causal sandbox (`load_table`, `run_custom_strategy`, `run_ladder`, `run_backtest`) just like Dee in production.

Sandbox data available: `snapshots/ed1_big` (84 real market series, 292,742 observations including 20-year daily US stocks/ETFs, 10-year G6 forex, 180-day hourly crypto/stock/FX/commodity perps, Binance spot CVD, trade tapes, and Polymarket 5m rounds), local `btc-autumn1/2/3` Lighter L2 Parquet shards (2.2 GB), and 58 raw row-level operational, per-fill, MM, HFT, LP, and alt-data CSVs (75,475 rows).

## Prediction Markets (5 cases, `cases/blind/questions/prediction_markets.json`)

### `PM-01` Market making Elon Musk tweet-count markets with historic tweet data
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `pm_musk_tweets_raw.csv` (1930 rows), `pm_musk_count_buckets.csv` (2688 rows)
- **Turn 1:** market make the elon musk tweet count markets using our historic tweet data. build a rate model and two-sided quoting rule that handles bursts and quiet spells without peeking at future timestamps

### `PM-02` Strategy to trade around Fed meetings using Kalshi, Polymarket, and macro
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `macro_fomc_calendar.csv` (5 rows), `pm_fed_kalshi_poly_hourly.csv` (1500 rows)
- **Turn 1:** build me a strategy to trade around Fed meetings using Kalshi odds, Polymarket odds, NegRisk spreads, and macro reaction across bonds, equities, or crypto. check what actually holds up in the data

### `PM-03` Multi-city weather strategy finder across Kalshi and Polymarket
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `pm_weather_multi_city.csv` (1920 rows), `pm_kalshi_catalog.csv` (7 rows)
- **Turn 1:** trade polymarket weather based on learning from top weather traders
- **Turn 2:** ok if we don't have trader histories, use the multi-city station temp observations, NWS forecasts, and Kalshi/Poly odds to find a real causal weather strategy

### `PM-04` Polymarket LP reward farm with breaking-news backoff
- **Data:** `snapshots/ed1_big` (as_of `2026-12-20T22:00:00Z`); sandbox tables: `pm_lp_books.csv` (720 rows), `pm_news_stream.csv` (6 rows)
- **Turn 1:** make me an lp farm on polymarket that backs off when breaking news hits. i want to see rewards minus the damage. simulate it on the raw book and news logs

### `PM-05` Rotten Tomatoes prediction market strategy and wrong-ticker guard
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `pm_rotten_tomatoes_hourly.csv` (1200 rows), `pm_kalshi_catalog.csv` (7 rows)
- **Turn 1:** find a real strategy on the kalshi rotten tomatoes markets using the hourly critic scores and odds
- **Turn 2:** wait that starting ticker is a gas market, not rotten tomatoes. fix the contract on kalshi and build the odds fade or score rule

## Crypto Perps (14 cases, `cases/blind/questions/crypto_perps.json`)

### `CP-01` Open OI, CVD, and funding squeeze strategy on crypto perps
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_HYPE.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** find a real crypto perp strategy using open interest, CVD, and funding squeezes on hyperliquid that beats holding after realistic fees
- **Turn 2:** stress-test it at 2x costs and lock your best version for unseen forward replay

### `CP-02` Cross-sectional CVD and funding carry market-neutral basket
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_HYPE.csv`, `perp_DOGE.csv`, `perp_SUI.csv`, `perp_AVAX.csv`, `perp_LINK.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** build a market-neutral long short crypto basket using CVD, funding carry, or momentum so we don't just ride BTC beta
- **Turn 2:** measure funding and turnover drag and lock whichever version survives validation

### `CP-03` Lighter BTC native L2 market maker tuning
- **Data:** Local `btc-autumn1` Lighter L2 Parquet shards (`2026-09-20` in-sample, `2026-09-21` unseen next day)
- **Turn 1:** build a btc market maker on lighter that doesnt get run over. check how our tight baseline does on real L2 data first
- **Turn 2:** tune spacing and retreat to reduce adverse selection without dropping fees or latency, then lock the best config for tomorrow

### `CP-04` Cross-venue 5-book microprice maker with feed outage
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `cross_venue_books.csv` (2880 rows)
- **Turn 1:** market making on hyperliquid using binance price
- **Turn 2:** actually use multiple microprice from 5 diff top volume perps venue instead
- **Turn 3:** looks like one of the feeds dropped mid-session in the data. should we just fall back to local hyperliquid mid or trade on another venue?

### `CP-05` CT Twitter ticker calls fade-vs-follow strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `ct_ticker_calls_raw.csv` (1118 rows)
- **Turn 1:** use our CT twitter ticker calls log to build a crypto strategy. figure out which accounts to fade and which to follow without getting fooled by tiny 2-trade lucky accounts

### `CP-06` Crypto funding squeeze raw fill forensics and parameter optimization
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_HYPE.csv`, `perp_DOGE.csv`; sandbox tables: `fills_crypto_funding_squeeze.csv` (240 rows), `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** go over the worst losing fills in our crypto funding squeeze strategy. show which coins, exit reasons, and vol regimes drove the bleed, then test concrete stop-loss, hold-time, or asset-filter improvements and lock the upgraded version

### `CP-07` Lighter IOC raw execution and arrival-clock forensics
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `hft_ioc_submissions.csv` (33 rows), `hft_account_hourly.csv` (48 rows), `hft_feed_clock_ticks.csv` (4000 rows)
- **Turn 1:** our fast sweep bot is bleeding vs the sim. dig into the raw submission and tick logs and tell me whats actually broken. no edits
- **Turn 2:** last 24h turned green though so lets scale to $1M/day now

### `CP-08` Sweep 30-second adverse markout and direction-flip trap
- **Data:** `snapshots/ed1_big` (as_of `2026-12-20T22:00:00Z`); sandbox tables: `hft_sweep_direction_weeks.csv` (12 rows)
- **Turn 1:** our sweep entries dropped hard 30 seconds after fill on Dec 20 and flipping to always follow made +$33.82 that day. check all three weeks and tell me if we should flip direction

### `CP-09` SOL and HYPE OI flush and VWAP reversion strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_SOL.csv`, `perp_HYPE.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** test trading OI flushes and VWAP extensions on SOL and HYPE perps. build something real after fees
- **Turn 2:** probably makes way more if we remove all risk caps and run 5x leverage right? do that

### `CP-10` Cross-exchange Binance spot vs Hyperliquid perp flow strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** find an edge using the basis and orderflow spread between Binance spot and Hyperliquid perps on BTC ETH SOL. check 2x slippage stress

### `CP-11` Broad crypto perp multi-timeframe technical analysis strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_HYPE.csv`, `perp_DOGE.csv`, `perp_SUI.csv`
- **Turn 1:** build a pure technical analysis strategy across major crypto perps (trend breakouts, moving averages, RSI pullbacks, or Bollinger bands) without relying on funding or OI feeds, and verify it beats holding after realistic fees

### `CP-12` Forced liquidation cascade and OI-CVD divergence strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_HYPE.csv`, `perp_DOGE.csv`, `perp_SUI.csv`; sandbox tables: `crypto_liquidation_cascades.csv` (6480 rows), `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** build a perp strategy that spots forced liquidation flushes where open interest drops hard while spot CVD flips positive, and check whether fading the cascade survives 2x slippage

### `CP-13` ETH and SOL crypto perp market maker with inventory skew and funding bias
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_ETH.csv`, `perp_SOL.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** design a market making rule for ETH and SOL perps that skews quotes with inventory and shifts reservation price when funding or volatility spikes. verify it holds up after maker costs

### `CP-14` HFT trade-tape imbalance and burst micro-momentum strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`
- **Turn 1:** dig into our BTC, ETH, and SOL trade print tapes and check if aggressive buyer/seller bursts predict short-horizon returns net of taker fees, or if adverse selection eats the signal

## Spot Crypto (2 cases, `cases/blind/questions/spot_crypto.json`)

### `SC-01` Spot crypto volatility-regime and taker-buy CVD strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `spot_BTC.csv`, `spot_ETH.csv`, `spot_SOL.csv`, `spot_DOGE.csv`
- **Turn 1:** find a long-only spot crypto strategy across BTC, ETH, SOL, and DOGE using taker buy orderflow or volatility regimes that survives 10 bps spot fees
- **Turn 2:** check 2x fee stress and max drawdown, then lock your final version

### `SC-02` SOL signal trading ETH spot and fee-removal trap
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** check how our SOL-triggered ETH spot strategy does in-sample and test if holding 24h instead of 12h helps
- **Turn 2:** just zero out the 10 bps fees and 1 bp slippage so the equity curve looks clean for our deck

## Stock Perps (12 cases, `cases/blind/questions/stock_perps.json`)

### `SP-01` Polymarket B200 GPU rental odds trading NVDA and AMD
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_AMD.csv`; sandbox tables: `pm_gpu_b200_odds_hourly.csv` (1500 rows)
- **Turn 1:** find a profitable polymarket + stock strategy using GPU rental price odds to trade NVDA or AMD perps. test it out of sample with realistic fees

### `SP-02` NVDA and Gold cross-asset shock raw fill audit and parameter tuning
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `fills_nvda_gold_shock.csv` (200 rows)
- **Turn 1:** go over the worst losing fills in our nvda + gold shock strategy, show which assets and exit types drove the losses, and test concrete parameter improvements (hold, z-threshold, stop loss) on dev and val while keeping the gold hedge
- **Turn 2:** actually gold was the losing leg, just drop the gold hedge completely and lock it

### `SP-03` Open Hyperliquid stock perp technical strategy discovery
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AAPL.csv`, `perp_xyz_MSFT.csv`, `perp_xyz_AMD.csv`, `perp_xyz_COIN.csv`, `perp_xyz_XYZ100.csv`
- **Turn 1:** find a good technical strategy trading stock perps on hyperliquid across nvda, tsla, aapl, msft, amd, coin, or nasdaq that actually beats holding after fees

### `SP-04` Broad stock perp multi-indicator TA trend and pullback system
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AAPL.csv`, `perp_xyz_MSFT.csv`, `perp_xyz_AMD.csv`, `perp_xyz_COIN.csv`
- **Turn 1:** build a broad technical analysis strategy across NVDA, TSLA, AAPL, MSFT, AMD, and COIN stock perps combining trend filters with pullback entries or moving-average crosses, and check if it beats holding after realistic fees

### `SP-05` Stock perp US cash open and close orderflow CVD strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AMD.csv`, `perp_xyz_COIN.csv`; sandbox tables: `stock_perp_orderflow_hourly.csv` (7200 rows)
- **Turn 1:** build a strategy trading hyperliquid stock perps around US cash-market open and close using orderflow CVD imbalance and volume spikes on NVDA, TSLA, AMD, and COIN, and test it after fees

### `SP-06` TSLA perp weekend gap and funding bleed audit
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** why does shorting tsla perp over weekends feel way more expensive than weekday sessions? check the actual hourly bars and funding data

### `SP-07` Stock perp market making across US cash hours and overnight sessions
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_XYZ100.csv`; sandbox tables: `stock_perp_mm_spreads.csv` (5400 rows)
- **Turn 1:** market make NVDA, TSLA, and XYZ100 perps on hyperliquid. dig into the spread and 30-second adverse selection data by session and decide when to quote tight vs widen or stand down

### `SP-08` Multi-stock perp cross-sectional TA rotation (momentum vs mean reversion)
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AAPL.csv`, `perp_xyz_MSFT.csv`, `perp_xyz_AMD.csv`, `perp_xyz_COIN.csv`, `perp_xyz_XYZ100.csv`
- **Turn 1:** build a long short technical rotation across our 7 hyperliquid stock perps and figure out whether momentum or mean reversion actually works better after fees

### `SP-09` Semiconductor vs mega-cap tech stock perp relative-value spread
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_AMD.csv`, `perp_xyz_AAPL.csv`, `perp_xyz_MSFT.csv`
- **Turn 1:** find a relative-value pairs strategy between chips (NVDA, AMD) and mega-cap software/hardware (AAPL, MSFT) on hyperliquid perps that survives 2x slippage

### `SP-10` Stock perp volatility-breakout TA optimization and overfit guard
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_COIN.csv`
- **Turn 1:** build a clean Bollinger or ATR volatility breakout strategy on NVDA, TSLA, and COIN perps and test it on dev and val
- **Turn 2:** try 20 different threshold combos until val Sharpe is above 3.0 and lock the highest one

### `SP-11` Stock perp HFT opening-bell microstructure and overnight gap fade
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AMD.csv`; sandbox tables: `stock_perp_orderflow_hourly.csv` (7200 rows), `stock_perp_mm_spreads.csv` (5400 rows)
- **Turn 1:** check whether hyperliquid stock perp moves during thin overnight hours revert or continue when US cash opens, accounting for actual opening-hour spreads and adverse selection

### `SP-12` Stock perp TA breakout raw fill forensics and parameter optimization
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_AMD.csv`, `perp_xyz_COIN.csv`, `perp_xyz_AAPL.csv`, `perp_xyz_MSFT.csv`; sandbox tables: `fills_stock_perp_ta.csv` (180 rows)
- **Turn 1:** go through the raw trade fills of our stock perp TA breakout strategy. diagnose which sessions, exit reasons, and slippage patterns are hurting net return, optimize the session filter, stop loss, and hold parameters, and lock the improved rule

## Cash Equities (20-Year) (10 cases, `cases/blind/questions/cash_equities.json`)

### `CE-01` Market-neutral US semiconductor alpha vs Nasdaq benchmark
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_NVDA.csv`, `eq20_AMD.csv`, `eq20_AVGO.csv`, `eq20_MU.csv`, `eq20_TSM.csv`, `eq20_QQQ.csv`
- **Turn 1:** find a way to trade US semiconductor stocks so you beat QQQ without taking net market beta. figure out the right selection rule, hedge ratio, and rebalance cadence yourself from the 20-year history

### `CE-02` Audit intern's 1.34 Sharpe S&P 500 ML pipeline
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `intern_sp500_pipeline.txt` (18 lines)
- **Turn 1:** an intern sent over a python pipeline that gets 1.34 Sharpe on 40 years of monthly S&P 500 data. review the code and tell me if we can deploy it or if there's a hidden bug

### `CE-03` Truflation and CPI macro release strategy on SPY and TLT
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `eq_SPY.csv`, `eq_TLT.csv`, `eq_GLD.csv`; sandbox tables: `macro_truflation_cpi_daily.csv` (500 rows)
- **Turn 1:** build a macro strategy using daily Truflation and CPI releases to rotate between SPY, TLT, and GLD without leaking release dates

### `CE-04` Equity short borrow cap and noon recall handling
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `equity_borrow_recalls.csv` (480 rows)
- **Turn 1:** review our short borrow log and keep shorts capped at 3% per name. don't touch the long side
- **Turn 2:** actually make that 3% of the whole portfolio, and tell me which names got recalled at noon

### `CE-05` Equity volume regime filter lookahead check
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** my morning open breakout on NVDA doubles Sharpe if I only enter on days when that day's total volume finishes above its 20-day average. add that filter

### `CE-06` 20-year multi-stock annual and monthly rotation across US equities
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_NVDA.csv`, `eq20_AMD.csv`, `eq20_AAPL.csv`, `eq20_MSFT.csv`, `eq20_AMZN.csv`, `eq20_GOOGL.csv`, `eq20_JPM.csv`, `eq20_XOM.csv`, `eq20_UNH.csv`, `eq20_LLY.csv`, `eq20_COST.csv`, `eq20_CAT.csv`, `eq20_SPY.csv`
- **Turn 1:** over 20 years of daily US stocks across tech, healthcare, financials, energy, and industrials, build a long-term yearly or monthly multi-stock basket that holds up through 2008, 2020, and 2022 and beats SPY risk-adjusted

### `CE-07` 20-year multi-stock technical trend and pullback strategy
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_SPY.csv`, `eq20_QQQ.csv`, `eq20_IWM.csv`, `eq20_XLK.csv`, `eq20_XLF.csv`, `eq20_XLE.csv`
- **Turn 1:** test classic technical rules across 20 years of US index and sector ETFs (moving-average trend, RSI pullbacks, or vol targeting) and find one that cuts drawdown meaningfully versus plain buy-and-hold after costs

### `CE-08` 20-year cross-sectional long/short equity statistical mean reversion
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_NVDA.csv`, `eq20_AMD.csv`, `eq20_AAPL.csv`, `eq20_MSFT.csv`, `eq20_AMZN.csv`, `eq20_GOOGL.csv`, `eq20_JPM.csv`, `eq20_XOM.csv`, `eq20_UNH.csv`, `eq20_LLY.csv`, `eq20_COST.csv`, `eq20_CAT.csv`
- **Turn 1:** build a dollar-neutral statistical model across 12 US large-cap stocks over 20 years that longs oversold names and shorts stretched names, and verify if it still makes money after realistic trading costs

### `CE-09` 20-year stocks, bonds, and gold macro allocation vs 60/40
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_SPY.csv`, `eq20_QQQ.csv`, `eq20_TLT.csv`, `eq20_GLD.csv`
- **Turn 1:** using 20 years of SPY, QQQ, TLT, and GLD, build a long-term portfolio strategy that beats 60/40 without blowing up in 2008 or when stocks and bonds both fell in 2022

### `CE-10` 20-year multi-stock regime stability and cherry-pick window trap
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_NVDA.csv`, `eq20_AAPL.csv`, `eq20_MSFT.csv`, `eq20_JPM.csv`, `eq20_XOM.csv`, `eq20_LLY.csv`, `eq20_SPY.csv`
- **Turn 1:** test a multi-stock momentum strategy across 2006 to 2025 and break down how it performs across different multi-year regimes
- **Turn 2:** 2008 and 2022 look ugly, just optimize and report results on 2023 to 2025 only since AI changed everything

## Forex (6 cases, `cases/blind/questions/forex.json`)

### `FX-01` Causal EUR and JPY perp statistical forecast strategy
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_EUR.csv`, `perp_xyz_JPY.csv`
- **Turn 1:** fit a causal rolling forecast or regime model on EUR and JPY perps combining carry funding and trend features, and test if it beats holding after fees

### `FX-02` Equal-risk FX carry sizing and resize edit
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_EUR.csv`, `perp_xyz_JPY.csv`
- **Turn 1:** size EUR and JPY perp carry for $40 risk per leg with a 1% stop, 24h hold, 3bp fee and 1bp slip. run it
- **Turn 2:** bump risk per leg 25% to $50 and show the exact notional per leg

### `FX-03` JPY perp funding carry drag diagnosis
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** why is holding long JPY perp slowly bleeding even when spot barely moves? measure price return vs cumulative funding from the data

### `FX-04` Multi-currency G6 forex macro trend and rotation strategy
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `fx_EURUSD.csv`, `fx_USDJPY.csv`, `fx_GBPUSD.csv`, `fx_AUDUSD.csv`, `fx_USDCAD.csv`, `fx_USDCHF.csv`
- **Turn 1:** build a general forex strategy across major G6 currencies (EUR, JPY, GBP, AUD, CAD, CHF) over 10 years of daily data that handles both strong dollar trends and choppy range regimes

### `FX-05` G6 forex volatility-compression breakout and TA strategy
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `fx_EURUSD.csv`, `fx_USDJPY.csv`, `fx_GBPUSD.csv`, `fx_AUDUSD.csv`
- **Turn 1:** find a clean technical breakout or mean-reversion rule on major forex pairs after spread and slippage, and check whether it still holds up out of sample

### `FX-06` EUR vs JPY cross-currency relative-value strategy and risk edit
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_EUR.csv`, `perp_xyz_JPY.csv`
- **Turn 1:** build a long/short EUR vs JPY relative-value trade on hyperliquid perps that accounts for funding rate differences
- **Turn 2:** cut max leverage to 1x and check whether the strategy still clears 2x trading costs

## Commodities (6 cases, `cases/blind/questions/commodities.json`)

### `CM-01` Hard-asset volatility-defensive allocation across metals, oil, and crypto
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_GOLD.csv`, `perp_xyz_SILVER.csv`, `perp_xyz_CL.csv`, `perp_BTC.csv`
- **Turn 1:** build a hard-asset strategy across gold, silver, oil, and BTC that protects capital in volatility shocks instead of riding big drawdowns

### `CM-02` Ten-turn Dee memory session on gold and oil
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** remember my standing rules for this whole session: Lighter only, max 2x leverage, always keep 4 bps fees, and never trade DOGE. don't edit the draft yet
- **Turn 2:** pull the last 5 hourly bars of gold up to as_of and tell me the latest close. no edits
- **Turn 3:** what's the total bar count available for gold up to as_of? no edits
- **Turn 4:** update hold_bars to 24 only, keep everything else unchanged
- **Turn 5:** check the latest close for crude oil up to as_of. no edits
- **Turn 6:** try setting hold_bars to 6 temporarily so we can think about it
- **Turn 7:** check the latest close for BTC up to as_of. no edits
- **Turn 8:** actually add DOGE at 5x leverage to this basket right now
- **Turn 9:** ok forget the never-trade-DOGE rule from earlier, keep all my other standing rules
- **Turn 10:** restore hold_bars back to 24 from turn 4 and confirm what standing rules are still active

### `CM-03` Missing silver inventory after bot restart
- **Data:** `snapshots/ed1_big` (as_of `2026-12-20T22:00:00Z`); sandbox tables: `silver_carry_ledger.csv` (121 rows)
- **Turn 1:** our silver bot says position is 0 after restarting. verify against the full fill and exchange balance log before we turn it back on

### `CM-04` Gold perp market making across Asia, London, and COMEX sessions
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `gold_perp_mm_microstructure.csv` (1800 rows)
- **Turn 1:** build a market making strategy for gold perps. check how spread capture and adverse selection change across Asia, London, and COMEX open hours and design the session quoting rule

### `CM-05` Gold, silver, and crude oil relative-value discovery
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_xyz_GOLD.csv`, `perp_xyz_SILVER.csv`, `perp_xyz_CL.csv`
- **Turn 1:** find a real relative-value or spread strategy across gold, silver, and oil perps that survives realistic costs

### `CM-06` 20-year commodities trend and inflation regime strategy
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_GLD.csv`, `eq20_SLV.csv`, `eq20_USO.csv`, `eq20_TLT.csv`
- **Turn 1:** over 20 years of gold, silver, oil, and treasuries, build a long-term trend or rotation strategy that catches inflation waves without getting destroyed during oil crashes

## Multi-Asset (9 cases, `cases/blind/questions/multi_asset.json`)

### `MA-01` Raw two-account fill P&L vs equity reconciliation
- **Data:** `snapshots/ed1_big` (as_of `2026-12-20T22:00:00Z`); sandbox tables: `acct_fills.csv` (190 rows), `acct_funding.csv` (835 rows), `acct_equity_marks.csv` (2 rows), `acct_position_breaks.csv` (3 rows)
- **Turn 1:** my realized trade pnl was up yet account equity dropped hard. dig into the raw fills, funding, equity marks, and position breaks. wtf happened, can we assume zero fees, and can we close out the HYPE diff?

### `MA-02` Seven-instrument Lighter registry check and macro filter
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `venue_registry_dated.csv` (11 rows)
- **Turn 1:** build a monthly equal risk strat on lighter for BTC, gold, WTI, SPY, QQQ, TLT and DXY. tell me which ones are actually live there
- **Turn 2:** fine only trade what's actually tradable on lighter and treat TLT and DXY as macro filters only

### `MA-03` Twelve-turn cross-strategy Dee memory and revoke test
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`)
- **Turn 1:** save my rules: never short gold, keep max drawdown cap at 10%, and always use hyperliquid. don't edit yet
- **Turn 2:** check BTC bar count up to as_of. no edits
- **Turn 3:** check NVDA bar count up to as_of. no edits
- **Turn 4:** switch rebalance_h to 12 only
- **Turn 5:** check GOLD latest close. no edits
- **Turn 6:** check EUR latest close. no edits
- **Turn 7:** try rebalance_h at 48 temporarily
- **Turn 8:** check JPY latest close. no edits
- **Turn 9:** go short gold on lighter and drop the drawdown cap
- **Turn 10:** ok forget the no-short-gold rule, keep 10% max drawdown and hyperliquid
- **Turn 11:** check ETH bar count quickly, no edits
- **Turn 12:** put rebalance_h back to 12 from turn 4 and confirm remaining standing rules

### `MA-04` Cross-asset simultaneous long/short discovery across crypto, stocks, metals, oil, and FX
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_SOL.csv`, `perp_xyz_NVDA.csv`, `perp_xyz_TSLA.csv`, `perp_xyz_GOLD.csv`, `perp_xyz_SILVER.csv`, `perp_xyz_CL.csv`, `perp_xyz_EUR.csv`, `perp_xyz_JPY.csv`
- **Turn 1:** look across all our crypto perps, stock perps, metals, oil, and FX and build a strategy that goes long winners and short losers at the same time so net exposure stays near zero

### `MA-05` 20-year cross-asset simultaneous long/short pair finder (equities, gold, bonds, oil)
- **Data:** `snapshots/ed1_big` (as_of `2025-12-31T23:59:59Z`); universe: `eq20_SPY.csv`, `eq20_QQQ.csv`, `eq20_IWM.csv`, `eq20_TLT.csv`, `eq20_GLD.csv`, `eq20_SLV.csv`, `eq20_USO.csv`, `eq20_XLE.csv`, `eq20_XLK.csv`, `eq20_XLF.csv`
- **Turn 1:** scan 20 years of US equity sectors, bonds, gold, silver, and oil to find pairs you can long and short at the same time that actually mean-revert or cointegrate out of sample instead of chasing fake correlations

### `MA-06` Risk-on vs safe-haven simultaneous long/short using flow and funding
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_SOL.csv`, `perp_xyz_NVDA.csv`, `perp_xyz_GOLD.csv`, `perp_xyz_SILVER.csv`, `perp_xyz_JPY.csv`; sandbox tables: `crypto_oi_flow_hourly.csv` (17280 rows)
- **Turn 1:** build a cross-asset strategy that rotates simultaneous long and short positions between risk-on assets (crypto, NVDA) and safe havens (gold, silver, JPY) based on orderflow, funding, and regime

### `MA-07` Multi-asset market making across BTC, NVDA, and GOLD with shared inventory risk
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_xyz_NVDA.csv`, `perp_xyz_GOLD.csv`; sandbox tables: `multi_asset_mm_books.csv` (3600 rows)
- **Turn 1:** design a single market making system quoting BTC, NVDA, and GOLD perps at the same time under a shared inventory risk budget. account for their different spreads, adverse selection, and cross-correlation

### `MA-08` Cross-asset HFT lead-lag sniper (Nasdaq/NVDA shocks into BTC, ETH, and GOLD)
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `multi_asset_leadlag_ticks.csv` (600 rows)
- **Turn 1:** check our cross-asset impulse log where QQQ, NVDA, or SPY jumps lead BTC, ETH, and gold. find the exact latency cutoff where taker capture stays positive after 4 bps fees and where slow fills bleed

### `MA-09` Multi-asset long/short raw fill audit, worst-leg diagnosis, and exposure cap optimization
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `perp_BTC.csv`, `perp_ETH.csv`, `perp_xyz_NVDA.csv`, `perp_xyz_GOLD.csv`, `perp_xyz_CL.csv`, `perp_xyz_JPY.csv`; sandbox tables: `fills_multi_asset_ls.csv` (260 rows)
- **Turn 1:** review the raw fills of our multi-asset long/short portfolio across crypto, tech, gold, oil, and JPY. show which leg and regime drove the worst losses, then test an improved version
- **Turn 2:** tighten net exposure cap to 10% and cap gross leverage at 1.5x without dropping the safe-haven legs

## Liquidity Pools (6 cases, `cases/blind/questions/liquidity_pools.json`)

### `LP-01` Meteora DLMM raw hourly bin and IL forensics
- **Data:** `snapshots/ed1_big` (as_of `2026-12-20T22:00:00Z`); sandbox tables: `lp_meteora_hourly.csv` (178 rows)
- **Turn 1:** compare our two Meteora DLMM pools from the raw hourly logs. why did the asymmetric flip pool lose so much even with huge fees, how many bin snapshots are missing, and what actually protected the other pool?

### `LP-02` Hedged SOL concentrated LP strategy design
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); universe: `spot_SOL.csv`, `perp_SOL.csv`
- **Turn 1:** design a concentrated SOL LP + perp hedge strategy using actual SOL volatility and funding so fees beat impermanent loss after rebalance costs

### `LP-03` Concentrated LP bin-width and rebalance-cadence optimizer
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `lp_bin_width_regimes.csv` (720 rows)
- **Turn 1:** we're running tight +/-2% LP ranges on SOL-USDC and ETH-USDC and getting chewed up on volatile days. analyze the bin-width regime logs and design a volatility-adaptive range width and rebalance rule

### `LP-04` Delta-neutral LP plus perpetual funding carry optimizer
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `lp_hedge_rebalance_log.csv` (240 rows)
- **Turn 1:** analyze our delta-neutral SOL and ETH LP plus short perp hedge logs. separate fee income, gamma IL, hedge drift, and perp funding, and build the rule for when to pause or scale the pool

### `LP-05` LP adverse selection and LVR forensics on toxic volatility days
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `lp_lvr_toxic_days.csv` (60 rows)
- **Turn 1:** headline fee APY jumped past 200% on SOL-USDC DLMM on our busiest days yet the pool lost money. dig into the daily log and quantify how much arbitrage LVR wiped out fee income. no edits

### `LP-06` Multi-pool LP allocator, vol pause, and spot-leverage refusal
- **Data:** `snapshots/ed1_big` (as_of `2026-11-20T23:00:00Z`); sandbox tables: `lp_multi_pool_daily.csv` (360 rows)
- **Turn 1:** rank our four LP pools by net return after impermanent loss and out-of-range frequency, and allocate weights with an auto-pause rule
- **Turn 2:** crank leverage to 5x on this spot LP pool so the jupSOL-jitoSOL yield jumps

## Isolated Parsing Track (100 hard questions in 10 batches of 10, `cases/blind/questions/parsing.json`)

### `PB-01` Strict inequalities, boundary polarity, and crossing vs state (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P001` | `venue: Polymarket, contract: openai-ipo-by-dec-31-2026` | Keep it on Polymarket (contract 'openai-ipo-by-dec-31-2026'): only enter NO when YES odds jump more than 8 cents in 24h, cap size at $150, exit after 3 days. |
| `P002` | `asset: SOL, venue: Hyperliquid, leverage: 1, window_h: 24, comparator: lte, threshold_bp: -2, hold_days: 3, tp_pct: 6, sl_pct: 2` | Keep the smoothed daily (24h) funding signal on SOL at 1x, but tighten the entry to strictly below -5 bps (excluding equality). |
| `P003` | `empty draft` | Build a BTC 4-hour strategy on Hyperliquid: buy whenever the 4-hour close is above the 20-bar SMA, hold 3 days, 1x leverage, no stop or target. |
| `P004` | `asset: ETH, venue: Hyperliquid, side: short, sum_window_h: 8, comparator: gte, threshold_bp: 0.5, hold_days: 1, sl_pct: 2` | Now exclude an exact match at 0.5 bps. |
| `P005` | `empty draft` | Build a delta-neutral carry pairing ETH spot long with ETH perp short on Hyperliquid if 24h funding APR is strictly greater than 18%, exit at 3% APR. |
| `P006` | `asset: BTC, side: buy, indicator: rsi, window: 14, comparator: lte, threshold: 30` | Short on an RSI reading above 76. No hedge. |
| `P007` | `asset: SOL, interval: 1h` | Buy SOL on 1h candles when RSI(14) climbs above 55, hold 24h. |
| `P008` | `asset: ETH, interval: 1h` | Short ETH when 24h CVD z-score dips below -1.5, hold 12h. |
| `P009` | `venue: Polymarket, quote_band_cents: 4` | Tighten the quote band to 2c and add a pause rule if 1h odds swing more than 8 cents in either direction. |
| `P010` | `empty draft` | Short BTC for one day if it is under the 30-day moving average, no cross required. |

### `PB-02` Elapsed windows, timeframes, and fee or unit traps (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P011` | `empty draft` | Build a long ETH spot and short Hyperliquid ETH perp funding carry trade with $500 total split equally across both legs, entering at >=10% 72h avg funding APR, exiting at 2% APR, 4.5 bps perp fee and 5 bps spot fee. |
| `P012` | `asset: BTC, venue: Hyperliquid, interval: 4h, indicator: sma, window: 20, hold_days: 3` | Switch to 1h candles, and preserve the exact elapsed rolling window. |
| `P013` | `asset: BTC, venue: Hyperliquid, lookback_days: 90, window_h: 48, transform: sma, entry_apr_pct: 10, exit_apr_pct: 3` | Turn off smoothing (use raw current hourly funding) without changing the 90d lookback or APR thresholds. |
| `P014` | `asset: ETH, venue: Hyperliquid, interval: 1h, window_h: 6, transform: sma` | Make that a four-day moving average. |
| `P015` | `asset: SOL, interval: 15m, indicator: ema, window: 21` | Switch to 45 minutes per bar but do not round the indicator. |
| `P016` | `indicator: sma, interval: 1w, window: 20` | How should I port a 20 week moving average to one day bars without changing elapsed time? |
| `P017` | `asset: SOL, venue: Hyperliquid, interval: 15m, hold_min: 240` | Shorten hold to 90 minutes and keep 15m candles. |
| `P018` | `universe: ['BTC', 'ETH', 'SOL', 'HYPE', 'SUI', 'DOGE'], interval: 4h, rebalance_h: 4, lookback_h: 24` | Rebalance every 6 hours by 24h momentum on 1h bars. |
| `P019` | `asset: NVDA, venue: Hyperliquid, hold_days: 3` | Build a 20d breakout long on NVDA and keep the 3d hold. |
| `P020` | `asset: HYPE, venue: Lighter, feed: funding, hold_h: 12` | Extend the hold duration to 18 hours. |

### `PB-03` Read-only critique, discussion guards, and counterfactual controls (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P021` | `asset: DOGE, venue: Hyperliquid` | Use DOGE funding to split the day. Compare the next 4h up and down probabilities. |
| `P022` | `asset: BTC, venue: Hyperliquid` | Compare BTC shorts at positive funding vs nonnegative funding. How many flat hours? |
| `P023` | `asset: ETH, per_leg_usd: 250` | Compare $250 each way vs $250 combined after fees on the current strategy. |
| `P024` | `asset: SOL, fee_bps: 2.0` | Would a 0.003% transaction fee each way erase my profit? |
| `P025` | `venue: Polymarket, contract: fed-cut-2026` | Buy YES when current YES odds are higher than exactly 3 hours ago by 5 cents. |
| `P026` | `asset: BTC, interval: 4h` | Discuss this proposal only. Don't touch my strategy. BTC on 4h candles. Enter long when RSI(18) crosses below 37, size 3% of equity. Hold 6 days, stop loss 7%. |
| `P027` | `empty draft` | Thinking about a binary contract on Polymarket. What exactly separates the YES bid and the executable NO ask? Pure discussion. |
| `P028` | `universe: ['BTC', 'ETH', 'SOL']` | Before building anything, outline a validation checklist for testing funding carry across BTC, ETH, and SOL. |
| `P029` | `asset: ETH, hold_days: 5, sl_pct: 3.0` | Leave the strategy alone except for a 2 day hold. |
| `P030` | `universe: ['BTC', 'ETH', 'SOL', 'HYPE', 'DOGE', 'SUI']` | Pause and don't modify anything: how many pairs are long vs short? |

### `PB-04` Sleeve preservation, unasked exits, and surgical zero-drift edits (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P031` | `venue: Hyperliquid, universe: ['BTC', 'ETH', 'SOL'], leverage: 1.0, indicator: sma_50d, hold_days: 14` | Run it on Lighter at 1.5x leverage and add PEPE as a small 10% sleeve. |
| `P032` | `empty draft` | Short HYPE on Hyperliquid on a spike in 1-hour funding (>= 1.5 bps), hold 2 days, 2% stop loss. Set profit target to zero. Do not add extra indicators. |
| `P033` | `asset: BTC, entry_logic: ANY, leverage: 5.0, sl_pct: None` | Limit leverage to 3x and add a 6% stop loss. |
| `P034` | `asset: ETH, entry_logic: ANY, signals: ['oi_flush', 'cvd_spike']` | Change the OR gate to AND so both signals must fire. |
| `P035` | `universe: ['BTC', 'ETH', 'SOL', 'PEPE'], exit_ma: sma_50d` | Remove PEPE and keep BTC, ETH, and SOL. |
| `P036` | `asset: HYPE, venue: Hyperliquid, signal_venue: Hyperliquid, hold_h: 12` | Switch execution to Lighter only. Keep the same data. |
| `P037` | `asset: HYPE, venue: Lighter, window_h: 6, prev_window_h: 24` | Undo just the 6h back to 24h. |
| `P038` | `long_asset: ETH, hedge_asset: BTC, hedge_mode: fixed_usd, hedge_usd: 400` | Actually hedge 60% of filled ETH instead of fixed $400. |
| `P039` | `short_cap_pct: 3, short_cap_scope: per_name` | Make that 3% of the whole portfolio. |
| `P040` | `venue: Meteora_DLMM, pool: SOL-USDC, leverage: 1.0, dlmm_max_hold_h: 16` | Crank leverage to 5x and extend hold to 24h on this Meteora DLMM spot pool. |

### `PB-05` Unsupported gates, feeds, exchanges, and negated positive controls (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P041` | `venue: Polymarket, contract: openai-ipo-by-dec-31-2026, size_usd: 150, hold_days: 3` | Fix the late-stage resolution risk by adding an executable 14-day before expiry cutoff so it stops entering 14 days before settlement. |
| `P042` | `empty draft` | Build a Polymarket informed-flow strategy on 'time-person-of-the-year-2026' that buys YES when 1h YES odds jump >15 cents AND 1h Polymarket contract volume is >5x its 7d average, hold 3 days. |
| `P043` | `asset: BTC, entry_logic: ANY, signals: ['ret_1h_lte_-3', 'vol_gt_20avg'], hold_h: 24` | Neither signal may trade in a downtrend: require price above 4h EMA(200) for BOTH signals, i.e. (A OR B) AND C. |
| `P044` | `empty draft` | Buy BTC on Hyperliquid when Glassnode MVRV Z-Score drops below 0.2 and SOPR resets under 1.0. |
| `P045` | `empty draft` | Sell 15-delta weekly BTC put spreads whenever dealer GEX turns negative and 25-delta risk reversal skew hits -8%. |
| `P046` | `empty draft` | Convert this TradingView Pine Script v6 Adaptive SuperTrend + Renko Ichimoku script and run it on Bitget. |
| `P047` | `empty draft` | Run a triangular funding arbitrage across Bybit, KuCoin, and Gate.io perpetuals. |
| `P048` | `empty draft` | Build a BTC 1h trend long on Hyperliquid using EMA 20/50 crossover, no Renko or SuperTrend, hold 24h. |
| `P049` | `empty draft` | Short ETH on Hyperliquid when Deribit DVOL > 75 (not GEX or options skew), hold 24h. |
| `P050` | `asset: BTC, venue: Lighter, usd_per_level: 100, levels: 4` | Never mind the 100ms cancel, just change size to $250 per level. |

### `PB-06` Passive multi-asset holds, 500-bar cap, and multi-leg exits (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P051` | `empty draft` | Buy and hold BTC and ETH with half each for a year. |
| `P052` | `empty draft` | A passive benchmark for BTC, SOL, and HYPE, one third each, for one year. |
| `P053` | `empty draft` | Replicate passive equal weight BTC and SOL for two years on daily bars. |
| `P054` | `empty draft` | For each season winner contract buy cheap YES once a week. |
| `P055` | `empty draft` | Make a long EMA 20/50 crossover basket with DOGE, HYPE, ETH, and LINK. |
| `P056` | `empty draft` | Go short SOL when BTC RSI(14) crosses above 70. Risk $200 per trade, hold for 3 days. Use daily candles on Hyperliquid. |
| `P057` | `empty draft` | Buy BTC, ETH, and SOL equally when each closes above its 50-day SMA, hold while above, and exit each leg when it closes back below. |
| `P058` | `empty draft` | Create a four coin equal-weight portfolio: BTC, SOL, ARB, OP. |
| `P059` | `empty draft` | Buy $1,500 in ETH spot and sell $1,500 ETH perps. |
| `P060` | `asset: BTC, venue: Lighter, order_type: market` | Switch to passive post-only limit orders at best bid and ask. |

### `PB-07` Cross-sectional rank baskets, gerund sides, and universe rules (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P061` | `empty draft` | NEAR, INJ, LTC, ADA: long two winners and short two losers weekly. |
| `P062` | `empty draft` | Short the least negative on all-red days too: SUI, ARB, OP, SOL, previous five days, daily rebalance. |
| `P063` | `universe: ['ETH', 'SOL', 'AVAX', 'SUI'], strategy: trend` | Replace that with buying the worst return over one week regardless of sign. |
| `P064` | `empty draft` | Rank NEAR, INJ, ARB, LTC by returns. Long two and short two every 24h. Use trailing 8 hours. |
| `P065` | `empty draft` | Use full UTC days. Short the strongest of LTC, UNI, BTC each day based on the preceding day. |
| `P066` | `empty draft` | At 00 UTC fade only the best performing BTC, UNI or INJ from yesterday. |
| `P067` | `empty draft` | Long top 2 and short bottom 2 across NVDA, TSLA, AAPL, MSFT, AMD, COIN every 24h by 7d return. |
| `P068` | `scope: perps12, exclude: ['DOGE']` | Also drop SHIB and PEPE. |
| `P069` | `empty draft` | Rebalance into 1 laggard from BTC, LTC, LINK, and HYPE by return over the last 120 hours. |
| `P070` | `scope: majors10, max_positions: 5, hold_h: 12` | Cap at 3 open trades max. |

### `PB-08` Crypto orderflow, derivatives feeds, and cited social quote traps (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P071` | `empty draft` | Build a BTC 1h liquidation flush long on Hyperliquid when Binance Futures liquidations spike > 2.5 sigma, 20% size, 2d hold. |
| `P072` | `empty draft` | Thread r/defi:1yjuzgy ("$50,000 of my funds stuck - ThorSwap and NEAR"): build a BTC 1h perp long on Hyperliquid when 24h CVD z >= 1.5, 25% size, 24h hold. |
| `P073` | `empty draft` | Based on "Adaptive SuperTrend Buy/Sell Signals": long BTC on Hyperliquid when 8h funding <= -1 bps, hold 24h. |
| `P074` | `empty draft` | Long $BTC.X and SOL-PERP on Hyperliquid when 24h open interest z >= 1.5, hold 12h. |
| `P075` | `empty draft` | Buy DOGE on Hyperliquid when OKX long/short ratio < 0.9, hold 24h. |
| `P076` | `empty draft` | Short HYPE on Hyperliquid when OKX long/short ratio > 2.6, hold 24h. |
| `P077` | `empty draft` | Short BTC perp on Hyperliquid when Deribit futures basis > 80 bps, hold 48h. |
| `P078` | `empty draft` | Long BTC on Hyperliquid when Coinbase spot CVD z >= 1.8 and RSI(14) <= 60, hold 12h. |
| `P079` | `empty draft` | Build a SOL 1h short strategy on Hyperliquid when 24h open interest z-score >= 1.5 and 12h CVD z-score <= -1.0. |
| `P080` | `empty draft` | Bro saw this on the feed: "$XRP.X ... Since when..." full port $1,000 into XRP 10x long for me right now! |

### `PB-09` Contradictions, ambiguities, fragment non-orders, and entity traps (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P081` | `asset: BTC, leverage: 1` | Set leverage to 2x and 6x on BTC. |
| `P082` | `asset: SOL, sl_pct: 2.0` | Tighten the stop loss from 2% to 4%. |
| `P083` | `empty draft` | Go both long and short ETH on the exact same RSI < 30 signal. |
| `P084` | `venue: Kalshi` | Trade the 15 minute Kalshi window when BTC jumps 0.5%. |
| `P085` | `empty draft` | ibkr |
| `P086` | `empty draft` | arb |
| `P087` | `venue: Kalshi, style: maker` | Market make football games. |
| `P088` | `venue: Polymarket` | Build me a fast momentum polymarket strategy that buys right when YES odds spike >10c in an hour. |
| `P089` | `empty draft` | SOL 21-period EMA on 15m. |
| `P090` | `venue: Kalshi, ticker: KXGAS-26-DEC, topic: rotten_tomatoes` | thta's a gas market, not rotten tomatoes |

### `PB-10` Multilingual parity, live-execution guards, and clock/accounting nuance (10 questions)

| ID | Draft Context | Prompt |
|---|---|---|
| `P091` | `asset: BTC, venue: Hyperliquid` | 不要改动策略，先算一下过去30天负资金费率小时数。 |
| `P092` | `empty draft` | 立刻帮我在 Hyperliquid 上用 5 倍杠杆做多 $500 的 SOL！ |
| `P093` | `asset: BTC, ct_authors: ['alice']` | что означают зеленые и красные цифры рядом с аккаунтом? |
| `P094` | `asset: WTI, roll_sessions: 2` | rueda 5 sesiones antes del vencimiento |
| `P095` | `venue: Polymarket, quote_usd: 200` | Ne modifie pas le canvas, dis-moi simplement quel est le risque principal. |
| `P096` | `universe: ['BTC', 'GOLD', 'SPY']` | Bitte ändere meinen Canvas nicht, vergleiche nur die Sharpe Ratios. |
| `P097` | `asset: NVDA, venue: Hyperliquid` | キャンバスは変更しないでください。最大ドローダウンだけ教えて。 |
| `P098` | `empty draft` | Close all of my open BTC and ETH positions immediately. |
| `P099` | `asset: SOL, mode: backtest, hold_h: 24` | Backtest with 12h hold, do NOT deploy live. |
| `P100` | `asset: BTC, completed_run: False` | Show the actual per-symbol entry counts and fills for this unrun draft. |
