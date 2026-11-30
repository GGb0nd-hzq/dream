
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .errors import ApiError, NetworkError

TYPE_MULTI = "MultipleChoice"
TYPE_MULTI_MA = "MultipleChoiceMA"
TYPE_SINGLE = "SingleChoice"
TYPE_JUDGE = "Judgement"
TYPE_FILL = "FillBlank"
TYPE_SHORT = "ShortAnswer"
TYPE_POLL = "Polling"

SEPARATE_SUBMIT_TYPES = {TYPE_FILL, TYPE_SHORT}

@dataclass(slots=True)
class Bullet:

    label: str
    left: float = 0.0
    top: float = 0.0
    width: float = 0.0
    height: float = 0.0

@dataclass(slots=True)
class Shape:

    url: str
    kind: str
    left: float = 0.0
    top: float = 0.0
    width: float = 0.0
    height: float = 0.0
    z: int = 0

@dataclass(slots=True)
class QuizProblem:

    problem_id: int
    type: str
    score: float = 0.0
    bullets: list[Bullet] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    finished: bool = False
    has_cache: bool = False
    cached_result: str = ""

    @property
    def is_objective(self) -> bool:
        return self.type not in SEPARATE_SUBMIT_TYPES

    @property
    def option_labels(self) -> list[str]:
        return [b.label for b in self.bullets]

    @property
    def image_urls(self) -> list[str]:
        return [s.url for s in sorted(self.shapes, key=lambda x: x.z) if s.url]

    def to_dict(self) -> dict[str, Any]:
        return {
            "problem_id": self.problem_id,
            "type": self.type,
            "score": self.score,
            "options": self.option_labels,
            "bullets": [
                {"label": b.label, "left": b.left, "top": b.top,
                 "width": b.width, "height": b.height}
                for b in self.bullets
            ],
            "shapes": [
                {"url": s.url, "kind": s.kind, "left": s.left, "top": s.top,
                 "width": s.width, "height": s.height, "z": s.z}
                for s in sorted(self.shapes, key=lambda x: x.z)
            ],
            "images": self.image_urls,
            "finished": self.finished,
            "has_cache": self.has_cache,
            "cached_result": self.cached_result,
            "is_objective": self.is_objective,
        }

@dataclass(slots=True)
class Quiz:

    quiz_id: int
    title: str
    problems: list[QuizProblem] = field(default_factory=list)
    time_limit: int = 0
    deadline_passed: bool = False
    browse_only: bool = False
    is_all_objective: bool = True
    classroom_id: int = 0
    university_id: int = 0
    score: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def total_score(self) -> float:
        return sum(p.score for p in self.problems)

    @property
    def answered_count(self) -> int:
        return sum(1 for p in self.problems if p.cached_result)

    def to_dict(self) -> dict[str, Any]:
        return {
            "quiz_id": self.quiz_id,
            "title": self.title,
            "problem_count": len(self.problems),
            "total_score": self.total_score,
            "answered_count": self.answered_count,
            "time_limit": self.time_limit,
            "deadline_passed": self.deadline_passed,
            "browse_only": self.browse_only,
            "is_all_objective": self.is_all_objective,
            "classroom_id": self.classroom_id,
            "score": self.score,
            "width": float(self.raw.get("Width") or 450),
            "height": float(self.raw.get("Height") or 720),
            "problems": [p.to_dict() for p in self.problems],
        }

_RE_INT_VAR = r'var\s+{}\s*=\s*(-?\d+)\s*;'
_RE_BOOL_VAR = r'var\s+{}\s*=\s*"?(\w+)"?\s*==\s*"?(\w+)"?\s*\?\s*(true|false)'

def _int_var(html: str, name: str, default: int = 0) -> int:
    m = re.search(_RE_INT_VAR.format(re.escape(name)), html)
    return int(m.group(1)) if m else default

def _bool_var(html: str, name: str, default: bool = False) -> bool:
    m = re.search(_RE_BOOL_VAR.format(re.escape(name)), html)
    if not m:
        return default
    left, right, when_true = m.group(1), m.group(2), m.group(3)
    same = left == right
    return (when_true == "true") if same else (when_true != "true")

def _decode_quiz_data(html: str) -> dict[str, Any]:
    for name in ("quizData", "quiz_content"):
        m = re.search(r'var\s+' + name + r'\s*=\s*"([^"]+)"', html)
        if not m:
            continue
        blob = m.group(1).replace("\\/", "/").replace("\\n", "")
        try:
            raw = base64.b64decode(blob)
        except Exception as exc:
            raise ApiError(f"{name} 不是合法 base64：{exc}") from exc
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ApiError(f"{name} 解码后不是合法 JSON：{exc}") from exc
    raise ApiError(
        "页面里既没有 quizData 也没有 quiz_content。"
        "可能原因：测验不存在、已过期，或没有访问权限。"
    )

def parse_score(html: str) -> float | None:
    m = re.search(r'class="myscore">\s*([\d.]+)\s*分', html)
    return float(m.group(1)) if m else None

def _parse_shapes(raw_shapes: Any) -> list[Shape]:
    out: list[Shape] = []
    if not isinstance(raw_shapes, list):
        return out
    for s in raw_shapes:
        if not isinstance(s, dict):
            continue
        out.append(
            Shape(
                url=str(s.get("URL") or ""),
                kind=str(s.get("Type") or ""),
                left=float(s.get("Left") or 0),
                top=float(s.get("Top") or 0),
                width=float(s.get("Width") or 0),
                height=float(s.get("Height") or 0),
                z=int(s.get("ZOrderPosition") or 0),
            )
        )
    return out

def _parse_bullets(raw: Any) -> list[Bullet]:
    out: list[Bullet] = []
    if not isinstance(raw, list):
        return out
    for b in raw:
        if not isinstance(b, dict):
            continue
        out.append(
            Bullet(
                label=str(b.get("Label") or ""),
                left=float(b.get("Left") or 0),
                top=float(b.get("Top") or 0),
                width=float(b.get("Width") or 0),
                height=float(b.get("Height") or 0),
            )
        )
    return out

def _parse_result(prob: dict[str, Any]) -> str:
    raw = prob.get("Result")
    if isinstance(raw, dict):
        ans = raw.get("Answer")
        if ans is None:
            ans = raw.get("answer")
        if isinstance(ans, list):
            return "".join(str(x) for x in ans)
        return str(ans) if ans is not None else ""
    if isinstance(raw, list):
        return "".join(str(x) for x in raw)
    return str(raw) if raw else ""

def parse_quiz_html(html: str, quiz_id: int = 0) -> Quiz:
    if not html or "<html" not in html.lower():
        raise ApiError("响应不是 HTML 页面，可能登录已失效")

    data = _decode_quiz_data(html)

    problems: list[QuizProblem] = []
    for slide in data.get("Slides") or []:
        if not isinstance(slide, dict):
            continue
        prob = slide.get("Problem")
        if not isinstance(prob, dict):
            continue
        pid = prob.get("ProblemID")
        if pid is None:
            continue
        cached = _parse_result(prob)
        problems.append(
            QuizProblem(
                problem_id=int(pid),
                type=str(prob.get("Type") or ""),
                score=float(prob.get("Score") or 0),
                bullets=_parse_bullets(prob.get("Bullets")),
                shapes=_parse_shapes(slide.get("Shapes")),
                finished=bool(prob.get("Finished")),
                has_cache=bool(prob.get("HasCache")),
                cached_result=cached,
            )
        )

    return Quiz(
        quiz_id=quiz_id or _int_var(html, "quizID"),
        title=str(data.get("Title") or ""),
        problems=problems,
        time_limit=_int_var(html, "quizTimeLimit"),
        deadline_passed=_bool_var(html, "quizMoreThanDeadline"),
        browse_only=_bool_var(html, "browse_quiz"),
        is_all_objective=bool(_int_var(html, "isAllObjective", 1)),
        classroom_id=_int_var(html, "classroomID"),
        university_id=_int_var(html, "uvID"),
        score=parse_score(html),
        raw=data,
    )

def build_cache_payload(answers: dict[int, str]) -> dict[str, Any]:
    now = int(time.time())
    return {
        "results": [
            {"problemID": int(pid), "result": str(ans), "time": now}
            for pid, ans in answers.items()
        ]
    }

def build_submit_payload(
    problems: list[QuizProblem],
    answers: dict[int, str],
) -> dict[str, Any]:
    now = int(time.time())
    results = []
    for p in problems:
        if not p.is_objective:
            continue
        results.append(
            {
                "problemID": p.problem_id,
                "result": str(answers.get(p.problem_id, "")),
                "time": now,
            }
        )
    return {"results": results}

def build_retry_payload(quiz_id: int, answers: dict[int, str]) -> dict[str, Any]:
    now = int(time.time())
    return {
        "quiz_id": int(quiz_id),
        "data": [
            {"problem_id": int(pid), "result": str(ans), "submit_time": now}
            for pid, ans in answers.items()
        ],
    }
