"""Runs ONLY in the disposable analysis container. No repository imports."""

import builtins
import copy
import json
import math
import statistics
import sys

import numpy as np
import pandas as pd

SAFE = (
    "abs all any bool dict divmod enumerate filter float int isinstance iter len list map max min "
    "next pow range reversed round set slice sorted str sum tuple type zip Exception IndexError KeyError "
    "TypeError ValueError ZeroDivisionError"
).split()

SAFE_IMPORTS = (
    "numpy",
    "pandas",
    "math",
    "statistics",
    "numpy._core._methods",
    "numpy.core._methods",
    "time",
    "_strptime",
)


def _runtime_import(name, *args, **kwargs):
    # Allow only the four preloaded scientific libraries plus internal CPython/NumPy helpers.
    if name not in SAFE_IMPORTS:
        raise ImportError(
            "Library unavailable in this analysis environment (allowed: numpy, pandas, math, statistics)"
        )
    return builtins.__import__(name, *args, **kwargs)


def env(print_fn=None):
    available = {k: getattr(builtins, k) for k in SAFE}
    available["__import__"] = _runtime_import
    available["print"] = print_fn if print_fn is not None else (lambda *a, **kw: None)
    return dict(
        __builtins__=available,
        np=np,
        numpy=np,
        pd=pd,
        pandas=pd,
        math=math,
        statistics=statistics,
    )


def send(obj):
    print(json.dumps(obj, allow_nan=False, separators=(",", ":")), flush=True)


def recv():
    return json.loads(sys.stdin.readline())


def safe(value, depth=0):
    if depth > 8:
        raise ValueError("Result nesting exceeds eight levels")
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, (pd.DataFrame, pd.Series)):
        return safe(
            value.to_dict(orient="records")
            if isinstance(value, pd.DataFrame)
            else value.to_dict(),
            depth + 1,
        )
    if isinstance(value, np.ndarray):
        return safe(value.tolist(), depth + 1)
    if isinstance(value, np.generic):
        return safe(value.item(), depth + 1)
    if isinstance(value, dict):
        return {str(k): safe(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [safe(v, depth + 1) for v in value]
    return str(value)


def analytics(request, compiled):
    import io

    tables = {}

    def load(name):
        if name not in tables:
            send({"load": name})
            msg = recv()
            if "error" in msg:
                raise ValueError(msg["error"])
            if msg["type"] == "text":
                frame = msg["value"]
            elif msg["type"] == "csv":
                frame = pd.read_csv(io.StringIO(msg["value"]))
            else:
                frame = pd.DataFrame(msg["value"])
            tables[name] = frame
        return copy.deepcopy(tables[name])

    logs = []
    log_chars = 0

    def _capture_print(*args, sep=" ", end="\n", **_kw):
        nonlocal log_chars
        if log_chars >= 4000:
            return
        chunk = sep.join(str(a) for a in args) + end
        keep = chunk[: 4000 - log_chars]
        logs.append(keep)
        log_chars += len(keep)

    namespace = env(print_fn=_capture_print)
    namespace.update(
        obs=request["obs"],
        load_table=load,
        list_tables=lambda: request["names"],
        result=None,
    )
    exec(compiled, namespace, namespace)
    raw_res = namespace["result"]
    if raw_res is None and logs:
        raw_res = "".join(logs)
    result = safe(raw_res)
    if len(json.dumps(result, allow_nan=False)) > 65000:
        raise ValueError("Summarize the result to at most 65,000 characters")
    send({"result": result})


def invoke(compiled, bars):
    namespace = env()
    exec(compiled, namespace, namespace)
    fn = namespace.get("compute_weights")
    if not callable(fn):
        raise ValueError("Define compute_weights(bars)")
    weights = fn({s: [r.copy() for r in v] for s, v in bars.items()})
    if not isinstance(weights, dict) or set(weights) != set(bars):
        raise ValueError("Return exactly one weight vector per requested symbol")
    output = {}
    for s, arr in weights.items():
        values = np.asarray(arr)
        if (
            values.shape != (len(bars[s]),)
            or values.dtype.kind not in "fiu"
            or not np.all(np.isfinite(values))
        ):
            raise ValueError(
                "Weight vector must have one finite number per bar for " + s
            )
        output[s] = values.astype(float).tolist()
    return output


def strategy(request, compiled):
    bars = request["bars"]
    if request["mode"] == "stream":
        # Only the warmup and first decision are present. The host commits each
        # prediction before releasing one additional aligned bar.
        while True:
            w = invoke(compiled, bars)
            send({"decision": {s: v[-1] for s, v in w.items()}})
            tick = recv()
            if not tick:
                return
            for s, row in tick.items():
                bars[s].append(row)
    else:
        full = invoke(compiled, bars)
        for stop in request["prefixes"]:
            sub = invoke(compiled, {s: rows[:stop] for s, rows in bars.items()})
            for s, v in sub.items():
                if not np.allclose(v, full[s][:stop], atol=1e-9, rtol=0):
                    send(
                        {
                            "leak": "Historical weights changed when the future was removed"
                        }
                    )
                    return
        send({"weights": full})


def screen(request, compiled):
    namespace = env()
    exec(compiled, namespace, namespace)
    fn = namespace.get("screen")
    if not callable(fn):
        raise ValueError("Define screen(universe)")
    universe = copy.deepcopy(request["universe"])
    shortlist_max = int(request["shortlist_max"])
    raw = fn(universe)
    if isinstance(raw, dict) and "shortlist" in raw:
        items = raw["shortlist"]
        notes = raw.get("notes", {})
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
        notes = {}
    else:
        raise ValueError("screen(universe) must return a list or {'shortlist': [...]}")
    if not isinstance(items, (list, tuple)) or not (1 <= len(items) <= shortlist_max):
        raise ValueError(f"Shortlist must contain 1 to {shortlist_max} entries")
    valid_ids = {a["asset_id"] for a in request["universe"].get("assets", [])}
    out = []
    seen = set()
    for entry in items:
        if isinstance(entry, str):
            aid, score, features = entry, None, {}
        elif isinstance(entry, dict) and isinstance(entry.get("asset_id"), str):
            aid = entry["asset_id"]
            score = entry.get("score")
            features = entry.get("features") if isinstance(entry.get("features"), dict) else {}
        else:
            raise ValueError("Each shortlist item must be an asset_id string or {'asset_id': ...}")
        if aid not in valid_ids or aid in seen:
            raise ValueError("Unknown or duplicate asset_id in shortlist: " + str(aid))
        seen.add(aid)
        if score is not None and (type(score) not in (int, float) or not math.isfinite(score)):
            raise ValueError("Non-finite score for " + aid)
        out.append(dict(asset_id=aid, score=None if score is None else float(score), features=safe(features)))
    payload = {"shortlist": out, "notes": safe(notes)}
    if len(json.dumps(payload, allow_nan=False)) > 65000:
        raise ValueError("Shortlist output exceeds 65,000 characters")
    send({"result": payload})


def main():
    try:
        request = recv()
        compiled = compile(request["code"], "<research>", "exec")
        if request["mode"] == "analytics":
            analytics(request, compiled)
        elif request["mode"] == "screen":
            screen(request, compiled)
        else:
            strategy(request, compiled)
    except Exception as exc:
        send({"error": (type(exc).__name__ + ": " + str(exc))[:600]})


if __name__ == "__main__":
    main()
