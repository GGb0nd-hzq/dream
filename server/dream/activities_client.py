
from __future__ import annotations

from typing import Any

from .activities import (
    Activity,
    UpcomingExam,
    parse_activities,
    parse_upcoming_exam,
)
from .errors import ApiError, NetworkError
from .models import Session

class ActivityMixin:

    def _device_headers(self, session: Session, referer: str = "/") -> dict[str, str]:
        cookies = session.cookies
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Referer": f"{self._cfg.origin}{referer}",
        }
        headers.update(self._cfg.device_headers())
        uid = str(getattr(session, "user_id", "") or "").strip()
        if uid and not uid.startswith("u_"):
            headers["x-uid"] = uid
        if cookies.get("csrftoken"):
            headers["x-csrftoken"] = cookies["csrftoken"]
        if cookies.get("sessionid"):
            headers["sessionid"] = cookies["sessionid"]
        return headers

    async def list_activities(
        self,
        session: Session,
        *,
        page: int = 1,
        count: int = 20,
    ) -> list[Activity]:
        self._t.set_cookie_header(session.cookie)
        payload = await self._t.post(
            "/api/v3/activities/received/",
            json={"page": page, "count": count},
            headers=self._device_headers(session),
            raw=True,
        )
        return parse_activities(payload)

    async def list_upcoming_exams(self, session: Session) -> list[UpcomingExam]:
        self._t.set_cookie_header(session.cookie)
        payload = await self._t.get(
            "/api/v3/classroom/on-lesson-upcoming-exam",
            headers=self._device_headers(session),
            raw=True,
        )
        return parse_upcoming_exam(payload)

    async def classroom_info(self, session: Session, classroom_id: str) -> dict[str, Any]:
        self._t.set_cookie_header(session.cookie)
        payload = await self._t.get(
            "/api/v3/classroom/basic-info",
            params={"classroom_id": classroom_id},
            headers=self._device_headers(session),
            raw=True,
        )
        data = (payload or {}).get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else {}
