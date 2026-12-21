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
    "next pow range reversed round set slice sorted str sum tuple zip Exception IndexError KeyError "
    "TypeError ValueError ZeroDivisionError"
).split()


def _runtime_import(name, *args, **kwargs):
    # CPython and NumPy C functions resolve these during ordinary operations
    # such as round(ndarray.mean(), 3) and Timestamp.strftime. No model imports.
    if name not in ("numpy._core._methods", "numpy.core._methods", "time", "_strptime"):
        raise ImportError("Library unavailable in this analysis environment")
    return builtins.__import__(name, *args, **kwargs)


def env():
    available = {k: getattr(builtins, k) for k in SAFE}
    available["__import__"] = _runtime_import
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

    namespace = env()
    namespace.update(
        obs=request["obs"],
        load_table=load,
        list_tables=lambda: request["names"],
        result=None,
    )
    exec(compiled, namespace, namespace)
    result = safe(namespace["result"])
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


def main():
    try:
        request = recv()
        compiled = compile(request["code"], "<research>", "exec")
        if request["mode"] == "analytics":
            analytics(request, compiled)
        else:
            strategy(request, compiled)
    except Exception as exc:
        send({"error": (type(exc).__name__ + ": " + str(exc))[:600]})


if __name__ == "__main__":
    main()
