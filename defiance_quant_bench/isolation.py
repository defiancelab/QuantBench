"""Limited, offline model-code tools. Never execute contestant Python on the host."""

from __future__ import annotations

import ast
import contextlib
import functools
import math
import os
from pathlib import Path
import secrets
import select
import subprocess
import time
import uuid

from .common import canonical, fingerprint, require, strict

IMAGE = "defiance-quant-bench-python:local-v2"
WORKER = Path(__file__).with_name("_worker.py")


class SubmissionError(ValueError):
    """The submitted analysis failed, rather than its input archive or runtime."""


class CausalLeakError(SubmissionError):
    """Truncated history changed a past decision."""


SAFE_IMPORTS = frozenset({"numpy", "pandas", "math", "statistics"})


def check_code(code):
    require(
        isinstance(code, str) and 1 <= len(code) <= 25000,
        "Code length must be 1–25,000 characters",
    )
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in SAFE_IMPORTS:
                    raise ValueError(
                        f"Library unavailable: {alias.name}. Only numpy, pandas, math and statistics are allowed."
                    )
        if isinstance(node, ast.ImportFrom):
            if node.level or node.module not in SAFE_IMPORTS:
                raise ValueError(
                    f"Library unavailable: {node.module}. Only numpy, pandas, math and statistics are allowed."
                )
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ValueError("Private attributes are unavailable")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError("Private names are unavailable")


@functools.lru_cache(maxsize=1)
def image_id():
    try:
        name = os.environ.get("DQB_IMAGE", IMAGE)
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", name],
            capture_output=True,
            text=True,
            timeout=8,
            check=True,
        )
        token = result.stdout.strip()
        require(token.startswith("sha256:") and len(token) == 71, "Invalid local image")
        return token
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            f"Analysis image unavailable. Build with docker build -t {IMAGE} sandbox"
        ) from exc


class _Channel:
    def __init__(self, p, deadline):
        self.p = p
        self.deadline = deadline
        self.pending = bytearray()
        self.sent = 0

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Analysis time limit exceeded")
        return left

    def send(self, payload):
        data = memoryview(canonical(payload).encode() + b"\n")
        self.sent += len(data)
        require(self.sent <= 72 * 1024 * 1024, "Too many data bytes in one tool call")
        fd = self.p.stdin.fileno()
        while data:
            if not select.select([], [fd], [], self.remaining())[1]:
                raise TimeoutError("Analysis input timeout")
            data = data[os.write(fd, data[:4096]) :]

    def receive(self):
        fd = self.p.stdout.fileno()
        while b"\n" not in self.pending:
            if not select.select([fd], [], [], self.remaining())[0]:
                raise TimeoutError("Analysis time limit exceeded")
            stream = os.read(fd, 65536)
            if not stream:
                rc = self.p.poll()
                if rc is None:
                    try:
                        rc = self.p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        rc = None
                if rc == 137:
                    raise SubmissionError(
                        "Analysis exceeded container memory limit (768 MB)"
                    )
                if rc is not None and rc not in (0, 125, 126, 127) and self.sent > 0:
                    raise SubmissionError(
                        f"Analysis process terminated unexpectedly (exit {rc})"
                    )
                raise RuntimeError("Analysis container stopped without a result")
            self.pending.extend(stream)
            require(
                len(self.pending) < 8 * 1024 * 1024, "Analysis output exceeds limit"
            )
        line, _, rest = self.pending.partition(b"\n")
        self.pending = rest
        data = strict(line)
        require(
            isinstance(data, dict) and len(data) == 1, "Malformed analysis response"
        )
        if "leak" in data:
            raise CausalLeakError(str(data["leak"])[:200])
        if "error" in data:
            raise SubmissionError(str(data["error"])[:600])
        return data


@contextlib.contextmanager
def worker(request, timeout=60):
    check_code(request["code"])
    name = "dqb-" + uuid.uuid4().hex
    cmd = [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "--name",
        name,
        "-i",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nodev,nosuid,noexec,size=16m",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=40",
        "--memory=768m",
        "--memory-swap=768m",
        "--cpus=1",
        "--user=65534:65534",
        "--ulimit",
        "nofile=128:128",
        "--log-driver=none",
        "--entrypoint=python",
        image_id(),
        "-I",
        "-B",
        "-c",
        WORKER.read_text(),
    ]
    p = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        channel = _Channel(p, time.monotonic() + timeout)
        channel.send(request)
        yield channel
    finally:
        p.stdin.close()
        p.stdout.close()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(
                    ["docker", "rm", "-f", name], capture_output=True, timeout=8
                )
            finally:
                p.kill()
                p.wait(timeout=5)


def run_quant_python(code, *, observations, load_table_fn, list_tables_fn):
    reads = []
    # Only clamped tables are passed on demand. No mounts, environment values,
    # answer keys, user home, archive paths, or other episodes in the container.
    req = dict(mode="analytics", code=code, obs=observations, names=list_tables_fn())
    with worker(req) as io:
        for _ in range(65):
            msg = io.receive()
            if "result" in msg:
                require(len(canonical(msg)) <= 65536, "Analysis result too large")
                return {"result": msg["result"], "tables_read": reads}
            name = msg.get("load")
            require(isinstance(name, str) and len(name) <= 200, "Invalid table request")
            try:
                table = load_table_fn(name)
            except (ValueError, KeyError) as exc:
                io.send({"error": str(exc)[:300]})
                continue
            reads.append(
                {
                    "name": table["source"],
                    "rows": table["rows"],
                    "digest": fingerprint(table),
                }
            )
            io.send(table)
    raise ValueError("Analysis exceeded 64 table reads")


def _finite(x):
    return type(x) in (float, int) and math.isfinite(x) and abs(x) <= 1e6


def compute_weights(code, bars, indices, *, sealed=False):
    """Prefix checks on visible data. No future rows cross the pipe in a locked replay."""
    n = len(next(iter(bars.values())))
    require(indices, "No complete return interval for the selected window")
    if sealed:
        start = indices[0]
        output = {s: [0.0] * n for s in bars}
        with worker(
            dict(
                mode="stream",
                code=code,
                bars={s: v[: start + 1] for s, v in bars.items()},
            ),
            timeout=max(120, min(300, len(indices) * 0.06)),
        ) as io:
            for i in indices:
                previous = io.receive().get("decision")
                if not (
                    isinstance(previous, dict)
                    and set(previous) == set(bars)
                    and all(_finite(x) for x in previous.values())
                ):
                    raise SubmissionError("Invalid locked decision")
                for s, w in previous.items():
                    output[s][i] = w
                io.send(
                    {s: v[i + 1] for s, v in bars.items()} if i < indices[-1] else {}
                )
        return output
    cuts = {max(1, int(n * x)) for x in (0.17, 0.35, 0.51, 0.65, 0.81, 0.93, 0.98)}
    cuts.update((n - 2, n - 1))
    if n >= 30:
        rng = secrets.SystemRandom()
        lo, hi = max(2, indices[0]), min(n - 2, indices[-1])
        if hi > lo + 4:
            cuts.update(rng.sample(range(lo, hi), min(4, hi - lo)))
    with worker(
        dict(mode="visible", code=code, bars=bars, prefixes=sorted(cuts))
    ) as io:
        weights = io.receive().get("weights")
        require(
            isinstance(weights, dict) and set(weights) == set(bars),
            "Wrong strategy output symbols",
        )
        require(
            all(
                isinstance(v, list) and len(v) == n and all(_finite(x) for x in v)
                for v in weights.values()
            ),
            "Invalid strategy weights",
        )
        return weights


def run_screener(code, universe, *, shortlist_max, timeout=30):
    """Execute a contestant screener inside the offline container on one point-in-time round."""
    req = dict(
        mode="screen",
        code=code,
        universe=universe,
        shortlist_max=int(shortlist_max),
    )
    with worker(req, timeout=timeout) as io:
        msg = io.receive()
        result = msg.get("result")
        require(
            isinstance(result, dict) and isinstance(result.get("shortlist"), list),
            "Malformed screener response",
        )
        return result
