
from __future__ import annotations

import asyncio
import time
from typing import Any

from dream.errors import (
    ApiError,
    DynamicCodeRequiredError,
    NetworkError,
    NotLiveError,
    SessionExpired,
)
from dream.models import Lesson, Problem, Session, SubmitReceipt

from . import ai as ai_mod
from .state import AppState, MAX_AI_ATTEMPTS

_UPSTREAM_TIMEOUT = 45.0

PRES_FAIL_COOLDOWN = 60.0

def _lesson_name(lesson: Lesson) -> str:
    return lesson.course_name or lesson.classroom_name or lesson.lesson_id

def _problem_desc(problem: Problem) -> str:
    kind_label = {1: "单选", 2: "多选", 3: "投票", 4: "填空", 5: "主观"}.get(
        problem.problem_type, "题目"
    )
    excerpt = (problem.body or "").strip().replace("\n", " ")[:40]
    if excerpt:
        return f"{kind_label}题「{excerpt}…」"
    return f"{kind_label}题（题干为图片）"

async def checkin_lesson(state: AppState, lesson: Lesson, *, source: str = "手动") -> dict[str, Any]:
    rc = state.require_rc()
    session = state.session
    if session is None:
        raise RuntimeError("尚未登录")
    if state.current is not None and state.current.lesson_id == str(lesson.lesson_id):
        return {"ok": True, "already": True, "message": "已在当前课堂中"}

    name = _lesson_name(lesson)
    lid = str(lesson.lesson_id)
    try:
        tokens = await asyncio.wait_for(
            rc.classroom.enter_lesson(session, lid), timeout=_UPSTREAM_TIMEOUT
        )
    except asyncio.TimeoutError:
        raise NetworkError(f"进班签到超时：{name}")
    except DynamicCodeRequiredError:
        cooldown = float(state.config["watch"]["retry_cooldown_minutes"]) * 60
        state.checkin_failed[lid] = time.time() + cooldown
        state.log(
            "checkin",
            f"课堂「{name}」要求现场动态码签到，必须本人在教室用官方 App 扫码/输码"
            f"（{cooldown/60:.0f} 分钟内不再自动重试）",
            {"lesson_id": lid, "dynamic_code": True},
        )
        return {"ok": False, "dynamic_code": True, "message": "该课堂要求现场动态码，无法免签"}
    except (ApiError, NetworkError) as exc:
        cooldown = float(state.config["watch"]["retry_cooldown_minutes"]) * 60
        state.checkin_failed[lid] = time.time() + cooldown
        state.log("checkin", f"签到课堂「{name}」失败：{exc}", {"lesson_id": lid})
        return {"ok": False, "message": str(exc)}

    state.entered_lessons.add(lid)
    state.set_current_lesson(lesson, tokens)
    state.log(
        "checkin",
        f"已进入并签到课堂「{name}」（{source}）",
        {"lesson_id": lid, "source": source},
    )
    return {"ok": True, "message": f"已签到「{name}」", "lesson_id": lid}

async def ensure_pres_id(state: AppState, *, force: bool = False) -> str:
    cur = state.current
    if cur is None:
        return ""
    if cur.pres_id and not force:
        return cur.pres_id
    now = time.time()
    if now < cur.pres_failed_until and not force:
        return ""

    rc = state.require_rc()
    session = state.session
    if session is None:
        return ""
    if cur.tokens is not None and cur.tokens.active_presentation_id:
        cur.pres_id = str(cur.tokens.active_presentation_id)
        cur.pres_resolved_at = now
        return cur.pres_id
    try:
        pres_id = await asyncio.wait_for(
            rc.classroom.read_presentation_id(session, cur.tokens), timeout=_UPSTREAM_TIMEOUT
        )
    except Exception:
        pres_id = ""
    if pres_id:
        cur.pres_id = str(pres_id)
        cur.pres_resolved_at = now
        return cur.pres_id
    cur.pres_failed_until = now + PRES_FAIL_COOLDOWN
    return ""

async def refresh_problems(state: AppState) -> list[Problem]:
    cur = state.current
    session = state.session
    if cur is None or session is None:
        state.problems = []
        return []

    pres_id = await ensure_pres_id(state)
    rc = state.require_rc()
    try:
        problems = await asyncio.wait_for(
            rc.quiz.list_problems(session, cur.tokens, pres_id or None),
            timeout=_UPSTREAM_TIMEOUT,
        )
    except NotLiveError:
        state.problems = []
        return []
    except (ApiError, NetworkError) as exc:
        state.log("problem", f"刷新题目失败：{exc}")
        return state.problems

    state.problems = list(problems)
    for problem in problems:
        if problem.problem_id and problem.problem_id not in state.problem_seen:
            state.problem_seen.add(problem.problem_id)
            state.log(
                "problem",
                f"发现随堂题：{_problem_desc(problem)}",
                {"problem_id": problem.problem_id, "problem_type": problem.problem_type},
            )
    return state.problems

def is_answer_candidate(state: AppState, problem: Problem) -> bool:
    if not problem.problem_id:
        return False
    if not problem.is_published or problem.is_closed:
        return False
    if problem.user_answer is not None:
        return False
    if problem.problem_id in state.submitted:
        return False
    prev = state.ai_answers.get(problem.problem_id)
    if prev is not None:
        if prev.get("ok"):
            return False
        if state.ai_attempts.get(problem.problem_id, 0) >= MAX_AI_ATTEMPTS:
            return False
    if bool(state.config["watch"]["require_pushed"]):
        if not problem.dt or problem.dt <= 0:
            return False
    return True

async def submit_result(
    state: AppState,
    problem: Problem,
    result: Any,
    *,
    source: str = "手动",
) -> SubmitReceipt:
    rc = state.require_rc()
    session = state.session
    cur = state.current
    if session is None or cur is None:
        raise RuntimeError("当前没有已进入的课堂")
    receipt = await asyncio.wait_for(
        rc.quiz.submit_answer(session, cur.tokens, problem, result=result),
        timeout=_UPSTREAM_TIMEOUT,
    )
    state.submitted.add(problem.problem_id)
    state.log(
        "submit",
        f"已提交 {_problem_desc(problem)}（{source}）",
        {"problem_id": problem.problem_id, "source": source,
         "already_submitted": receipt.already_submitted},
    )
    return receipt

async def submit_ai_answer(state: AppState, problem_id: str, *, force: bool = False) -> dict[str, Any]:
    problem = next((p for p in state.problems if p.problem_id == str(problem_id)), None)
    if problem is None:
        return {"ok": False, "message": "题目不在当前列表中，请先刷新题目"}
    answer = state.ai_answers.get(str(problem_id))
    if not answer or not answer.get("ok"):
        return {"ok": False, "message": "该题没有可用的 AI 建议（先点「AI 解答」）"}
    if not force and problem.problem_id in state.submitted:
        return {"ok": False, "message": "该题已提交过", "already": True}
    result = ai_mod.to_wire_result(problem, answer)
    receipt = await submit_result(state, problem, result, source="AI")
    return {"ok": True, "receipt": receipt.to_dict(), "result": result}

async def maybe_auto_answer(state: AppState) -> None:
    cfg = state.config["watch"]
    if not cfg["auto_answer"]:
        return
    ai_cfg = ai_mod.ai_config_from_state(state)
    if ai_cfg.enabled and not ai_cfg.problems():
        candidates = [p for p in state.problems if is_answer_candidate(state, p)]
        delay = float(cfg["answer_delay"] or 0)
        for problem in candidates:
            state.ai_attempts[problem.problem_id] = (
                state.ai_attempts.get(problem.problem_id, 0) + 1
            )
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                answer = await ai_mod.answer_problem(state, problem)
            except Exception as exc:
                answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "labels": [], "texts": []}
            answer["at"] = time.time()
            state.ai_answers[problem.problem_id] = answer

            if not answer.get("ok"):
                state.log("ai", f"AI 解答失败（{_problem_desc(problem)}）：{answer.get('error')}")
                continue

            summary = "、".join(answer.get("labels") or []) or "（文本作答）"
            state.log(
                "ai",
                f"AI 已解答 {_problem_desc(problem)} → {summary}"
                f"（置信度 {answer.get('confidence', 0):.0%}）",
                {"problem_id": problem.problem_id},
            )

            if (
                bool(cfg["auto_submit"])
                and float(answer.get("confidence") or 0) >= float(cfg["confidence_threshold"])
            ):
                try:
                    await submit_ai_answer(state, problem.problem_id, force=True)
                except (ApiError, NetworkError) as exc:
                    state.log("submit", f"自动提交失败：{exc}")
            else:
                state.log("ai", "该题已挂起等待确认（未开自动提交或置信度不足）")

async def tick(state: AppState) -> None:
    session = state.session
    if session is None:
        return
    rc = state.require_rc()
    cfg = state.config["watch"]

    lessons = await asyncio.wait_for(
        rc.courses.get_on_lesson_classrooms(session), timeout=_UPSTREAM_TIMEOUT
    )
    state.watch_last_poll = time.time()
    state.live_lessons = lessons

    if state.current is not None:
        if not any(str(l.lesson_id) == state.current.lesson_id for l in lessons):
            state.clear_current_lesson("课堂已不在进行中列表")

    live_ids = {str(l.lesson_id) for l in lessons}
    state.notified_lessons &= live_ids
    state.checkin_failed = {k: v for k, v in state.checkin_failed.items() if k in live_ids or v > time.time()}
    state.entered_lessons &= live_ids

    for lesson in lessons:
        lid = str(lesson.lesson_id)
        if state.current is not None and lid == state.current.lesson_id:
            continue
        if lid in state.entered_lessons:
            continue
        if state.checkin_failed.get(lid, 0) > time.time():
            continue

        if bool(cfg["auto_checkin"]):
            await checkin_lesson(state, lesson, source="自动")
        elif lid not in state.notified_lessons:
            state.notified_lessons.add(lid)
            state.log(
                "watch",
                f"发现进行中课堂「{_lesson_name(lesson)}」（自动签到未开启，可在课堂页手动签到）",
                {"lesson_id": lid},
            )

    if state.current is not None:
        await refresh_problems(state)
        await maybe_auto_answer(state)

async def run(state: AppState) -> None:
    state.log("watch", "看门狗已启动（自动轮询进程就绪）")
    error_backoff_until = 0.0
    while True:
        try:
            cfg = state.config["watch"]
            interval = float(cfg["interval"])
            if (
                bool(cfg["enabled"])
                and state.session_state == "ok"
                and state.session is not None
            ):
                if time.time() >= error_backoff_until:
                    try:
                        await tick(state)
                        state.watch_last_error = ""
                    except SessionExpired:
                        state.mark_session_expired()
                    except (NetworkError, ApiError) as exc:
                        state.watch_last_error = str(exc)
                        error_backoff_until = time.time() + 30.0
                        state.log("watch", f"本轮轮询失败：{exc}（30 秒后恢复）")
                if state.current is not None and bool(cfg["auto_answer"]):
                    interval = min(interval, float(cfg["answer_poll_interval"]))
            await asyncio.sleep(max(3.0, min(600.0, interval)))
        except asyncio.CancelledError:
            state.log("watch", "看门狗已停止")
            raise
        except Exception as exc:
            state.watch_last_error = str(exc)
            if time.time() >= error_backoff_until:
                state.log("error", f"看门狗异常：{type(exc).__name__}: {exc}")
                error_backoff_until = time.time() + 30.0
            await asyncio.sleep(10.0)
