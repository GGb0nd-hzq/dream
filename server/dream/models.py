
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

LESSON_STATUS_LIVE = 1

PROBLEM_TYPE_SINGLE = 1
PROBLEM_TYPE_MULTIPLE = 2
PROBLEM_TYPE_VOTE = 3
PROBLEM_TYPE_FILL = 4
PROBLEM_TYPE_SUBJECTIVE = 5

ProblemKind = Literal["single", "multiple", "vote", "fill", "subjective"]

_KIND_BY_TYPE: dict[int, ProblemKind] = {
    PROBLEM_TYPE_SINGLE: "single",
    PROBLEM_TYPE_MULTIPLE: "multiple",
    PROBLEM_TYPE_VOTE: "vote",
    PROBLEM_TYPE_FILL: "fill",
    PROBLEM_TYPE_SUBJECTIVE: "subjective",
}

def parse_cookie_header(cookie: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        part = part.strip()
        if "=" in part:
            name, _, value = part.partition("=")
            out[name.strip()] = value.strip()
    return out

@dataclass(slots=True)
class AuthTicket:

    ticket: str
    qr_url: str = ""
    qr_image: str = ""
    expires_at: float | None = None

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (now if now is not None else time.time()) >= self.expires_at

@dataclass(slots=True)
class Session:

    user_id: str
    cookie: str = ""
    server: str = "yuketang"
    name: str = ""
    avatar: str = ""
    school: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def cookies(self) -> dict[str, str]:
        return parse_cookie_header(self.cookie)

    @property
    def session_id(self) -> str:
        return self.cookies.get("sessionid", "")

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (now if now is not None else time.time()) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("raw", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        return cls(
            user_id=str(data["user_id"]),
            cookie=str(data.get("cookie") or ""),
            server=str(data.get("server") or "yuketang"),
            name=str(data.get("name") or ""),
            avatar=str(data.get("avatar") or ""),
            school=str(data.get("school") or ""),
            created_at=float(data.get("created_at") or time.time()),
            expires_at=data.get("expires_at"),
        )

@dataclass(slots=True)
class Lesson:

    lesson_id: str
    course_name: str = ""
    classroom_name: str = ""
    status: int = LESSON_STATUS_LIVE
    joined: bool = False
    checked_in: bool = False
    start_at: float | None = None
    end_at: float | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_live(self) -> bool:
        return self.status == LESSON_STATUS_LIVE

@dataclass(slots=True)
class Course:

    course_id: str
    classroom_id: str = ""
    name: str = ""
    teacher: str = ""
    term: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

@dataclass(slots=True)
class LessonTokens:

    lesson_id: str
    bearer_token: str = ""
    lesson_token: str = ""
    active_presentation_id: str = ""
    presentation_list: list[dict[str, Any]] = field(default_factory=list)
    checked_in: bool = True
    user_id: str = ""
    time: float = field(default_factory=time.time)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("raw", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LessonTokens":
        return cls(
            lesson_id=str(data.get("lesson_id") or ""),
            bearer_token=str(data.get("bearer_token") or ""),
            lesson_token=str(data.get("lesson_token") or ""),
            active_presentation_id=str(data.get("active_presentation_id") or ""),
            presentation_list=list(data.get("presentation_list") or []),
            checked_in=bool(data.get("checked_in", True)),
            user_id=str(data.get("user_id") or ""),
            time=float(data.get("time") or time.time()),
        )

@dataclass(slots=True)
class ProblemOption:

    key: str
    text: str = ""

@dataclass(slots=True)
class Problem:

    problem_id: str
    lesson_id: str = ""
    pres_id: str = ""
    page: int | None = None
    problem_type: int = PROBLEM_TYPE_SINGLE
    body: str = ""
    options: list[ProblemOption] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    shapes: list[dict[str, Any]] = field(default_factory=list)
    canvas_width: int = 0
    canvas_height: int = 0
    score: float | None = None
    dt: float | None = None
    limit: float = 0
    server_now: float | None = None
    is_closed: bool = False
    is_published: bool = True
    user_answer: Any = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def kind(self) -> ProblemKind:
        return _KIND_BY_TYPE.get(self.problem_type, "single")

    @property
    def is_answered(self) -> bool:
        return self.user_answer is not None

    def is_overdue(self, now: float | None = None) -> bool:
        if self.limit <= 0 or not self.dt:
            return False
        now_sec = now if now is not None else time.time()
        return now_sec - self.dt >= self.limit

    def use_makeup_channel(self, now: float | None = None) -> bool:
        return self.is_closed or self.is_overdue(now)

@dataclass(slots=True)
class Answer:

    problem_id: str
    result: Any
    problem_type: int | None = None
    dt: float | None = None

@dataclass(slots=True)
class SubmitReceipt:

    problem_id: str
    accepted: bool
    already_submitted: bool = False
    code: int | None = None
    message: str = ""
    submitted_at: float = field(default_factory=time.time)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

@dataclass(slots=True)
class Draft:

    problem_id: str
    text: str = ""
    image_paths: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)
