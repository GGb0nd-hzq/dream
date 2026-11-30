
from __future__ import annotations

import asyncio
import time
from typing import Any

from . import endpoints as ep
from .config import ClientConfig
from .errors import NotLiveError
from .http import AsyncTransport
from .activities_client import ActivityMixin
from .models import LESSON_STATUS_LIVE, Course, Lesson, Session
from .util import pick, pick_str

class CourseClient(ActivityMixin):

    def __init__(self, transport: AsyncTransport, config: ClientConfig | None = None) -> None:
        self._t = transport
        self._cfg = config or ClientConfig()

    def _auth(self, session: Session) -> None:
        self._t.set_cookie_header(session.cookie)

    async def get_on_lesson_classrooms(self, session: Session) -> list[Lesson]:
        self._auth(session)
        data = await self._t.get(
            ep.ON_LESSON.path,
            headers={
                "Accept": "application/json",
                "Referer": f"{self._cfg.origin}/lesson/fullscreen/v3/",
            },
        )
        items = (data or {}).get("onLessonClassrooms") or []
        lessons = [self._parse_lesson(item) for item in items if isinstance(item, dict)]
        return [x for x in lessons if x.is_live and x.lesson_id]

    @staticmethod
    def _parse_lesson(item: dict[str, Any]) -> Lesson:
        raw_status = pick(
            item, "status", "lessonStatus", "lesson_status", "state", default=None
        )
        try:
            status = int(raw_status) if raw_status is not None else LESSON_STATUS_LIVE
        except (TypeError, ValueError):
            status = LESSON_STATUS_LIVE

        return Lesson(
            lesson_id=pick_str(item, "lessonId", "id", "lesson_id"),
            course_name=pick_str(item, "name", "courseName", "course_name"),
            classroom_name=pick_str(item, "classroomName", "classroom_name"),
            status=status,
            joined=bool(pick(item, "joined", "isJoined", "is_joined", default=False)),
            checked_in=bool(
                pick(item, "checkedIn", "isCheckedIn", "is_checked_in", "hasCheckedIn", default=False)
            ),
            raw=item,
        )

    async def wait_for_live_lessons(
        self,
        session: Session,
        *,
        timeout: float | None = None,
        interval: float | None = None,
    ) -> list[Lesson]:
        interval = interval or self._cfg.sniff_interval
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            lessons = await self.get_on_lesson_classrooms(session)
            if lessons:
                return lessons
            if deadline is not None and time.monotonic() >= deadline:
                raise NotLiveError(f"等待 {timeout}s 后仍无进行中课堂")
            await asyncio.sleep(interval)

    async def list_courses(self, session: Session) -> list[Course]:
        self._auth(session)
        data = await self._t.get(
            "/v2/api/web/courses/list",
            params={"identity": 2},
            headers={"Accept": "application/json", "Referer": f"{self._cfg.origin}/web"},
        )
        items = (data or {}).get("list") or []
        courses: list[Course] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            course = item.get("course") or {}
            teacher = item.get("teacher") or {}
            courses.append(
                Course(
                    course_id=str(course.get("id") or ""),
                    classroom_id=str(item.get("classroom_id") or ""),
                    name=str(item.get("name") or course.get("name") or ""),
                    teacher=str(teacher.get("name") or ""),
                    term=str(item.get("term") or ""),
                    raw=item,
                )
            )
        return courses
