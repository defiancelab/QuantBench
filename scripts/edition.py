"""Maintain the operator download. No provider queries or credentials in the archive."""

from __future__ import annotations

import argparse
import gzip
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from defiance_quant_bench.common import digest, require
from defiance_quant_bench.evidence import PINS
from defiance_quant_bench.integrity import EDITION, PROVIDERS, check_edition
from defiance_quant_bench.provenance import exclusive

PROJECT = "defiancelab/quant-bench"
TAG = os.environ.get("DQB_RELEASE_TAG", "v0.2.0")
BUNDLE = "quant-bench-ed1-data.tar.gz"
SUMS = ROOT / "data" / "SHA256SUMS"
SOURCE = "3427dbb31b82b22f98692c62815ea3d1256ae14c"
REPLAY = ("dee_lighter_ladder.py", "dee_lighter_tape.py")
FLOW = "replay-v2/flow/"
FILES = sorted(
    [
        *("rolling-books/" + key for key in PINS["rolling"]),
        *(EDITION + "/" + n for n in (*PROVIDERS, "manifest.json")),
        *(FLOW + k for k in PINS["native"]),
    ]
)
MAX_FILE = 32 * 1024**2


def validate(root):
    require(
        not any((root / f).is_symlink() for f in FILES),
        "No symlinks in the data bundle",
    )
    m, rows = check_edition(root / EDITION)
    from defiance_quant_bench.rolling_books import load

    pm_rows = load(root / "rolling-books", rows)
    require(m["content_id"] == PINS["edition"], "Edition changed")
    for k, value in PINS["native"].items():
        require(
            digest((root / (FLOW + k)).read_bytes()) == value,
            "Ladder input changed: " + k,
        )
    return {
        "edition": m["content_id"],
        "csv": len(m["sources"]),
        "rows": m["total_rows"],
        "parquet": len(PINS["native"]),
        "supplement_quotes": len(pm_rows),
    }


def pack(root, dest):
    """Explicit file inventory. Never recurse over a data or credential directory."""
    print(validate(root))
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / BUNDLE
    with (
        path.open("xb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w|", format=tarfile.USTAR_FORMAT) as out,
    ):
        for name in FILES:
            content = (root / name).read_bytes()
            require(0 < len(content) <= MAX_FILE, "Unexpected file size")
            info = tarfile.TarInfo(name)
            info.mode = 0o600
            info.size = len(content)
            out.addfile(info, io.BytesIO(content))
    sha = digest(path.read_bytes())
    with (dest / "SHA256SUMS").open("x") as out:
        out.write(f"{sha}  {BUNDLE}\n")
    print(sha, BUNDLE)


def unpack(archive, tmp):
    sha, name = SUMS.read_text().split()
    require(name == BUNDLE and archive.stat().st_size <= 100 * 1024**2, "Wrong archive")
    compressed = archive.read_bytes()
    require(digest(compressed) == sha, "Bundle digest differs from data/SHA256SUMS")
    with tarfile.open(fileobj=io.BytesIO(compressed), mode="r|gz") as stream:
        for name in FILES:
            member = stream.next()
            require(
                member
                and member.name == name
                and member.isreg()
                and 0 < member.size <= MAX_FILE,
                "Invalid archive inventory",
            )
            dest = tmp / name
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with stream.extractfile(member) as data, dest.open("xb") as raw:
                shutil.copyfileobj(data, raw)
            require(dest.stat().st_size == member.size, "Short read in " + name)
        require(stream.next() is None, "Unexpected trailing entry")
    return validate(tmp)


def fetch(root, archive=None):
    with exclusive(root, "install"), tempfile.TemporaryDirectory(dir=root) as td:
        tmp = Path(td)
        targets = [root / EDITION, root / "replay-v2/flow", root / "rolling-books"]
        if all(x.exists() for x in targets):
            print(validate(root))
            return
        require(
            all(not x.exists() and not x.is_symlink() for x in targets)
            and not (root / "replay-v2").is_symlink(),
            "Partial installation. Use a clean --root.",
        )
        if archive is None:
            subprocess.run(
                [
                    "gh",
                    "release",
                    "download",
                    TAG,
                    "--repo",
                    PROJECT,
                    "--pattern",
                    BUNDLE,
                    "--dir",
                    str(tmp),
                ],
                check=True,
            )
            archive = tmp / BUNDLE
        info = unpack(archive, tmp)
        for target in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            (tmp / target.relative_to(root)).rename(target)
        print(info)


def fetch_engines(root, source=None):
    """Verify the two included native modules or copy them to a separate install."""
    with exclusive(root, "install"), tempfile.TemporaryDirectory(dir=root) as td:
        target = root / "replay-v2/engines"
        require(
            not target.is_symlink() and not target.parent.is_symlink(), "Invalid target"
        )
        staged = Path(td) / "engines"
        staged.mkdir(mode=0o700)
        for name in REPLAY:
            if target.is_dir():
                require(
                    (target / name).is_file() and not (target / name).is_symlink(),
                    "Missing or linked native engine",
                )
                data = (target / name).read_bytes()
            else:
                origin = source or ROOT / "snapshots/replay-v2/engines"
                require(
                    (origin / name).is_file() and not (origin / name).is_symlink(),
                    "Missing pinned engine. Restore the benchmark checkout or specify --from-directory.",
                )
                data = (origin / name).read_bytes()
            require(
                digest(data) == PINS["engines"][name],
                "Unexpected engine bytes: " + name,
            )
            (staged / name).write_bytes(data)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            staged.rename(target)
        print("Verified two replay modules at", SOURCE)


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT / "snapshots")
    ops = ap.add_subparsers(dest="cmd", required=True)
    ops.add_parser("verify")
    ops.add_parser("fetch").add_argument("--archive", type=Path)
    ops.add_parser("engines").add_argument("--from-directory", type=Path)
    ops.add_parser("pack").add_argument("output", type=Path)
    args = ap.parse_args()
    if args.cmd == "pack":
        pack(args.root, args.output)
    if args.cmd == "fetch":
        fetch(args.root, args.archive)
    if args.cmd == "engines":
        fetch_engines(args.root, args.from_directory)
    if args.cmd == "verify":
        print(validate(args.root))


if __name__ == "__main__":
    main()
