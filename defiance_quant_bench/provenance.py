"""Freeze the experiment. A manifest digest detects drift, not a malicious host."""

from __future__ import annotations

import contextlib
import fcntl
import importlib.metadata
import os
import platform
import re
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from cases.blind.extensions import EXTENSIONS
from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES
from .common import canonical, digest, fingerprint, require
from .evidence import PINS
from .protocol import VERSION
from .contracts import BudgetSpec

RESEARCH = {x.case_id: x for x in (*BLIND_CASES, *EXTENSIONS)}
PARSING = {x.batch_id: x for x in BLIND_PARSING_BATCHES}


def run_label(name):
    require(
        isinstance(name, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", name),
        "Use a simple run ID",
    )
    return name


def atomic(path, obj, *, replace=False):
    """Never partially write a record or silently overwrite a submitted decision."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = canonical(obj).encode() + b"\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextlib.contextmanager
def exclusive(root, name, *, timeout: float = 15.0):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    with (root / ("." + name + ".lock")).open("a") as f:
        while True:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        yield


def build_id():
    # Include unstaged runtime edits, not just the checkout name. Grading code
    # gets its own separate identifier so raw submissions can be reweighted.
    here = Path(__file__).resolve().parent
    files = {
        p.name: digest(p.read_bytes())
        for p in here.glob("*.py")
        if p.name not in {"grader.py", "reporting.py", "build_raw_logs.py"}
    }
    return fingerprint(dict(version=VERSION, modules=files, inputs=fingerprint(PINS)))


def environment(research_ids):
    env = {"python": platform.python_version(), "arch": platform.machine()}
    if research_ids:
        from .isolation import image_id

        if any(
            set(RESEARCH[c].allowed_tools) & {"run_python", "run_custom_strategy"}
            for c in research_ids
        ):
            env["analysis_image"] = image_id()
        if "CP-03" in research_ids:
            env["pyarrow"] = importlib.metadata.version("pyarrow")
    return env


def panel_identity(research_ids, batch_ids, cap):
    r = list(research_ids)
    p = list(batch_ids)
    require(
        (r or p) and set(r) <= RESEARCH.keys() and set(p) <= PARSING.keys(),
        "Unrecognized selection",
    )
    require(len(set(r)) == len(r) and len(set(p)) == len(p), "Duplicate run selection")
    return dict(
        protocol=VERSION,
        runtime_sha256=build_id(),
        budget=asdict(cap),
        research_case_ids=r,
        parsing_batch_ids=p,
        questions_sha256=fingerprint(
            [
                asdict(item)
                for item in [*(RESEARCH[k] for k in r), *(PARSING[k] for k in p)]
            ]
        ),
        snapshot_id=PINS["edition"] if r else None,
    )


def verify_header(m):
    require(
        m.get("schema_version") == "dqb-run-v3",
        "Legacy run. A fresh run is required for this protocol.",
    )
    require(
        m.get("manifest_sha256")
        == fingerprint({k: v for k, v in m.items() if k != "manifest_sha256"}),
        "Run manifest mismatch",
    )
    panel = panel_identity(
        m["research_case_ids"], m["parsing_batch_ids"], BudgetSpec(**m["budget"])
    )
    require(
        all(m.get(k) == v for k, v in panel.items())
        and m["panel_sha256"] == fingerprint(panel),
        "Runtime, inputs, roster or budget changed",
    )
    for case_ids, done in (
        ("research_case_ids", "completed_research"),
        ("parsing_batch_ids", "completed_parsing"),
    ):
        require(
            len(set(m[done])) == len(m[done]) and set(m[done]) <= set(m[case_ids]),
            "Invalid completion roster",
        )
    require(
        set(m["results"]) == set(m["completed_research"] + m["completed_parsing"]),
        "Results ledger mismatch",
    )


def bind_result(m, record, *, research):
    require(
        record.get("model") == m["model"] and record.get("effort") == m["effort"],
        "Different model or effort",
    )
    if research:
        key = record["case_id"]
        require(
            key in m["research_case_ids"], "Research case is outside the selected panel"
        )
        require(
            record.get("protocol") == m["protocol"]
            and record.get("input_content_id") == m["snapshot_id"]
            and record["budget"] == m["budget"],
            "Trace protocol, snapshot or budget mismatch",
        )
        require(
            record["task_sha256"] == fingerprint(asdict(RESEARCH[key])),
            "Different research case",
        )
    else:
        key = record["batch_id"]
        require(
            key in m["parsing_batch_ids"], "Parsing batch is outside the selected panel"
        )
        batch = PARSING[key]
        require(
            record.get("case_ids") == [x.case_id for x in batch.items],
            "Parsing items changed or missing",
        )
        require(
            record.get("batch_sha256") == fingerprint(asdict(batch))
            and record.get("protocol") == VERSION,
            "Parsing task changed",
        )
        require(
            isinstance(record.get("raw_output"), str), "Missing raw parsing submission"
        )
    return key
