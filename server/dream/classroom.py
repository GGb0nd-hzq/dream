
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

from . import endpoints as ep
from .config import DESKTOP_UA, ClientConfig
from .errors import (
    ApiError,
    DynamicCodeRequiredError,
    NetworkError,
    NotLiveError,
    SessionExpired,
)
from .http import AsyncTransport
from .models import LessonTokens, Session
from .util import pick_str

TOKEN_TTL = 4 * 3600.0

CHECKIN_SOURCE = 21

class LessonTokenCache:

    def __init__(self, ttl: float = TOKEN_TTL) -> None:
        self._ttl = ttl
        self._items: dict[str, LessonTokens] = {}

    def get(self, lesson_id: str) -> LessonTokens | None:
        item = self._items.get(str(lesson_id))
        if item is None:
            return None
        if time.time() - item.time > self._ttl:
            self._items.pop(str(lesson_id), None)
            return None
        return item

    def put(self, tokens: LessonTokens) -> None:
        self._items[str(tokens.lesson_id)] = tokens

    def clear(self) -> None:
        self._items.clear()

class ClassroomClient:

    def __init__(
        self,
        transport: AsyncTransport,
        config: ClientConfig | None = None,
        token_cache: LessonTokenCache | None = None,
    ) -> None:
        self._t = transport
        self._cfg = config or ClientConfig()
        self._cache = token_cache or LessonTokenCache()

    @property
    def token_cache(self) -> LessonTokenCache:
        return self._cache

    async def enter_lesson(
        self,
        session: Session,
        lesson_id: str,
        *,
        reuse_cache: bool = True,
    ) -> LessonTokens:
        lesson_id = str(lesson_id)
        if reuse_cache:
            cached = self._cache.get(lesson_id)
            if cached is not None and cached.lesson_token:
                return cached

        self._t.set_cookie_header(session.cookie)
        cookies = session.cookies
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        headers.update(self._cfg.device_headers())
        uid = str(getattr(session, "user_id", "") or "").strip()
        if uid and not uid.startswith("u_"):
            headers["x-uid"] = uid
        if cookies.get("csrftoken"):
            headers["x-csrftoken"] = cookies["csrftoken"]
        if cookies.get("sessionid"):
            headers["sessionid"] = cookies["sessionid"]

        try:
            resp_headers, data = await self._t.request_full(
                "POST",
                ep.LESSON_CHECKIN.path,
                json={
                    "source": CHECKIN_SOURCE,
                    "lessonId": lesson_id,
                    "joinIfNotIn": True,
                },
                headers=headers,
            )
        except SessionExpired:
            raise
        except ApiError as exc:
            code = exc.code
            if code in (50070, "50070"):
                raise DynamicCodeRequiredError(
                    "该课堂要求现场动态码签到，必须本人扫码"
                ) from exc
            raise ApiError(f"进班签到失败: {exc}", code=code, data=exc.data) from exc

        data = data or {}
        tokens = LessonTokens(
            lesson_id=lesson_id,
            bearer_token=resp_headers.get("set-auth", ""),
            lesson_token=str(pick_str(data, "lessonToken", "lesson_token")),
            user_id=str(session.user_id),
            raw=dict(data),
        )

        try:
            active_id, pres_list = await self.get_presentation_list(session, lesson_id)
            tokens.active_presentation_id = active_id
            tokens.presentation_list = pres_list
        except (ApiError, NetworkError):
            tokens.presentation_list = []
            tokens.active_presentation_id = ""
        except Exception:
            tokens.presentation_list = []
            tokens.active_presentation_id = ""

        self._cache.put(tokens)
        return tokens

    async def fetch_current_presentation(
        self,
        session: Session,
        tokens: LessonTokens,
        *,
        timeout: float = 20.0,
    ) -> "Presentation":
        import asyncio
        import json

        from .presentation import Presentation, parse_presentation, pick_presentation_id

        pres_id = await self.read_presentation_id(session, tokens, timeout=timeout)
        if not pres_id:
            return Presentation(presentation_id="")

        raw = await self._t.get(
            f"/api/v3/lesson/presentation/fetch?presentation_id={pres_id}",
            headers={
                "Accept": "application/json",
                "Referer": f"{self._cfg.origin}/lesson/fullscreen/v3/",
                "Authorization": f"Bearer {tokens.bearer_token}",
                "Cookie": session.cookie,
            },
        )
        return parse_presentation(raw or {}, pres_id)

    async def read_presentation_id(
        self,
        session: Session,
        tokens: LessonTokens,
        *,
        timeout: float = 20.0,
    ) -> str:
        import asyncio
        import json

        from .presentation import pick_presentation_id

        try:
            import websockets
        except ImportError:
            return ""

        headers = {
            "Origin": self._cfg.origin,
            "Referer": f"{self._cfg.origin}/lesson/fullscreen/v3/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/115.0.0.0 Safari/537.36",
            "Cookie": session.cookie,
        }
        try:
            conn = websockets.connect(self._cfg.ws_gateway, additional_headers=headers)
        except TypeError:
            conn = websockets.connect(self._cfg.ws_gateway, extra_headers=headers)

        try:
            ws = await asyncio.wait_for(conn, timeout=timeout)
        except Exception:
            return ""

        try:
            await ws.send(
                json.dumps(
                    {
                        "op": "hello",
                        "userid": str(session.user_id),
                        "avatar": session.avatar,
                        "role": "student",
                        "auth": tokens.lesson_token,
                        "lessonid": str(tokens.lesson_id),
                        "ver": 1,
                    }
                )
            )
            while True:
                msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
                try:
                    data = json.loads(msg)
                except (ValueError, TypeError):
                    continue
                if isinstance(data, dict) and data.get("op") == "hello":
                    pres = pick_presentation_id(data)
                    if pres:
                        return pres
                    return ""
        except Exception:
            return ""
        finally:
            try:
                await ws.close()
            except Exception:
                pass

    async def get_presentation_list(
        self, session: Session, lesson_id: str
    ) -> tuple[str, list[dict[str, Any]]]:
        self._t.set_cookie_header(session.cookie)
        data = await self._t.get(
            ep.LESSON_INFO_V2.path,
            params={"lesson_id": str(lesson_id)},
            headers={
                "Accept": "application/json",
                "Referer": f"{self._cfg.origin}/lesson/fullscreen/v3/{lesson_id}",
                "User-Agent": DESKTOP_UA,
            },
        )
        items = ((data or {}).get("presentationList") or []) if isinstance(data, dict) else []
        pres_list: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            pres_id = pick_str(item, "id", "presentationID", "presentationId")
            if not pres_id:
                continue
            slides = item.get("slides")
            pres_list.append(
                {
                    "id": pres_id,
                    "title": str(item.get("Title") or item.get("title") or "课堂课件"),
                    "slide_count": len(slides) if isinstance(slides, list) else 0,
                }
            )
        active_id = pres_list[0]["id"] if pres_list else ""
        return active_id, pres_list

    async def fetch_presentation(
        self,
        session: Session,
        tokens: LessonTokens,
        presentation_id: str | None = None,
    ) -> dict[str, Any]:
        pres_id = presentation_id or tokens.active_presentation_id
        if not pres_id:
            raise NotLiveError("没有可用的课件 ID（presentation_id 为空）")
        self._t.set_cookie_header(session.cookie)
        headers = {
            "Accept": "application/json",
            "Referer": f"{self._cfg.origin}/lesson/fullscreen/v3/",
        }
        if tokens.bearer_token:
            headers["Authorization"] = f"Bearer {tokens.bearer_token}"
        data = await self._t.get(
            ep.PRESENTATION_FETCH.path,
            params={"presentation_id": str(pres_id)},
            headers=headers,
        )
        data = data or {}
        slides = data.get("slides")
        if isinstance(slides, list):
            for slide in slides:
                if isinstance(slide, dict):
                    cover = slide.get("cover") or ""
                    if cover and not str(cover).startswith("http"):
                        slide["cover_url"] = f"{ep.QINIU_CDN}{cover}"
                    else:
                        slide["cover_url"] = cover
        return data

    @staticmethod
    def build_join_url(lesson_id: str, sign: str, ts: int | str, host: str | None = None) -> str:
        base = (host or ep.host_for("changjiang")).rstrip("/")
        return f"{base}/v2/web/join_lesson?lesson_id={lesson_id}&sign={sign}&ts={ts}"

WsEventHandler = Callable[[dict[str, Any], str], Awaitable[None]]

class LessonChannel:

    HEARTBEAT_INTERVAL = 20.0

    def __init__(
        self,
        session: Session,
        tokens: LessonTokens,
        config: ClientConfig | None = None,
        on_event: WsEventHandler | None = None,
    ) -> None:
        self._session = session
        self._tokens = tokens
        self._cfg = config or ClientConfig()
        self._on_event = on_event
        self._ws: Any = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._closed

    async def connect(self) -> None:
        try:
            import websockets
        except ImportError as exc:
            raise RuntimeError("实时通道需要安装 websockets 库（pip install websockets）") from exc

        origin = self._cfg.origin
        headers = {
            "Origin": origin,
            "Referer": f"{origin}/lesson/fullscreen/v3/",
            "User-Agent": DESKTOP_UA,
            "Cookie": self._session.cookie,
        }
        try:
            connect = websockets.connect(
                self._cfg.ws_gateway, additional_headers=headers
            )
        except TypeError:
            connect = websockets.connect(self._cfg.ws_gateway, extra_headers=headers)

        self._ws = await connect
        self._closed = False
        await self._send(
            {
                "op": "hello",
                "userid": str(self._session.user_id),
                "avatar": self._session.avatar,
                "role": "student",
                "auth": self._tokens.lesson_token,
                "lessonid": str(self._tokens.lesson_id),
                "ver": 1,
            }
        )
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is not None:
            await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def _heartbeat_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self.HEARTBEAT_INTERVAL)
                await self._send({"op": "heartbeat", "lessonid": str(self._tokens.lesson_id)})
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def recv_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", "replace")
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(event, dict) and self._on_event is not None:
                    await self._on_event(event, classify_event(event))
        finally:
            await self.close()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
        if self._ws is not None:
            try:
                await self._send({"op": "leavelesson", "lessonid": str(self._tokens.lesson_id)})
            except Exception:
                pass
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

def classify_event(event: dict[str, Any]) -> str:
    etype = str(event.get("type") or event.get("op") or "").lower()
    if "danmu" in etype:
        return "danmu"
    if isinstance(event.get("timeline"), list):
        return "timeline"
    if "problem" in etype or isinstance(event.get("problem"), dict):
        if event.get("isClosed") is True or "close" in etype or "over" in etype:
            return "close"
        if "limit" in event or "extend" in etype or "addtime" in etype:
            return "extend"
        return "problem"
    if "presentation" in etype or event.get("presentation") or event.get("presentationid"):
        return "presentation"
    return "other"
