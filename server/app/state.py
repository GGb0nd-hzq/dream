
from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from dream.client import RainClassroom
from dream.config import ClientConfig
from dream.models import Lesson, LessonTokens, Problem, Session

from . import config as cfg_mod

MAX_EVENTS = 400

MAX_AI_ATTEMPTS = 3

TICK_BUDGET = 60.0

@dataclass(slots=True)
class CurrentLesson:

    lesson_id: str
    name: str
    classroom_name: str = ""
    tokens: LessonTokens | None = None
    pres_id: str = ""
    pres_resolved_at: float = 0.0
    pres_failed_until: float = 0.0
    entered_at: float = field(default_factory=time.time)

class AppState:

    def __init__(self) -> None:
        self.config: dict[str, Any] = cfg_mod.load_config()
        self.rc: RainClassroom | None = None
        self.session: Session | None = None
        self.session_state: str = "none"

        self.live_lessons: list[Lesson] = []
        self.current: CurrentLesson | None = None
        self.problems: list[Problem] = []
        self.problem_seen: set[str] = set()
        self.submitted: set[str] = set()
        self.ai_answers: dict[str, dict[str, Any]] = {}
        self.ai_attempts: dict[str, int] = {}
        self.checkin_failed: dict[str, float] = {}
        self.notified_lessons: set[str] = set()
        self.entered_lessons: set[str] = set()

        self.exam_obj: Any | None = None
        self.exam: dict[str, Any] | None = None
        self.exam_ai: dict[str, dict[str, Any]] = {}

        self.watch_task: asyncio.Task[None] | None = None
        self.watch_last_poll: float = 0.0
        self.watch_last_error: str = ""

        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self._event_seq: int = 0
        self._lock = asyncio.Lock()

    async def build_client(self) -> RainClassroom:
        old = self.rc
        self.rc = RainClassroom(config=ClientConfig(server=self.config["region"]))
        if old is not None:
            try:
                await old.aclose()
            except Exception:
                pass
        return self.rc

    def require_rc(self) -> RainClassroom:
        if self.rc is None:
            raise RuntimeError("协议客户端尚未初始化")
        return self.rc

    def set_session(self, session: Session, *, persist: bool = True) -> None:
        self.session = session
        self.session_state = "ok" if session.cookie.strip() else "none"
        self.reset_lesson_state()
        if persist and session.cookie.strip():
            cfg_mod.save_session(session)

    def mark_session_expired(self) -> None:
        if self.session_state == "ok":
            self.session_state = "expired"
            self.log("session", "登录会话已失效，请重新扫码登录")

    def logout(self) -> None:
        self.session = None
        self.session_state = "none"
        self.reset_lesson_state()
        self.notified_lessons.clear()
        cfg_mod.clear_session()
        self.log("session", "已退出登录，本地会话文件已删除")

    def reset_lesson_state(self) -> None:
        self.current = None
        self.problems = []
        self.problem_seen.clear()
        self.submitted.clear()
        self.ai_answers.clear()
        self.ai_attempts.clear()
        self.checkin_failed.clear()
        self.entered_lessons.clear()
        self.clear_exam()
        if self.rc is not None:
            try:
                self.rc.classroom.token_cache.clear()
            except Exception:
                pass

    def clear_exam(self) -> None:
        self.exam_obj = None
        self.exam = None
        self.exam_ai = {}

    def log(self, kind: str, message: str, data: Any = None) -> dict[str, Any]:
        self._event_seq += 1
        event = {
            "seq": self._event_seq,
            "at": time.time(),
            "kind": str(kind),
            "message": str(message),
            "data": data if (data is None or isinstance(data, (dict, list, str, int, float, bool))) else str(data),
        }
        self._events.append(event)
        return event

    def events_since(self, since: int, limit: int = MAX_EVENTS) -> list[dict[str, Any]]:
        return [e for e in self._events if e["seq"] > since][-limit:]

    def set_current_lesson(self, lesson: Lesson, tokens: LessonTokens) -> None:
        self.problems = []
        self.problem_seen.clear()
        self.submitted.clear()
        self.ai_answers.clear()
        self.ai_attempts.clear()
        self.current = CurrentLesson(
            lesson_id=str(lesson.lesson_id),
            name=lesson.course_name or lesson.classroom_name or lesson.lesson_id,
            classroom_name=lesson.classroom_name,
            tokens=tokens,
            pres_id=str(tokens.active_presentation_id or ""),
        )

    def clear_current_lesson(self, reason: str) -> None:
        if self.current is None:
            return
        name = self.current.name
        self.current = None
        self.problems = []
        self.log("watch", f"课堂「{name}」已结束：{reason}")

    def _problem_view(self, problem: Problem) -> dict[str, Any]:
        from dataclasses import asdict

        data = asdict(problem)
        data.pop("raw", None)
        suggestion = self.ai_answers.get(problem.problem_id)
        data["ai"] = suggestion
        data["submitted_by_tool"] = problem.problem_id in self.submitted
        data["answered_on_platform"] = problem.user_answer is not None
        data["has_image"] = bool(problem.shapes or problem.images)
        return data

    def status(self) -> dict[str, Any]:
        cfg = self.config
        session = self.session
        current = self.current
        problems_view = [self._problem_view(p) for p in self.problems]

        pending_ai = [
            p for p in self.problems
            if p.problem_id in self.ai_answers
            and self.ai_answers[p.problem_id].get("ok")
            and p.problem_id not in self.submitted
            and p.user_answer is None
        ]

        return {
            "ok": True,
            "service": "dream",
            "version": "1.1.0",
            "time": time.time(),
            "region": cfg["region"],
            "region_label": cfg_mod.REGIONS.get(cfg["region"], cfg["region"]),
            "session": {
                "logged_in": self.session_state == "ok",
                "state": self.session_state,
                "name": session.name if session else "",
                "school": session.school if session else "",
                "avatar": session.avatar if session else "",
                "user_id": session.user_id if session else "",
            },
            "watch": {
                "enabled": bool(cfg["watch"]["enabled"]),
                "running": self.watch_task is not None and not self.watch_task.done(),
                "auto_checkin": bool(cfg["watch"]["auto_checkin"]),
                "auto_answer": bool(cfg["watch"]["auto_answer"]),
                "auto_submit": bool(cfg["watch"]["auto_submit"]),
                "interval": cfg["watch"]["interval"],
                "last_poll": self.watch_last_poll,
                "last_error": self.watch_last_error,
            },
            "lesson": {
                "current": {
                    "lesson_id": current.lesson_id,
                    "name": current.name,
                    "classroom_name": current.classroom_name,
                    "entered_at": current.entered_at,
                    "pres_id": current.pres_id,
                } if current else None,
                "live": [
                    {
                        "lesson_id": l.lesson_id,
                        "name": l.course_name or l.classroom_name or l.lesson_id,
                        "classroom_name": l.classroom_name,
                        "checked_in": l.checked_in,
                        "is_current": current is not None and l.lesson_id == current.lesson_id,
                        "denied": self.checkin_failed.get(l.lesson_id, 0) > time.time(),
                    }
                    for l in self.live_lessons
                ],
                "problems": problems_view,
                "stats": {
                    "total": len(self.problems),
                    "answered": sum(1 for p in self.problems if p.user_answer is not None),
                    "submitted_by_tool": len(self.submitted),
                    "pending_ai": len(pending_ai),
                },
            },
            "ai": {
                "enabled": bool(cfg["ai"]["enabled"]),
                "protocol": cfg["ai"]["protocol"],
                "model": cfg["ai"]["model"],
                "key_set": bool(cfg["ai"]["api_key"]),
            },
            "events_total": self._event_seq,
        }
