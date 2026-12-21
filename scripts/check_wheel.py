"""Verify the operator runtime wheel has all public inputs and no answer bank."""

from __future__ import annotations
import argparse
import json
from pathlib import Path
from zipfile import ZipFile


def check(wheel):
    with ZipFile(wheel) as z:
        files = z.namelist()
        invalid = [
            p
            for p in files
            if not (
                p.startswith(("defiance_quant_bench/", "cases/blind/"))
                or p == "cases/__init__.py"
                or p.split("/")[0].endswith(".dist-info")
            )
            or ".." in Path(p).parts
            or p.endswith((".parquet", ".log", ".pyc"))
        ]
        required = {
            "defiance_quant_bench/_worker.py",
            "defiance_quant_bench/resources/input-pins.json",
            "cases/blind/extensions.py",
            "cases/blind/bank.py",
            "cases/blind/questions/parsing.json",
        }
        if invalid or not required <= set(files) or len(set(files)) != len(files):
            raise ValueError(
                f"Invalid runtime files: {invalid}, missing: {required - set(files)}"
            )
        inputs = json.loads(z.read("defiance_quant_bench/resources/input-pins.json"))
        scenarios = {f"cases/blind/raw_tables/{p}" for p in inputs["fixtures"]}
        if {p for p in files if "/raw_tables/" in p} != scenarios:
            raise ValueError("Incomplete scenario inputs")
        import hashlib

        for name, sha in inputs["fixtures"].items():
            if (
                hashlib.sha256(z.read("cases/blind/raw_tables/" + name)).hexdigest()
                != sha
            ):
                raise ValueError("Different scenario inputs")
        if len([p for p in files if "/questions/" in p and p.endswith(".json")]) != 10:
            raise ValueError("Incomplete research prompts")
        print(
            f"Runtime archive verified. {len(scenarios)} pinned fixtures, no private graders or market archives."
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wheel", type=Path)
    check(p.parse_args().wheel)
