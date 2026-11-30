
from __future__ import annotations

import asyncio
import random
import string
import time
from typing import Any, Callable

from . import endpoints as ep
from .config import ClientConfig
from .errors import ApiError, AuthError, CaptchaRequiredError, NetworkError, QrLoginAborted
from .http import AsyncTransport
from .models import AuthTicket, Session

DEFAULT_QR_WAIT = 280.0

def _gen_push_device_id() -> str:
    template = "xxxxxxxxxxxx4xxxyxxxxxxxxxxxxxxx"
    out = []
    for ch in template:
        if ch == "x":
            out.append(random.choice(string.hexdigits.lower()))
        else:
            out.append(format((random.randint(0, 15) & 0x3) | 0x8, "x"))
    return "".join(out)

class AuthClient:

    def __init__(
        self,
        transport: AsyncTransport,
        config: ClientConfig | None = None,
        push_device_id: str | None = None,
    ) -> None:
        self._t = transport
        self._cfg = config or ClientConfig()
        self._push_device_id = push_device_id or _gen_push_device_id()

    def _referer(self) -> str:
        return f"{self._cfg.origin}/"

    def _device_api_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Referer": self._referer()}
        headers.update(self._cfg.device_headers())
        return headers

    def _build_session(self, data: Any) -> Session:
        data = data or {}
        cookie = self._t.cookie_header()
        user_id = str(
            data.get("user_id") or data.get("id") or data.get("userId") or ""
        )
        return Session(
            user_id=user_id,
            cookie=cookie,
            server=self._cfg.server,
            name=str(data.get("name") or ""),
            avatar=str(data.get("avatar") or "").replace("http://", "https://"),
            school=str(data.get("school") or ""),
            raw=dict(data) if isinstance(data, dict) else {},
        )

    async def create_qr_ticket(self) -> AuthTicket:
        data = await self._t.get(
            ep.LOGIN_PRE_INFO.path,
            headers={"Accept": "application/json", "Referer": self._referer()},
        )
        data = data or {}
        ticket = data.get("token")
        if not ticket:
            raise AuthError("未获得登录票据（pre-info 响应缺 token）")
        return AuthTicket(
            ticket=str(ticket),
            qr_url=str(data.get("qrContent") or data.get("qr_url") or ""),
            qr_image=str(data.get("qrImage") or data.get("qr_image") or ""),
        )

    async def poll_auth_status(self, ticket: str) -> Session | None:
        try:
            data = await self._t.post(
                ep.LOGIN_POLL.path,
                json={"token": ticket},
                headers=self._device_api_headers(),
                timeout=self._cfg.long_poll_timeout,
            )
        except (NetworkError, ApiError):
            return None
        return self._build_session(data)

    async def login_with_qr(
        self,
        *,
        wait: float = DEFAULT_QR_WAIT,
        on_qr: Callable[[AuthTicket], None] | None = None,
    ) -> Session:
        ticket = await self.create_qr_ticket()
        if on_qr is not None:
            on_qr(ticket)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            session = await self.poll_auth_status(ticket.ticket)
            if session is not None:
                await self._try_enrich(session)
                return session
            await asyncio.sleep(self._cfg.poll_interval)
        raise QrLoginAborted("扫码登录超时，请重新发起")

    async def request_sms_code(
        self,
        phone: str,
        *,
        ticket: str = "",
        rand: str = "",
        temp_cookie: str | None = None,
    ) -> None:
        phone = str(phone).strip()
        pc_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Referer": f"{self._cfg.origin}/web",
        }

        if ticket and rand:
            await self._t.post(
                ep.SMS_SEND_PC.path,
                json={
                    "mobile": phone,
                    "login": True,
                    "hcaptcha_token": "",
                    "randstr": rand,
                    "ticket": ticket,
                },
                headers=pc_headers,
            )
            return

        headers = self._device_api_headers()
        payload = {"phoneNumber": phone, "email": "", "ticket": "", "rand": ""}
        try:
            await self._t.post(ep.SMS_SEND.path, json=payload, headers=headers)
            return
        except (NetworkError, ApiError) as exc:
            raise ApiError(
                "发送短信验证码需要先通过腾讯防水墙（滑块验证），本项目不绕过验证码。"
                "请改用「扫码登录」；或先在雨课堂网页版过完滑块，"
                f"把 ticket/rand 填进来再重试。〔上游原话：{exc}〕",
                code=getattr(exc, "code", None),
            ) from exc

    async def probe_session(self, session: Session) -> bool:
        self._t.set_cookie_header(session.cookie)
        try:
            payload = await self._t.get(
                "/api/v3/user/basic-info",
                headers=self._device_api_headers(),
                raw=True,
            )
        except (NetworkError, ApiError):
            return True

        if not isinstance(payload, dict):
            return True
        code = payload.get("code")
        if code in (50000, 401, "50000", "401"):
            return False
        data = payload.get("data")
        if isinstance(data, dict) and (data.get("id") or data.get("user_id")):
            return True
        return True

    async def verify_sms_code(
        self,
        phone: str,
        code: str,
        *,
        temp_cookie: str | None = None,
    ) -> None:
        payload = {"phoneNumber": str(phone).strip(), "email": "", "code": str(code).strip()}
        headers = self._device_api_headers()
        if temp_cookie:
            headers["Cookie"] = temp_cookie
        try:
            await self._t.post(ep.SMS_VERIFY.path, json=payload, headers=headers)
        except NetworkError:
            return
        except ApiError as exc:
            raise AuthError(str(exc) or "验证码错误", code=exc.code) from exc

    async def login_with_sms(
        self,
        phone: str,
        code: str,
        *,
        ticket: str = "",
        rand: str = "",
        temp_cookie: str | None = None,
        skip_verify: bool = False,
    ) -> Session:
        phone_norm = str(phone).strip()
        code_norm = str(code).strip()

        if not skip_verify and not code_norm:
            await self.verify_sms_code(phone_norm, code_norm, temp_cookie=temp_cookie)

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Referer": f"{self._cfg.origin}/web",
        }
        if temp_cookie:
            headers["Cookie"] = temp_cookie

        data = await self._t.post(
            "/pc/login/verify_pwd_login/",
            json={"type": "PC", "name": phone_norm, "pwd": code_norm},
            headers=headers,
        )

        session = self._build_session(data if isinstance(data, dict) else {})
        await self._try_enrich(session)
        return session

    async def login_with_password(
        self,
        phone: str,
        password: str,
        *,
        ticket: str = "",
        rand: str = "",
        temp_cookie: str | None = None,
    ) -> Session:
        return await self._login_app(
            {
                "type": 1,
                "phoneNumber": str(phone).strip(),
                "password": password,
                "email": "",
                "code": "",
                "pushDeviceId": self._push_device_id,
                "ticket": ticket,
                "rand": rand,
            },
            temp_cookie=temp_cookie,
        )

    async def _login_app(self, payload: dict[str, Any], *, temp_cookie: str | None = None) -> Session:
        headers = self._device_api_headers()
        if temp_cookie:
            headers["Cookie"] = temp_cookie
        data = await self._t.post(ep.LOGIN_APP.path, json=payload, headers=headers)
        session = self._build_session(data)
        await self._try_enrich(session)
        return session

    async def _try_enrich(self, session: Session) -> None:
        try:
            await self.fetch_profile(session)
        except (ApiError, NetworkError):
            pass

    async def fetch_profile(self, session: Session) -> Session:
        self._t.set_cookie_header(session.cookie)
        data = await self._t.get(
            ep.USER_INFO.path,
            headers={"Accept": "application/json", "Referer": self._referer()},
        )
        data = data or {}
        profile = data.get("user_profile") or data.get("user") or {}
        if not isinstance(profile, dict):
            profile = {}
        name = profile.get("name") or profile.get("nickname") or ""
        school = (
            profile.get("school")
            or data.get("school_name")
            or data.get("school")
            or ""
        )
        avatar = profile.get("avatar") or profile.get("avatar_96") or ""
        profile_uid = profile.get("user_id") or profile.get("id") or data.get("user_id")
        if profile_uid:
            session.user_id = str(profile_uid)
        session.name = str(name or session.name)
        session.school = str(school or session.school)
        session.avatar = str(avatar or session.avatar).replace("http://", "https://")
        session.cookie = self._t.cookie_header() or session.cookie
        return session

    async def validate_session(self, session: Session) -> bool:
        try:
            await self.fetch_profile(session)
            return True
        except (ApiError, NetworkError):
            return False

    def require_captcha(self) -> CaptchaRequiredError:
        return CaptchaRequiredError("短信登录需要腾讯防水墙凭据（ticket/rand）")
