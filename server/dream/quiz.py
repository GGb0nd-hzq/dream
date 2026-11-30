
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from . import endpoints as ep
from .config import ClientConfig
from .errors import ApiError, UploadLimitError
from .http import AsyncTransport
from .models import (
    Answer,
    Draft,
    LessonTokens,
    Problem,
    ProblemOption,
    Session,
    SubmitReceipt,
)

if TYPE_CHECKING:
    from .classroom import ClassroomClient

MAX_DRAFT_IMAGES = 9

SUBMIT_TIMEOUT = 9.0

def _read_upload(item: str | Path | tuple[str, bytes]) -> bytes:
    if isinstance(item, tuple):
        return bytes(item[1])
    return Path(item).read_bytes()

def objective_result(labels: Iterable[str]) -> list[str]:
    return sorted({str(label).strip().upper() for label in labels if str(label).strip()})

def fill_result(answers: Iterable[str]) -> list[str]:
    return [str(a) for a in answers]

def subjective_result(
    text: str,
    pics: Iterable[dict[str, str]] = (),
    videos: Iterable[dict[str, str]] = (),
) -> dict[str, Any]:
    return {
        "content": str(text),
        "pics": [dict(p) for p in pics],
        "videos": [dict(v) for v in videos],
    }

def normalize_dt(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number / 1000.0 if number > 1e10 else number

def _as_url_list(value: Any) -> list[str]:
    out: list[str] = []
    if not value:
        return out
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        url = value.get("url") or value.get("src") or value.get("pic") or value.get("image")
        return [str(url)] if url else []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                url = (
                    item.get("url")
                    or item.get("src")
                    or item.get("pic")
                    or item.get("image")
                    or item.get("imageUrl")
                )
                if url:
                    out.append(str(url))
    return out

def _parse_images(obj: dict[str, Any]) -> list[str]:
    for key in ("images", "Images", "image_urls", "imageUrls", "image", "img"):
        urls = _as_url_list(obj.get(key))
        if urls:
            return urls
    return []

def _num(value: Any) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if n == n and n not in (float("inf"), float("-inf")) else 0.0

def _parse_shapes(obj: dict[str, Any]) -> list[dict[str, Any]]:
    raw = obj.get("shapes") or obj.get("Shapes") or obj.get("shape") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []

    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = (
            item.get("url")
            or item.get("src")
            or item.get("pic")
            or item.get("image")
            or item.get("imageUrl")
        )
        if not url:
            continue
        out.append(
            {
                "url": str(url),
                "left": _num(item.get("left", item.get("x", item.get("Left")))),
                "top": _num(item.get("top", item.get("y", item.get("Top")))),
                "width": _num(item.get("width", item.get("w", item.get("Width")))),
                "height": _num(item.get("height", item.get("h", item.get("Height")))),
            }
        )
    return out

def _parse_canvas(obj: dict[str, Any]) -> tuple[int, int]:
    w = _num(obj.get("width") if obj.get("width") is not None else obj.get("Width"))
    h = _num(obj.get("height") if obj.get("height") is not None else obj.get("Height"))
    return int(w), int(h)

def parse_problem(
    obj: dict[str, Any],
    *,
    lesson_id: str = "",
    pres_id: str = "",
    page: int | None = None,
) -> Problem:
    problem_id = str(
        obj.get("prob") or obj.get("problemid") or obj.get("problemId") or obj.get("id") or ""
    )
    raw_type = (
        obj.get("problemType")
        if obj.get("problemType") is not None
        else obj.get("problemtype")
        if obj.get("problemtype") is not None
        else obj.get("problem_type")
        if obj.get("problem_type") is not None
        else obj.get("type")
    )
    try:
        problem_type = int(raw_type) if raw_type is not None else 1
    except (TypeError, ValueError):
        problem_type = 1

    body = str(
        obj.get("body")
        or obj.get("Body")
        or obj.get("content")
        or obj.get("Content")
        or obj.get("stem")
        or obj.get("Stem")
        or obj.get("desc")
        or ""
    )

    raw_options = (
        obj.get("bullets")
        or obj.get("Bullets")
        or obj.get("options")
        or obj.get("Options")
        or obj.get("blanks")
        or obj.get("Blanks")
        or []
    )
    options: list[ProblemOption] = []
    if isinstance(raw_options, list):
        for idx, item in enumerate(raw_options):
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("label") or item.get("content") or "")
            else:
                text = str(item)
            options.append(ProblemOption(key=chr(ord("A") + idx), text=text))

    answered_flag = any(
        bool(obj.get(k))
        for k in ("isSubmitted", "isCompleted", "answered", "isAnswered", "is_answered", "has_answered")
    )
    user_answer = (
        obj.get("user_answer")
        if obj.get("user_answer") is not None
        else obj.get("my_answer")
        if obj.get("my_answer") is not None
        else obj.get("result")
        if obj.get("result") is not None
        else obj.get("answer")
    )

    images = _parse_images(obj)
    shapes = _parse_shapes(obj)
    canvas_w, canvas_h = _parse_canvas(obj)

    return Problem(
        problem_id=problem_id,
        lesson_id=lesson_id,
        pres_id=str(obj.get("presId") or pres_id),
        page=page,
        problem_type=problem_type,
        body=body,
        options=options,
        images=images,
        shapes=shapes,
        canvas_width=canvas_w,
        canvas_height=canvas_h,
        score=float(obj["score"]) if obj.get("score") is not None else None,
        dt=normalize_dt(obj.get("dt") if obj.get("dt") is not None else obj.get("time")),
        limit=float(obj.get("limit") if obj.get("limit") is not None else obj.get("timelimit") or 0),
        server_now=normalize_dt(obj.get("now") if obj.get("now") is not None else obj.get("serverNow")),
        is_closed=bool(obj.get("isClosed")),
        is_published=bool(obj.get("isPublished", True)),
        user_answer=user_answer if (answered_flag or user_answer is not None) else None,
        raw=obj,
    )

def problems_from_presentation(data: dict[str, Any], *, lesson_id: str = "") -> list[Problem]:
    problems: list[Problem] = []
    pres_id = str(data.get("PresentationID") or data.get("presentation_id") or "")
    slides = data.get("slides") or []
    if not isinstance(slides, list):
        return problems
    for idx, slide in enumerate(slides):
        if not isinstance(slide, dict):
            continue
        obj = slide.get("problem")
        if not isinstance(obj, dict):
            continue
        problems.append(
            parse_problem(obj, lesson_id=lesson_id, pres_id=pres_id, page=idx + 1)
        )
    return problems

class QuizClient:

    def __init__(
        self,
        transport: AsyncTransport,
        config: ClientConfig | None = None,
        classroom: "ClassroomClient | None" = None,
    ) -> None:
        self._t = transport
        self._cfg = config or ClientConfig()
        self._classroom = classroom

    async def list_problems(
        self,
        session: Session,
        tokens: LessonTokens,
        presentation_id: str | None = None,
    ) -> list[Problem]:
        if self._classroom is None:
            raise RuntimeError("QuizClient 需要绑定 ClassroomClient 才能拉取课件")
        data = await self._classroom.fetch_presentation(session, tokens, presentation_id)
        return problems_from_presentation(data, lesson_id=tokens.lesson_id)

    async def submit_answer(
        self,
        session: Session,
        tokens: LessonTokens,
        problem: Problem,
        answer: Answer | None = None,
        *,
        result: Any = None,
    ) -> SubmitReceipt:
        if answer is not None:
            payload_result = answer.result
            problem_type = answer.problem_type if answer.problem_type is not None else problem.problem_type
            dt = answer.dt if answer.dt is not None else problem.dt
        else:
            payload_result = result
            problem_type = problem.problem_type
            dt = problem.dt
        if payload_result is None:
            raise ApiError("提交内容为空（result 为 None）")

        dt = normalize_dt(dt) or float(int(time.time()))
        makeup = problem.use_makeup_channel()
        if not tokens.bearer_token:
            raise ApiError("缺少 bearer_token，请先 enter_lesson 换取课堂凭据")

        self._t.set_cookie_header(session.cookie)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {tokens.bearer_token}",
            "Referer": f"{self._cfg.origin}/",
        }
        if makeup:
            path = ep.PROBLEM_RETRY.path
            body: dict[str, Any] = {
                "problems": [
                    {
                        "problemId": str(problem.problem_id),
                        "dt": dt,
                        "problemType": problem_type,
                        "result": payload_result,
                        "retry_times": None,
                    }
                ]
            }
        else:
            path = ep.PROBLEM_ANSWER.path
            body = {
                "problemId": str(problem.problem_id),
                "dt": dt,
                "problemType": problem_type,
                "result": payload_result,
            }

        raw = await self._t.request(
            "POST", path, json=body, headers=headers, timeout=SUBMIT_TIMEOUT, raw=True
        )
        return self._receipt(problem.problem_id, raw, makeup=makeup)

    @staticmethod
    def _receipt(problem_id: str, raw: Any, *, makeup: bool) -> SubmitReceipt:
        raw = raw if isinstance(raw, dict) else {}
        inner = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        code = raw.get("code", inner.get("code"))
        try:
            code_int = int(code) if code is not None else None
        except (TypeError, ValueError):
            code_int = None

        already = bool(raw.get("already_submitted")) or code_int == 50028
        accepted = (
            code_int in (0, None)
            or already
            or raw.get("success") is True
        )
        message = str(raw.get("msg") or raw.get("message") or "")
        if not accepted and not already:
            raise ApiError(message or ("补交失败" if makeup else "提交失败"), code=code, data=raw)
        return SubmitReceipt(
            problem_id=str(problem_id),
            accepted=True,
            already_submitted=already,
            code=code_int,
            message=message or ("已提交过，幂等覆盖" if already else "ok"),
            raw=raw,
        )

    async def upload_images(
        self,
        session: Session,
        items: Iterable[str | Path | tuple[str, bytes]],
    ) -> list[dict[str, str]]:
        uploads = list(items)
        if len(uploads) > MAX_DRAFT_IMAGES:
            raise UploadLimitError(f"单题最多 {MAX_DRAFT_IMAGES} 张图片，收到 {len(uploads)} 张")

        token = await self._qiniu_token(session)
        out: list[dict[str, str]] = []
        for item in uploads:
            key = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.jpg"
            body = await self._t.request(
                "POST",
                ep.QINIU_UPLOAD.path,
                data={"token": token, "key": key, "fname": key},
                files={"file": (key, _read_upload(item), "image/jpeg")},
                timeout=self._cfg.upload_timeout,
                raw=True,
            )
            final_key = (body or {}).get("key") or key
            url = f"{ep.QINIU_CDN}{final_key}"
            out.append({"pic": url, "thumb": f"{url}?imageView2/2/w/568"})
        return out

    async def _qiniu_token(self, session: Session) -> str:
        self._t.set_cookie_header(session.cookie)
        payload = {"bucket_name": "cms-attachment", "expired_time": 3600}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Referer": f"{self._cfg.origin}/",
        }
        try:
            data = await self._t.post(ep.QINIU_TOKEN.path, json=payload, headers=headers)
            token = (data or {}).get("token")
            if token:
                return str(token)
        except ApiError:
            pass
        data = await self._t.post(
            f"{ep.host_for('yuketang')}{ep.QINIU_TOKEN.path}",
            json=payload,
            headers={**headers, "Referer": f"{ep.host_for('yuketang')}/"},
        )
        token = (data or {}).get("token")
        if not token:
            raise ApiError("获取七牛上传凭证失败")
        return str(token)

class DraftStore:

    def __init__(self, root: str | Path = "drafts") -> None:
        self._root = Path(root)

    def _path(self, problem_id: str) -> Path:
        safe = "".join(ch for ch in str(problem_id) if ch.isalnum() or ch in "-_")
        return self._root / f"{safe or 'unknown'}.json"

    def save(self, draft: Draft) -> None:
        draft.updated_at = time.time()
        self._root.mkdir(parents=True, exist_ok=True)
        self._path(draft.problem_id).write_text(
            _draft_json(draft), encoding="utf-8"
        )

    def load(self, problem_id: str) -> Draft | None:
        path = self._path(problem_id)
        if not path.exists():
            return None
        import json

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        return Draft(
            problem_id=str(data.get("problem_id") or problem_id),
            text=str(data.get("text") or ""),
            image_paths=list(data.get("image_paths") or []),
            updated_at=float(data.get("updated_at") or 0),
        )

    def list(self) -> list[Draft]:
        import json

        out: list[Draft] = []
        if not self._root.exists():
            return out
        for path in sorted(self._root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            out.append(
                Draft(
                    problem_id=str(data.get("problem_id") or path.stem),
                    text=str(data.get("text") or ""),
                    image_paths=list(data.get("image_paths") or []),
                    updated_at=float(data.get("updated_at") or 0),
                )
            )
        return out

    def delete(self, problem_id: str) -> None:
        path = self._path(problem_id)
        if path.exists():
            path.unlink()

def _draft_json(draft: Draft) -> str:
    import json

    return json.dumps(
        {
            "problem_id": draft.problem_id,
            "text": draft.text,
            "image_paths": draft.image_paths,
            "updated_at": draft.updated_at,
        },
        ensure_ascii=False,
    )
