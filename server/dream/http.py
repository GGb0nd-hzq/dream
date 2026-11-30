
from __future__ import annotations

import json
import os
import re
import ssl
import urllib.parse
from http.client import HTTPConnection, HTTPSConnection
from typing import Any, Mapping

try:
    import httpx

    _HAS_HTTPX = True
except Exception:
    httpx = None
    _HAS_HTTPX = False

try:
    import h2

    _HAS_H2 = True
except Exception:
    _HAS_H2 = False

from .config import ClientConfig
from .errors import ApiError, NetworkError, SessionExpired

_IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "DELETE"})

_SESSION_EXPIRED_CODES = frozenset({401, "401"})

def build_ssl_context(verify: bool = True) -> ssl.SSLContext | bool:
    if not verify:
        return False
    try:
        return ssl.create_default_context()
    except (PermissionError, OSError):
        keylog = os.environ.pop("SSLKEYLOGFILE", None)
        try:
            return ssl.create_default_context()
        finally:
            if keylog is not None:
                os.environ["SSLKEYLOGFILE"] = keylog

class AsyncTransport:

    def __init__(
        self,
        config: ClientConfig | None = None,
        client: Any = None,
    ) -> None:
        self._config = config or ClientConfig()
        self._owns_client = client is None
        self._stdlib = False
        self._cookies: dict[str, str] = {}
        self._extra_headers: dict[str, str] = {}

        if client is not None:
            self._client = client
        elif _HAS_HTTPX:
            self._client = httpx.AsyncClient(
                headers=self._config.default_headers(),
                timeout=httpx.Timeout(self._config.request_timeout),
                verify=build_ssl_context(self._config.verify_ssl),
                follow_redirects=True,
                limits=httpx.Limits(
                    max_connections=self._config.max_connections,
                    max_keepalive_connections=self._config.max_keepalive,
                    keepalive_expiry=self._config.keepalive_expiry,
                ),
                http2=_HAS_H2,
            )
        else:
            self._client = None
            self._stdlib = True

    async def aclose(self) -> None:
        if self._owns_client and not self._stdlib and self._client is not None:
            await self._client.aclose()

    async def __aenter__(self) -> "AsyncTransport":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def set_cookies(self, cookies: Mapping[str, str]) -> None:
        for name, value in cookies.items():
            if self._stdlib:
                self._cookies[name] = value
            else:
                self._client.cookies.set(name, value)

    def set_cookie_header(self, cookie: str) -> None:
        for name, value in _parse_cookie(cookie).items():
            if self._stdlib:
                self._cookies[name] = value
            else:
                self._client.cookies.set(name, value)

    def set_header(self, name: str, value: str) -> None:
        if self._stdlib:
            self._extra_headers[name] = value
        else:
            self._client.headers[name] = value

    def cookie_dict(self) -> dict[str, str]:
        if self._stdlib:
            return dict(self._cookies)
        out: dict[str, str] = {}
        for cookie in self._client.cookies.jar:
            out[cookie.name] = cookie.value
        return out

    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookie_dict().items())

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        raw = bool(kwargs.pop("raw", False))
        response = await self._send(method, path, **kwargs)
        payload = self._parse_json(response, self._url(path))
        return payload if raw else self._unwrap(payload)

    async def request_full(self, method: str, path: str, **kwargs: Any) -> tuple[dict[str, str], Any]:
        raw = bool(kwargs.pop("raw", False))
        response = await self._send(method, path, **kwargs)
        payload = self._parse_json(response, self._url(path))
        data = payload if raw else self._unwrap(payload)
        items = response.getheaders() if hasattr(response, "getheaders") else response.headers.items()
        headers = {str(k).lower(): str(v) for k, v in items}
        return headers, data

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.request("POST", path, **kwargs)

    async def get_text(self, path: str, **kwargs: Any) -> str:
        body = await self.get_bytes(path, **kwargs)
        return body.decode("utf-8", "replace")

    async def get_bytes(self, path: str, **kwargs: Any) -> bytes:
        response = await self._send("GET", path, **kwargs)
        body = getattr(response, "body", None)
        if body is None:
            body = response.content
        return body

    def _url(self, path: str) -> str:
        return path if path.startswith("http") else f"{self._config.origin}/{path.lstrip('/')}"

    async def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        timeout = kwargs.pop("timeout", None)
        retries = kwargs.pop("retries", None)
        url = self._url(path)
        method_upper = method.upper()
        attempts = (self._config.max_retries if retries is None else retries) + 1
        retryable = method_upper in _IDEMPOTENT

        hdrs = kwargs.get("headers")
        if hdrs is None:
            hdrs = {}
            kwargs["headers"] = hdrs
        if not any(k.lower() == "user-agent" for k in hdrs):
            hdrs["User-Agent"] = self._config.user_agent or "Mozilla/5.0"

        if self._stdlib:
            return await self._send_stdlib(
                method_upper, url, timeout, attempts, retryable, kwargs
            )

        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                response = await self._client.request(
                    method_upper,
                    url,
                    timeout=timeout if timeout is not None else self._config.request_timeout,
                    **kwargs,
                )
            except httpx.TimeoutException as exc:
                last_error = NetworkError(f"请求超时: {url}")
                if retryable and attempt < attempts - 1:
                    continue
                raise last_error from exc
            except httpx.HTTPError as exc:
                last_error = NetworkError(f"网络错误: {url}: {exc}")
                if retryable and attempt < attempts - 1:
                    continue
                raise last_error from exc

            return response

        raise last_error or NetworkError(f"请求失败: {url}")

    async def _send_stdlib(
        self,
        method: str,
        url: str,
        timeout: float | None,
        attempts: int,
        retryable: bool,
        kwargs: dict[str, Any],
    ) -> "_StdResponse":
        import asyncio

        def _once() -> "_StdResponse":
            return self._send_sync(method, url, timeout, kwargs)

        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return await asyncio.get_event_loop().run_in_executor(None, _once)
            except NetworkError as exc:
                last_error = exc
                if retryable and attempt < attempts - 1:
                    continue
                raise
        raise last_error or NetworkError(f"请求失败: {url}")

    def _send_sync(
        self,
        method: str,
        url: str,
        timeout: float | None,
        kwargs: dict[str, Any],
    ) -> "_StdResponse":
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise NetworkError(f"不支持的协议: {parsed.scheme}")

        headers: dict[str, str] = dict(self._config.default_headers())
        if self._cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        headers.update(self._extra_headers)
        headers.update({str(k): str(v) for k, v in (kwargs.get("headers") or {}).items()})

        body: bytes | None = None
        if kwargs.get("json") is not None:
            body = json.dumps(kwargs["json"], ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif kwargs.get("files") is not None:
            body, ctype = _encode_multipart(kwargs.get("data") or {}, kwargs["files"])
            headers["Content-Type"] = ctype
        elif kwargs.get("data") is not None:
            body = urllib.parse.urlencode(kwargs["data"]).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

        target = parsed.path or "/"
        query_parts: list[str] = []
        if parsed.query:
            query_parts.append(parsed.query)
        extra_params = kwargs.get("params")
        if extra_params:
            if isinstance(extra_params, Mapping):
                query_parts.append(urllib.parse.urlencode(extra_params, doseq=True))
            else:
                query_parts.append(str(extra_params))
        if query_parts:
            target += "?" + "&".join(p for p in query_parts if p)

        scheme_https = parsed.scheme == "https"
        port = parsed.port or (443 if scheme_https else 80)
        conn_kwargs: dict[str, Any] = {"timeout": timeout or self._config.request_timeout}
        if scheme_https:
            ctx = build_ssl_context(self._config.verify_ssl)
            if isinstance(ctx, ssl.SSLContext):
                conn_kwargs["context"] = ctx
        conn_cls = HTTPSConnection if scheme_https else HTTPConnection
        conn = conn_cls(parsed.hostname, port, **conn_kwargs)

        try:
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except ssl.SSLError as exc:
            raise NetworkError(f"TLS 握手失败: {exc}") from exc
        except OSError as exc:
            raise NetworkError(f"网络错误: {url}: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

        for hname, hvalue in resp.getheaders():
            if str(hname).lower() != "set-cookie":
                continue
            for name, value in _parse_set_cookie(str(hvalue)).items():
                if name:
                    self._cookies[name] = value

        return _StdResponse(resp.status, dict(resp.getheaders()), data)

    @staticmethod
    def _parse_json(response: Any, url: str) -> Any:
        status = getattr(response, "status_code", None)
        if status is None:
            status = getattr(response, "status", 200)
        if status == 401:
            raise SessionExpired("会话已失效，请重新登录", code=401)
        if status >= 500:
            raise NetworkError(f"服务端错误 HTTP {status}: {url}")

        body = getattr(response, "body", None)
        if body is not None:
            if not body:
                return {}
            try:
                return json.loads(body.decode("utf-8", "replace"))
            except ValueError as exc:
                raise ApiError(f"响应不是合法 JSON（HTTP {status}）", code=status) from exc

        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(
                f"响应不是合法 JSON（HTTP {status}）",
                code=status,
            ) from exc

    @staticmethod
    def _unwrap(payload: Any) -> Any:
        if not isinstance(payload, dict):
            return payload

        has_data_key = "data" in payload
        has_meta = any(
            key in payload
            for key in (
                "code", "error", "errcode", "errno",
                "success", "message", "msg", "errmsg",
            )
        )
        if not has_meta:
            return payload

        code = payload.get(
            "code",
            payload.get("errcode", payload.get("errno", payload.get("error"))),
        )
        success = payload.get("success")
        message = payload.get("msg") or payload.get("message") or payload.get("errmsg") or ""

        ok_code = code in (None, 0, "0", 200, "200")
        failed = success is False or (success is not True and not ok_code)

        if not failed and not has_data_key:
            return payload

        if failed:
            if code in _SESSION_EXPIRED_CODES:
                raise SessionExpired(message or "会话已失效", code=code)
            raise ApiError(message or "接口返回失败", code=code, data=payload.get("data"))

        return payload.get("data")

class _StdResponse:

    __slots__ = ("status", "status_code", "_headers", "body")

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.status_code = status
        self._headers = headers
        self.body = body

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers.items())

    def getheader(self, name: str) -> str | None:
        for key, value in self._headers.items():
            if key.lower() == name.lower():
                return value
        return None

    def json(self) -> Any:
        if not self.body:
            return {}
        return json.loads(self.body.decode("utf-8", "replace"))

def _encode_multipart(fields: Mapping[str, Any], files: Mapping[str, Any]) -> tuple[bytes, str]:
    boundary = "----Dream" + os.urandom(8).hex()
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(str(value).encode("utf-8") + b"\r\n")
    for name, item in files.items():
        filename, data, content_type = item
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode()
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        chunks.append(bytes(data) + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

def _parse_cookie(cookie: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        part = part.strip()
        if "=" in part:
            name, _, value = part.partition("=")
            out[name.strip()] = value.strip()
    return out

_COOKIE_ATTRS = frozenset(
    {
        "path",
        "domain",
        "expires",
        "max-age",
        "secure",
        "httponly",
        "samesite",
        "priority",
        "partitioned",
        "version",
        "comment",
    }
)

def _split_combined_set_cookie(header: str) -> list[str]:
    text = header or ""
    if not text:
        return []
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == ",":
            rest = text[i + 1 :].lstrip()
            m = re.match(r"[A-Za-z0-9_\-]+\s*=", rest)
            if m:
                parts.append("".join(buf).strip())
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())
    return [p for p in parts if p]

def _parse_set_cookie(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for one in _split_combined_set_cookie(header):
        for part in one.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, _, value = part.partition("=")
            key = name.strip()
            if not key or key.lower() in _COOKIE_ATTRS:
                continue
            out[key] = value.strip()
    return out
