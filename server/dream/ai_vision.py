
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from .ai_client import AIClient
from .ai_config import AIConfig, AIAnswer
from .errors import ApiError, NetworkError
from .http import AsyncTransport
from .image_compose import ImageError, Piece, compose
from .models import Session
from .quiz_homework import Quiz, QuizProblem

DEFAULT_CONCURRENCY = 3

class QuizVision:

    def __init__(
        self,
        transport: AsyncTransport,
        ai: AIConfig,
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        scale: float = 2.0,
    ) -> None:
        self._t = transport
        self._ai = ai
        self._client = AIClient(ai)
        self._sem = asyncio.Semaphore(max(1, concurrency))
        self._scale = scale

    async def _fetch(self, url: str, session: Session) -> bytes:
        headers = {
            "Cookie": session.cookie,
            "Referer": "https://www.yuketang.cn/",
            "Accept": "image/png,image/*,*/*",
        }
        return await self._t.get_bytes(url, headers=headers)

    async def build_problem_image(self, problem: QuizProblem, session: Session) -> bytes:
        shapes = [s for s in problem.shapes if s.url]
        if not shapes:
            raise ApiError(
                f"题目 {problem.problem_id} 没有图片碎片，无法识别"
                "（可能这题本来就无需图片，或解析失败）"
            )

        results = await asyncio.gather(
            *[self._fetch(s.url, session) for s in shapes],
            return_exceptions=True,
        )

        pieces: list[Piece] = []
        failed = 0
        for shape, data in zip(shapes, results):
            if isinstance(data, Exception) or not data:
                failed += 1
                continue
            pieces.append(
                Piece(
                    png=data,
                    left=shape.left,
                    top=shape.top,
                    width=shape.width or 1,
                    height=shape.height or 1,
                )
            )

        if not pieces:
            raise ApiError(f"题目 {problem.problem_id} 的图片全部下载失败，无法识别")

        canvas_w = max((p.left + p.width for p in pieces), default=450)
        canvas_h = max((p.top + p.height for p in pieces), default=720)

        try:
            return await asyncio.to_thread(
                compose, pieces, canvas_w, canvas_h, scale=self._scale
            )
        except ImageError as exc:
            raise ApiError(f"题目图合成失败：{exc}") from exc

    async def recognize_one(self, problem: QuizProblem, session: Session) -> AIAnswer:
        async with self._sem:
            try:
                png = await self.build_problem_image(problem, session)
            except (ApiError, NetworkError) as exc:
                return AIAnswer(error=str(exc))
            except Exception as exc:
                return AIAnswer(error=f"准备题目图片失败：{type(exc).__name__}: {exc}")

            return await self._client.recognize(
                png,
                option_labels=problem.option_labels,
                problem_type=problem.type,
                score=problem.score,
            )

    async def recognize_quiz(
        self,
        quiz: Quiz,
        session: Session,
        *,
        only_unanswered: bool = True,
        on_progress: Callable[[int, int, int, AIAnswer], None] | None = None,
    ) -> dict[str, Any]:
        targets = [
            p
            for p in quiz.problems
            if (not only_unanswered) or (not p.cached_result)
        ]
        total = len(targets)
        out: dict[int, AIAnswer] = {}
        done = 0

        async def run(p: QuizProblem) -> None:
            nonlocal done
            ans = await self.recognize_one(p, session)
            out[p.problem_id] = ans
            done += 1
            if on_progress:
                try:
                    on_progress(done, total, p.problem_id, ans)
                except Exception:
                    pass

        await asyncio.gather(*[run(p) for p in targets], return_exceptions=True)

        ok = sum(1 for a in out.values() if a.ok)
        return {
            "answers": {str(pid): a.to_dict() for pid, a in out.items()},
            "total": total,
            "ok": ok,
            "failed": total - ok,
            "model": self._ai.model,
            "protocol": self._ai.protocol,
        }
