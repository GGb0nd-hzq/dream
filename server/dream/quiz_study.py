
from __future__ import annotations

import time
from typing import Any

from .config import ClientConfig
from .errors import ApiError, AuthError, NetworkError
from .http import AsyncTransport
from .models import Session
from .quiz_pending import PendingQuiz
from .quiz_homework import (
    Quiz,
    build_cache_payload,
    build_retry_payload,
    build_submit_payload,
    parse_quiz_html,
)

class QuizStudyClient:

    def __init__(
        self,
        transport: AsyncTransport,
        config: ClientConfig,
        courses: Any = None,
    ) -> None:
        self._t = transport
        self._cfg = config
        self._courses = courses

    def _headers(self, session: Session, quiz_id: int) -> dict[str, str]:
        return {
            "Cookie": session.cookie,
            "Referer": f"{self._cfg.origin}/v/quiz/quiz_result/{quiz_id}/",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "User-Agent": self._cfg.user_agent or "Mozilla/5.0",
        }

    @staticmethod
    def _nocache(path: str) -> str:
        sep = "&" if "?" in path else "?"
        return f"{path}{sep}_={int(time.time() * 1000)}"

    async def _post_json(
        self,
        path: str,
        session: Session,
        quiz_id: int,
        payload: dict[str, Any],
        *,
        allow_802: bool = False,
    ) -> dict[str, Any]:
        try:
            data = await self._t.post(
                self._nocache(path),
                json=payload,
                headers=self._headers(session, quiz_id),
            )
        except AuthError:
            raise
        except NetworkError:
            raise
        if not isinstance(data, dict):
            raise ApiError("测验接口返回的不是 JSON")

        status = data.get("status_code")
        if status in (802, 803) and not allow_802:
            raise ApiError(
                "这份测验已被老师收卷或已超时，不能再作答",
                code=status,
            )
        if data.get("success") is False and status not in (802, 803):
            raise ApiError(str(data.get("msg") or "操作失败"), code=status)
        return data

    async def get_quiz(self, session: Session, quiz_id: int | str) -> Quiz:
        qid = int(quiz_id)
        path = self._nocache(f"/v/quiz/quiz_result/{qid}/")
        html = await self._t.get_text(path, headers=self._headers(session, qid))
        if not html:
            raise ApiError("测验页面是空的，可能已过期或没有权限")
        quiz = parse_quiz_html(html, quiz_id=qid)
        if not quiz.problems:
            raise ApiError("这份测验里没有解析到题目")
        return quiz

    async def start_quiz(self, session: Session, quiz_id: int | str) -> dict[str, Any]:
        qid = int(quiz_id)
        return await self._post_json(
            f"/v/quiz/quiz_info/{qid}/",
            session,
            qid,
            {"operation": "start_quiz"},
            allow_802=True,
        )

    async def cache_answers(
        self,
        session: Session,
        quiz_id: int | str,
        answers: dict[int, str],
    ) -> dict[str, Any]:
        qid = int(quiz_id)
        return await self._post_json(
            f"/v/quiz/cache_each_result/{qid}/",
            session,
            qid,
            build_cache_payload(answers),
        )

    async def answer(
        self,
        session: Session,
        quiz_id: int | str,
        answers: dict[int, str],
    ) -> dict[str, Any]:
        await self.start_quiz(session, quiz_id)
        return await self.cache_answers(session, quiz_id, answers)

    async def list_course_quizzes(
        self,
        session: Session,
        classroom_id: str,
    ) -> list["PendingQuiz"]:
        from .quiz_pending import ACTYPE_QUIZ, PAGE_SIZE, MAX_PAGES, parse_activities

        out: list[PendingQuiz] = []
        page = 0
        while page < MAX_PAGES:
            path = f"/v2/api/web/logs/learn/{classroom_id}"
            try:
                payload = await self._t.get(
                    path,
                    params={
                        "actype": ACTYPE_QUIZ,
                        "page": page,
                        "offset": PAGE_SIZE,
                        "sort": -1,
                    },
                    headers=self._headers(session, 0),
                    raw=True,
                )
            except (ApiError, NetworkError):
                break
            items, has_more = parse_activities(
                payload,
                classroom_id=str(classroom_id),
            )
            out.extend(items)
            if not has_more or not items:
                break
            page += 1
        return out

    async def list_pending_quizzes(
        self,
        session: Session,
        courses: list[Any] | None = None,
        *,
        concurrency: int = 4,
    ) -> dict[str, Any]:
        import asyncio
        from .quiz_pending import summarize

        if courses is None:
            courses = await self._courses.list_courses(session)

        sem = asyncio.Semaphore(max(1, concurrency))
        all_items: list[PendingQuiz] = []

        async def one(c: Any) -> None:
            cid = str(getattr(c, "classroom_id", "") or "")
            cname = str(getattr(c, "name", "") or "")
            if not cid:
                return
            async with sem:
                items = await self.list_course_quizzes(session, cid)
            for it in items:
                it.classroom_name = cname
            all_items.extend(items)

        await asyncio.gather(*[one(c) for c in courses], return_exceptions=True)
        all_items.sort(key=lambda x: x.sort_key)

        return {
            "items": [x.to_dict() for x in all_items],
            "summary": summarize(all_items),
        }

    async def submit_quiz(
        self,
        session: Session,
        quiz: Quiz,
        answers: dict[int, str],
    ) -> dict[str, Any]:
        qid = quiz.quiz_id
        payload = build_submit_payload(quiz.problems, answers)
        if not payload["results"]:
            raise ApiError("没有可提交的客观题")

        try:
            await self.start_quiz(session, qid)
        except (ApiError, NetworkError):
            pass

        return await self._post_json(
            f"/v/quiz/entire_quiz_submit/{qid}/",
            session,
            qid,
            payload,
        )

    async def retry_submit(
        self,
        session: Session,
        quiz_id: int | str,
        answers: dict[int, str],
    ) -> dict[str, Any]:
        qid = int(quiz_id)
        return await self._post_json(
            "/v/quiz/retry_quiz_submit",
            session,
            qid,
            build_retry_payload(qid, answers),
        )
