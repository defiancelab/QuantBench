"""Small, dependency-free helpers. Refuse ambiguous inputs and accidental overwrites."""
import hashlib
import json
import math
import re
import os
from datetime import datetime, timezone
from pathlib import Path

HOUR = 3_600_000
DAY = 24 * HOUR
PERIODS = ("dev0","dev1","v1","v2","v3","test")

def require(condition, message):
    if not condition:
        raise ValueError(message)

def canonical(data):
    return json.dumps(data, allow_nan=False, sort_keys=True, ensure_ascii=False, separators=(",",":"))

def strict(raw):
    def unique(pairs):
        result = {}
        for key,val in pairs:
            require(key not in result, "Duplicate JSON key")
            result[key]=val
        return result
    def number(x):
        f=float(x)
        require(math.isfinite(f), "Non-finite number")
        return f
    return json.loads(raw, object_pairs_hook=unique, parse_constant=number, parse_float=number)

def digest(blob):
    return hashlib.sha256(blob).hexdigest()

def fingerprint(obj):
    return digest(canonical(obj).encode())

def read(p):
    return strict(Path(p).read_bytes())

def save(p, obj):
    path=Path(p)
    body=(json.dumps(obj, allow_nan=False, indent=2, ensure_ascii=False, sort_keys=True)+"\n").encode()
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600), "wb") as f:
        f.write(body)

def iso(ms):
    return datetime.fromtimestamp(ms/1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")

def epoch(s):
    text=str(s).replace("Z","+00:00")
    text=re.sub(r"\.(\d{1,6})(?=[+-])",lambda m:"."+m[1].ljust(6,"0"),text)
    dt=datetime.fromisoformat(text)
    require(dt.tzinfo is not None,"Use an explicit UTC offset")
    return round(dt.timestamp()*1000)
