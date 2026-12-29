"""Independent sealed-packet JSON primitives."""
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

class RelevanceValidationError(ValueError):
    pass

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RelevanceValidationError(message)


def _hash(value: Any) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _load(path: Path) -> dict:
    def unique(pairs):
        out = {}
        for key, value in pairs:
            _require(key not in out, "duplicate JSON key")
            out[key] = value
        return out
    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    _require(isinstance(result, dict), "expected JSON object")
    return result


def _index(rows, key="id"):
    _require(isinstance(rows, list), "invalid row list")
    result = {}
    for row in rows:
        identity = row[key]
        _require(isinstance(identity, str) and bool(identity) and identity not in result,
                 "invalid or duplicate row identity")
        result[identity] = row
    return result
