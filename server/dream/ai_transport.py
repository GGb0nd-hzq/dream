
from __future__ import annotations

import json as _json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:
    import httpx

    _HAS_HTTPX = True
except Exception:
    httpx = None
    _HAS_HTTPX = False

class TransportError(Exception):
    pass

class TransportTimeout(TransportError):
    pass

def _post_stdlib(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str]:
    body = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", "replace")
        except Exception:
            text = ""
        return exc.code, text
    except socket.timeout as exc:
        raise TransportTimeout(f"请求超时（{timeout:.0f} 秒）") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout):
            raise TransportTimeout(f"请求超时（{timeout:.0f} 秒）") from exc
        raise TransportError(str(reason)) from exc
    except OSError as exc:
        raise TransportError(str(exc)) from exc

async def post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str]:
    if not _HAS_HTTPX:
        import asyncio

        return await asyncio.to_thread(_post_stdlib, url, payload, headers, timeout)

    try:
        async with httpx.AsyncClient(timeout=timeout) as cli:
            resp = await cli.post(url, json=payload, headers=headers)
            return resp.status_code, resp.text or ""
    except httpx.TimeoutException as exc:
        raise TransportTimeout(f"请求超时（{timeout:.0f} 秒）") from exc
    except httpx.HTTPError as exc:
        raise TransportError(str(exc)) from exc
