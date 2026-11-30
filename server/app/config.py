
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from dream.ai_config import AIConfig, mask_key
from dream.models import Session

ROOT = Path(__file__).resolve().parents[2]

REGIONS: dict[str, str] = {
    "yuketang": "雨课堂（通用 www.yuketang.cn）",
    "pro": "雨课堂 Pro（荷塘 pro.yuketang.cn）",
    "changjiang": "长江雨课堂（changjiang.yuketang.cn）",
    "huanghe": "黄河雨课堂（huanghe.yuketang.cn）",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "region": "yuketang",
    "watch": {
        "enabled": False,
        "interval": 15.0,
        "auto_checkin": True,
        "auto_answer": False,
        "auto_submit": False,
        "confidence_threshold": 0.6,
        "answer_delay": 3.0,
        "answer_poll_interval": 8.0,
        "retry_cooldown_minutes": 10.0,
        "require_pushed": True,
    },
    "ai": {
        "enabled": False,
        "protocol": "openai",
        "base_url": "",
        "model": "",
        "api_key": "",
        "max_tokens": 1024,
        "temperature": 0.0,
        "timeout": 90.0,
        "want_reasoning": True,
    },
}

def config_dir() -> Path:
    env = os.environ.get("DREAM_CONFIG_DIR", "").strip()
    return Path(env).expanduser() if env else ROOT / "config"

def config_path() -> Path:
    return config_dir() / "config.json"

def session_path() -> Path:
    return config_dir() / "session.json"

def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out

def _clamp(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:
        return default
    return max(lo, min(hi, number))

def sanitize(config: dict[str, Any]) -> dict[str, Any]:
    cfg = _deep_merge(DEFAULT_CONFIG, config or {})
    region = str(cfg.get("region") or "yuketang").strip().lower()
    if region not in REGIONS:
        region = "yuketang"

    watch = dict(cfg.get("watch") or {})
    watch["enabled"] = bool(watch.get("enabled"))
    watch["interval"] = _clamp(watch.get("interval"), 5, 600, 15.0)
    watch["auto_checkin"] = bool(watch.get("auto_checkin", True))
    watch["auto_answer"] = bool(watch.get("auto_answer"))
    watch["auto_submit"] = bool(watch.get("auto_submit"))
    watch["confidence_threshold"] = _clamp(watch.get("confidence_threshold"), 0, 1, 0.6)
    watch["answer_delay"] = _clamp(watch.get("answer_delay"), 0, 300, 3.0)
    watch["answer_poll_interval"] = _clamp(watch.get("answer_poll_interval"), 3, 120, 8.0)
    watch["retry_cooldown_minutes"] = _clamp(watch.get("retry_cooldown_minutes"), 1, 120, 10.0)
    watch["require_pushed"] = bool(watch.get("require_pushed", True))

    ai_in = dict(cfg.get("ai") or {})
    normalized = AIConfig(
        enabled=bool(ai_in.get("enabled")),
        protocol=str(ai_in.get("protocol") or "openai"),
        base_url=str(ai_in.get("base_url") or ""),
        model=str(ai_in.get("model") or ""),
        api_key=str(ai_in.get("api_key") or ""),
        max_tokens=int(_clamp(ai_in.get("max_tokens"), 64, 8192, 1024)),
        temperature=_clamp(ai_in.get("temperature"), 0, 2, 0.0),
        timeout=_clamp(ai_in.get("timeout"), 10, 300, 90.0),
        want_reasoning=bool(ai_in.get("want_reasoning", True)),
    ).normalized()
    ai = {
        "enabled": normalized.enabled,
        "protocol": normalized.protocol,
        "base_url": normalized.base_url,
        "model": normalized.model,
        "api_key": normalized.api_key,
        "max_tokens": normalized.max_tokens,
        "temperature": normalized.temperature,
        "timeout": normalized.timeout,
        "want_reasoning": normalized.want_reasoning,
    }

    return {"region": region, "watch": watch, "ai": ai}

def load_config() -> dict[str, Any]:
    path = config_path()
    raw: dict[str, Any] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    cfg = sanitize(raw)
    try:
        save_config(cfg)
    except OSError:
        pass
    return cfg

def save_config(config: dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(sanitize(config), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path

def apply_patch(config: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = _deep_merge(config or {}, patch or {})
    old_key = (config or {}).get("ai", {}).get("api_key") or ""
    patch_key = (patch or {}).get("ai", {}).get("api_key")
    if patch_key is None or str(patch_key) == "":
        merged.setdefault("ai", {})
        merged["ai"]["api_key"] = old_key
    return sanitize(merged)

def public_config(config: dict[str, Any]) -> dict[str, Any]:
    cfg = sanitize(config)
    out = json.loads(json.dumps(cfg, ensure_ascii=False))
    key = out["ai"].pop("api_key", "")
    out["ai"]["api_key_masked"] = mask_key(key)
    out["ai"]["api_key_set"] = bool(key)
    out["regions"] = dict(REGIONS)
    return out

def save_session(session: Session) -> Path:
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = session.to_dict()
    payload["saved_at"] = time.time()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

def load_session() -> Session | None:
    path = session_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not str(data.get("cookie") or "").strip():
        return None
    try:
        return Session.from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None

def clear_session() -> None:
    path = session_path()
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
