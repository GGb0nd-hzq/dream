
from __future__ import annotations

from typing import Any, Iterable

_MISSING = object()

def pick(data: Any, *keys: str, default: Any = _MISSING) -> Any:
    if isinstance(data, dict):
        for key in keys:
            if key in data and data[key] is not None:
                return data[key]
    if default is _MISSING:
        raise KeyError(f"字段均不存在: {keys}")
    return default

def pick_str(data: Any, *keys: str, default: str = "") -> str:
    value = pick(data, *keys, default=default)
    return default if value is None else str(value)

def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]

def ensure_keys(data: Any, keys: Iterable[str]) -> dict[str, Any]:
    source = data if isinstance(data, dict) else {}
    return {key: source.get(key) for key in keys}
