# Edition 1 operator data

[Release](https://github.com/defiancelab/quant-bench/releases/tag/ed1-pilot.1) · [Archive](https://github.com/defiancelab/quant-bench/releases/download/ed1-pilot.1/quant-bench-ed1-data.tar.gz) · [SHA256SUMS](SHA256SUMS)

All 105 data files and both pinned native replay modules are already tracked in [the operator checkout](../snapshots/). No additional download is needed for a standard clone.

The separate data-only archive is 59,784,206 bytes and requires repository access. It contains research and evaluation dates. Keep it on the controller, outside every model workspace. It contains no answer bank, reference programs, account secrets or private replay engine source.

```sh
python3 scripts/edition.py verify
```

To test a separate download in a new directory, run `python3 scripts/edition.py --root /path/to/fresh-root fetch --archive /path/to/quant-bench-ed1-data.tar.gz`. Omit `--archive` to download directly with authenticated GitHub CLI. The installer checks the digest before unpacking, reads an exact inventory into a temporary directory, and verifies the input manifest and individual hashes. An existing complete install is verified in place. A partial installation stops. Choose a fresh directory with `--root` before the subcommand to preserve older files.

| Directory in the compressed file | Contents |
| --- | --- |
| `ed1_verified/` | 96 CSVs, 391,773 data rows and `manifest.json` |
| `replay-v2/flow/` | Six BTC Parquet files covering September 20 and 21, 2026 UTC. Across the two days there are 683,640 Lighter L2 snapshots, 1,588,913 Lighter trades and 3,317,143 Binance aggregate trade prices. |
| `rolling-books/` | 13,413 Polymarket UP quotes across 288 five-minute contracts and hashes of the input hours and production reader. These contract outcomes also occur in the CSV archive. |

## CSV inventory

| Source | Files | Rows |
| --- | ---: | ---: |
| US equities and ETFs, long history | 27 | 138,612 |
| US equities and ETFs, shorter history | 16 | 8,016 |
| G6 daily FX | 6 | 17,118 |
| Hyperliquid perp candles with funding | 21 | 90,720 |
| Hyperliquid open interest | 1 | 10,820 |
| Hyperliquid minute markout summaries | 7 | 9,818 |
| Hyperliquid trades | 3 | 66,360 |
| Meteora JUP/SOL pool hours | 1 | 332 |
| Polymarket Gamma contract records | 2 | 1,152 |
| Monthly S&P 500 series | 1 | 480 |
| Binance spot candles | 8 | 34,560 |
| Binance spot aggregate prints | 3 | 13,785 |

The separately committed `cases/blind/raw_tables/` contains 58 simulated CSVs with 76,075 rows and one text exercise. These fixtures are reproducible with `python3 -m private_grader.build_scenarios /new/empty/destination`, where the destination must not already exist. The fixed research bank references 38 of these 59 files. They are excluded from the count of market observations.

The `engines` command verifies the included modules locally. For an alternate install root, it copies them from this checkout. They match [the frozen engine revision](https://github.com/defiancelab/dee/commit/3427dbb31b82b22f98692c62815ea3d1256ae14c). Their hashes, the market edition identity and the raw fixture pins are in [input-pins.json](../defiance_quant_bench/resources/input-pins.json). See [integrity notes](../docs/INTEGRITY.md) before using any results.
