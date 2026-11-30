
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .errors import ApiError

ACTYPE_QUIZ = 4

STATUS_TODO = 0
STATUS_DONE = 3

PAGE_SIZE = 20

MAX_PAGES = 6

@dataclass(slots=True)
class PendingQuiz:

    quiz_id: str
    activity_id: int
    title: str
    classroom_id: str
    classroom_name: str = ""
    status: int = STATUS_TODO
    score: float | None = None
    total_score: float = 0.0
    problem_count: int = 0
    limit: int = 0
    deadline: float | None = None
    create_time: float | None = None

    @property
    def done(self) -> bool:
        return self.status != STATUS_TODO

    @property
    def overdue(self) -> bool:
        return self.deadline is not None and self.deadline < time.time()

    @property
    def can_do(self) -> bool:
        return not self.done and not self.overdue

    @property
    def deadline_text(self) -> str:
        if self.deadline is None:
            return "无截止"
        t = time.localtime(self.deadline)
        return time.strftime("%Y-%m-%d %H:%M", t)

    @property
    def sort_key(self) -> tuple[int, float]:
        group = 0 if self.can_do else (1 if self.done else 2)
        return (group, self.deadline or float("inf"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "quiz_id": self.quiz_id,
            "activity_id": self.activity_id,
            "title": self.title,
            "classroom_id": self.classroom_id,
            "classroom_name": self.classroom_name,
            "status": self.status,
            "done": self.done,
            "score": self.score,
            "total_score": self.total_score,
            "problem_count": self.problem_count,
            "limit": self.limit,
            "deadline": self.deadline,
            "deadline_text": self.deadline_text,
            "overdue": self.overdue,
            "can_do": self.can_do,
        }

def _ms_to_sec(v: Any) -> float | None:
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n / 1000.0 if n > 1e11 else n

def parse_activity(raw: dict[str, Any], classroom_id: str = "", classroom_name: str = "") -> PendingQuiz | None:
    if not isinstance(raw, dict):
        return None

    quiz_id = str(raw.get("courseware_id") or "").strip()
    if not quiz_id:
        return None

    act_id = raw.get("id")
    try:
        activity_id = int(act_id) if act_id is not None else 0
    except (TypeError, ValueError):
        activity_id = 0

    score = raw.get("score")
    try:
        score_val = float(score) if score is not None else None
    except (TypeError, ValueError):
        score_val = None

    def _num(key: str, default: float = 0.0) -> float:
        try:
            return float(raw.get(key) or default)
        except (TypeError, ValueError):
            return default

    return PendingQuiz(
        quiz_id=quiz_id,
        activity_id=activity_id,
        title=str(raw.get("title") or raw.get("name") or "（无标题）"),
        classroom_id=str(classroom_id or raw.get("classroom_id") or ""),
        classroom_name=classroom_name,
        status=int(_num("status", STATUS_TODO)),
        score=score_val,
        total_score=_num("total_score"),
        problem_count=int(_num("problem_count")),
        limit=int(_num("limit")),
        deadline=_ms_to_sec(raw.get("deadline")),
        create_time=_ms_to_sec(raw.get("create_time")),
    )

def parse_activities(
    payload: dict[str, Any],
    classroom_id: str = "",
    classroom_name: str = "",
) -> tuple[list[PendingQuiz], bool]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return [], False

    acts = data.get("activities")
    if not isinstance(acts, list):
        return [], False

    out: list[PendingQuiz] = []
    for a in acts:
        p = parse_activity(a, classroom_id, classroom_name)
        if p is not None:
            out.append(p)

    has_more = bool(data.get("has_more"))
    return out, has_more

def summarize(items: list[PendingQuiz]) -> dict[str, Any]:
    todo = [x for x in items if x.can_do]
    done = [x for x in items if x.done]
    overdue = [x for x in items if not x.done and x.overdue]
    return {
        "total": len(items),
        "todo": len(todo),
        "done": len(done),
        "overdue": len(overdue),
        "urgent": sum(
            1 for x in todo if x.deadline is not None and x.deadline - time.time() < 3 * 86400
        ),
    }
