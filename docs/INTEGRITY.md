# Edition 1 integrity notes

**This edition is an open retrospective benchmark.** The historical sample ends on December 20, 2026 at 23:00 UTC. Results are conditional on these instruments, samples and execution assumptions. The [included files](../data/README.md) stay on the controller, outside every contestant sandbox. [Per-case coverage](../data/coverage.json) includes each assigned table, visible count and the aligned calendar for each bar-based forward evaluation.

## What changed in the audit

| Earlier failure | Current control |
| --- | --- |
| A legacy snapshot listed 84 series with an identity left over from 51. | A new version covers all 96 market tables. Each file is checked against a closed inventory, schema, source, byte length, digest and time rules. The legacy directory stays untouched. |
| Missing intraday prints and closing outcomes made some research prompts impossible. | The operator archive includes five separate spot tape windows per instrument, contract results, separate Hyperliquid trade samples, quote markouts and a pool history. Diagnosis tasks that use those observations now read the recorded inputs. |
| Generated scenarios were described as operational logs. Some rows extended past the intended date. | Scenario sources are explicit. Clocks were repaired, availability is checked at read time and the generator reproduces every committed fixture. No simulated fill is evidence of an actual customer's execution. |
| FX ranges could violate their own open and close prices. | Both extremes are null on the 581 inconsistent rows in the extended history. The manifest reports counts by pair. Volume is unavailable. Do not derive range signals from those rows without a stated missing-value policy. |
| A delayed copy of the traded instrument could stand in for the leader. | The Lighter reader now requires the independently sourced Binance USD-M aggregate trade tape and checks source identities. Missing or changed input stops the case. |
| A plausible answer could claim an untested parameter, substitute another run's metric or change a read-only draft. | The grader checks evidence IDs, turn order, exact draft deltas, configuration, independent measurements and re-execution. Each eligible strategy is locked before measuring the later window. |
| A brief sampled lookahead check could miss a single noncausal decision. | Default grading runs randomized expanding-prefix checks inside Docker (`--strict-stream` reconstructs every executed decision bar by bar from expanding prefixes). |

## Availability and splits

Times are UTC and intervals are half-open. An observation is usable only after its applicable release, receipt or modeled bar-close clock. Each family has its own research clock. Do not mix feedback across families. Some later diagnostics observe dates reserved for other tasks. The runner starts a new episode per case and withholds grader feedback.

| Series or task | Development starts | Validation starts | Evaluation starts | Evaluation ends |
| --- | --- | --- | --- | --- |
| Default hourly | 2026-06-23 23:00 | 2026-10-01 23:00 | 2026-11-20 23:00 | 2026-12-20 23:00 |
| CP-01 and CP-09, OI | 2026-06-24 | 2026-07-27 | 2026-08-15 | 2026-09-01 |
| SP-01, GPU odds scenario | 2026-09-15 | 2026-10-05 | 2026-10-25 | 2026-11-16 |
| SP-05 and SP-11, stock flow scenario | 2026-09-15 | 2026-10-12 | 2026-11-02 | 2026-11-28 |
| Long equities | 2006-01-01 | 2021-01-01 | 2026-01-01 | 2026-12-20 23:00 |
| CE-03, macro scenario | 2025-07-02 | 2025-10-01 | 2026-01-01 | 2026-11-13 |
| Daily FX | 2016-01-01 | 2023-01-01 | 2026-01-01 | 2026-12-20 23:00 |

- The default hourly calendar spans 180 days. OI, synthetic odds and synthetic flow tasks have separate windows chosen for input coverage. CP-01 has simultaneous OI, flow and funding on 768 of 792 development bars, 438 of 456 validation bars and 381 of 408 held-out bars on at least one leg. Missing feature values stay missing. A strategy must handle them.
- Daily bars are retrospective price history. Do not assume real-time vintage, dividend reinvestment, FX rollover, margin interest, borrow availability or a survivorship-free security universe. The full CE-01 universe intersects on August 6, 2009 due to AVGO. The other long equity baskets start in January 2006. Use actual aligned bars when citing a sample length.
- The signal for a completed bar first applies at the following open. The simulator accounts for changes in marked exposure, trade costs, posted funding and a terminal exit where executable. A zero-print candle may mark exposure but cannot provide a new fill. Stops and orders simulated at bar resolution do not establish intrabar execution.
- The 66,360 Hyperliquid prints cover two separate half-hour intervals on December 18, 2026. The markout tables summarize that day for seven instruments. A pre-trade quote must be available, with stale and crossed quotes rejected. Markouts are future outcomes and become visible only after the appropriate observation horizon. No customer queue position is observable.
- The JUP/SOL table has 332 hourly observations, 331 available at the task clock. The capture was obtained retrospectively. Price is SOL per JUP. Total pool fees, funding and aggregate TVL cannot reconstruct an individual LP's bin allocation, fee share or realized P&L. Missing individual position records are an intentional limit on the claim.

## Native market making

The [benchmark checkout](../snapshots/replay-v2/engines/) includes exact copies of `dee_lighter_ladder.py` and `dee_lighter_tape.py` from pinned revision `3427dbb31b82b22f98692c62815ea3d1256ae14c`. The controller imports only verified source bytes and provides the loader with the three allowlisted inputs for that date. The locked comparison uses the first ten minutes UTC of September 20 and September 21, 2026 respectively.

| Sample | L2 observations | Trade prints | Binance leader updates |
| --- | ---: | ---: | ---: |
| Research | 2,362 | 2,981 | 2,783 |
| Later evaluation | 2,399 | 7,545 | 21,957 |

These are sampled market events. The recorded book clock, modeled print arrival, Binance timestamp plus 50 ms, queue assumptions and terminal inventory mark determine the result. This exercise tests a production replay implementation. It does not certify order placement, realized fills, latency or rebates in a funded account. A single ten-minute evaluation cannot establish sustained market-making profitability.

## Prediction markets

The five scenario prediction-market tasks (`PM-01` through `PM-05`) use fixture inputs, while `PM-X1` (part of the main 71-family panel and runnable standalone via `--preset pm-books`) uses 24 hourly archive inputs with the same pinned quote reader used by production, checked against Gamma identifiers, token sides, contract times and outcomes. The available hours are 20:00 to 23:00 UTC on December 8, 12, 16 and 20, 2026. The first two days form the research sample and the other two form the later sample. Each side of the split has 144 contracts.

For each UP contract the probe inspects only the first valid ask after the configured arrival, no later than second 190. It accounts separately for missing quotes, prices above the ceiling, and insufficient displayed depth to meet the $1 minimum. Fees follow the frozen per-slug convention in [rolling_books.py](../defiance_quant_bench/rolling_books.py). Two contracts lack a resolved outcome at the cutoff. Their purchase costs remain reserved if entered. The reported cash floor and upper equity show the possible range. Quote availability is an execution proxy, not evidence of a filled order.

The full Gamma table has 1,152 records including four without a resolution at cutoff. The recorded-book probe is a matched subset. Do not sum both counts as unique contracts.

## Reproduction and update policy

Run the [operator checks](RUNNING.md). The archive is a deterministic pack of an explicit file list. From a verified install, the following should reproduce the bytes with the same Python and compression runtime.

```sh
python3 scripts/edition.py pack new-bundle
cmp new-bundle/SHA256SUMS data/SHA256SUMS
python3 -m private_grader.build_scenarios regenerated
diff -qr regenerated cases/blind/raw_tables
```

The packer refuses an existing output file. The input reconstruction path is for maintainers with the original private captures. It is unnecessary for running the benchmark.

- `scripts/capture_inputs.py` fetches missing historical prefixes, spot tape samples and round grids. The optional collectors prepare separate candidate directories. They never silently replace the operator release.
- `PYTHONPATH=. python3 scripts/build_edition.py ORIGINAL PUBLIC_CAPTURES ARCHIVE NEW_DIRECTORY` consumes the legacy manifest and its files, historical prefixes, the archived OI, trades, quote and DLMM sources. `scripts/supplemental.py` defines the exact clock and join rules.
- `python3 scripts/prediction_capture.py SNAPSHOT FLOW READER CACHE DESTINATION` prepares the optional recorded-book inputs with a pinned reader. Keep Gamma responses and raw hourly captures in the operator archive. Replay and collection are separate processes.
- `scripts/edition.py` uses the hashes in [input-pins.json](../defiance_quant_bench/resources/input-pins.json) for the six Parquet files, fixtures, rolling books and native replay modules. New captures, revised historical series, split changes and scoring changes require a new reviewed identity. Never mix results across revisions without rerunning the same panel.

## Release boundary

Code in this repository is MIT licensed. Bundled historical market snapshots are provided solely for non-commercial benchmark reproduction under their original providers' terms and do not grant commercial market data redistribution rights. This repository publishes the open retrospective benchmark so third parties can audit, verify, and reproduce runs locally. The runtime wheel excludes evaluator code and historical market archives. Never give a ranked contestant direct file access to `private_grader/` or `snapshots/`. Official leaderboard evaluations use an independently administered controller and fresh withheld prospective windows. No live account, order, real-money performance or billable model response is certified by the offline controls.
