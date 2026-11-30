
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TYPE_LESSON = 14
TYPE_QUIZ = 4

_TYPE_NAMES = {
    TYPE_LESSON: "课堂",
    TYPE_QUIZ: "章节测验",
}

@dataclass(slots=True)
class Activity:

    activity_id: str
    courseware_type: int
    courseware_id: str
    title: str
    classroom_id: str = ""
    classroom_name: str = ""
    course_id: str = ""
    course_name: str = ""
    teacher: str = ""
    avatar: str = ""
    create_time: float | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_lesson(self) -> bool:
        return self.courseware_type == TYPE_LESSON

    @property
    def is_quiz(self) -> bool:
        return self.courseware_type == TYPE_QUIZ

    @property
    def type_name(self) -> str:
        return _TYPE_NAMES.get(self.courseware_type, f"类型{self.courseware_type}")

    def to_dict(self) -> dict[str, Any]:
        import time as _t

        return {
            "activity_id": self.activity_id,
            "courseware_type": self.courseware_type,
            "type_name": self.type_name,
            "courseware_id": self.courseware_id,
            "title": self.title,
            "classroom_id": self.classroom_id,
            "classroom_name": self.classroom_name,
            "course_name": self.course_name,
            "teacher": self.teacher,
            "avatar": self.avatar,
            "create_time": self.create_time,
            "create_text": (
                _t.strftime("%Y-%m-%d %H:%M", _t.localtime(self.create_time))
                if self.create_time
                else ""
            ),
            "is_lesson": self.is_lesson,
            "is_quiz": self.is_quiz,
        }

def _sec(v: Any) -> float | None:
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n / 1000.0 if n > 1e11 else n

def parse_activities(payload: Any) -> list[Activity]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        inner = payload.get("data")
        items = inner if isinstance(inner, list) else []
    else:
        return []

    out: list[Activity] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = it.get("coursewareId")
        if cid is None:
            continue
        try:
            ctype = int(it.get("coursewareType") or 0)
        except (TypeError, ValueError):
            ctype = 0
        out.append(
            Activity(
                activity_id=str(it.get("id") or ""),
                courseware_type=ctype,
                courseware_id=str(cid),
                title=str(it.get("coursewareTitle") or ""),
                classroom_id=str(it.get("classroomId") or ""),
                classroom_name=str(it.get("classroomName") or ""),
                course_id=str(it.get("courseId") or ""),
                course_name=str(it.get("courseName") or ""),
                teacher=str(it.get("teacher") or ""),
                avatar=str(it.get("avatar") or ""),
                create_time=_sec(it.get("createTime")),
                raw=it,
            )
        )
    return out

@dataclass(slots=True)
class UpcomingExam:

    exam_id: str
    title: str
    kind: str = ""
    classroom_id: str = ""
    classroom_name: str = ""
    start_time: float | None = None
    end_time: float | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def deadline_text(self) -> str:
        import time as _t

        if not self.end_time:
            return "无截止"
        return _t.strftime("%Y-%m-%d %H:%M", _t.localtime(self.end_time))

    @property
    def overdue(self) -> bool:
        import time as _t

        return bool(self.end_time and self.end_time < _t.time())

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam_id": self.exam_id,
            "title": self.title,
            "kind": self.kind,
            "classroom_id": self.classroom_id,
            "classroom_name": self.classroom_name,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "deadline_text": self.deadline_text,
            "overdue": self.overdue,
        }

def parse_upcoming_exam(payload: Any) -> list[UpcomingExam]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        data = payload
    items = data.get("upcomingExam")
    if not isinstance(items, list):
        return []

    out: list[UpcomingExam] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        eid = it.get("id")
        if eid is None:
            continue
        out.append(
            UpcomingExam(
                exam_id=str(eid),
                title=str(it.get("title") or ""),
                kind=str(it.get("type") or ""),
                classroom_id=str(it.get("classroom_id") or ""),
                classroom_name=str(it.get("classroom_name") or ""),
                start_time=_sec(it.get("start_time")),
                end_time=_sec(it.get("end_time")),
                raw=it,
            )
        )
    return out
