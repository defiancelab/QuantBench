# Frozen operator inputs

The repository includes [96 market CSVs](ed1_verified/), their [source manifest](ed1_verified/manifest.json), [six native event files](replay-v2/flow/), [recorded Polymarket contracts](rolling-books/), [two native replay modules](replay-v2/engines/), and the frozen four-market [Long-Term Picking archive](picking-v1/). See [how to verify them](../data/README.md), [Long-Term Picking](../docs/LONG_TERM_PICKING.md), and the [per-family calendar](../data/coverage.json).

Never mount this tree inside the contestant sandbox. It contains the grading windows. The operator mediates availability through the point-in-time tools.

## Source and scope

The files `dee_lighter_ladder.py` and `dee_lighter_tape.py` are byte-for-byte snapshots of Defiance's Lighter L2 replay and tape loader modules (pinned revision `3427dbb31b82b22f98692c62815ea3d1256ae14c`). The controller verifies both SHA-256 digests before import. It calls the event loader, terms parser and simulator with frozen files only. It does not use any optimizer or live cache. The model must choose and compare its own proposed terms.

Code in this repository is MIT licensed. Bundled historical market snapshots are included solely for non-commercial benchmark reproduction under their original providers' terms. Additional acquisition caches and new candidate captures stay ignored by Git.
