
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles

from dream.errors import (
    ApiError,
    CaptchaRequiredError,
    DynamicCodeRequiredError,
    DreamError,
    NetworkError,
    SessionExpired,
    UploadLimitError,
)

from . import ai as ai_mod
from . import config as cfg_mod
from . import exam as exam_mod
from . import watchdog
from .state import AppState

VERSION = "1.1.0"

class _BadRequest(Exception):
    pass

class _NeedLogin(Exception):
    pass

def _error_kind(exc: Exception) -> tuple[int, str]:
    if isinstance(exc, _BadRequest):
        return 400, "invalid_request"
    if isinstance(exc, _NeedLogin):
        return 401, "not_logged_in"
    if isinstance(exc, SessionExpired):
        return 401, "session_expired"
    if isinstance(exc, DynamicCodeRequiredError):
        return 409, "dynamic_code_required"
    if isinstance(exc, CaptchaRequiredError):
        return 400, "captcha_required"
    if isinstance(exc, UploadLimitError):
        return 400, "upload_limit"
    if isinstance(exc, ApiError):
        return 502, "api_error"
    if isinstance(exc, NetworkError):
        return 504, "network_error"
    return 500, "internal_error"

def _error_payload(exc: Exception) -> dict[str, Any]:
    status, kind = _error_kind(exc)
    message = exc.args[0] if exc.args and isinstance(exc.args[0], str) else str(exc)
    return {"status": status, "body": {"error": kind, "message": message or kind, "code": getattr(exc, "code", None)}}

def _require_session(state: AppState):
    if state.session is None or state.session_state != "ok":
        raise _NeedLogin("尚未登录或会话已失效，请先登录")
    return state.session

def _render_qr_svg(text: str) -> str:
    if not text:
        return ""
    try:
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4
        )
        qr.add_data(text)
        qr.make(fit=True)
        image = qr.make_image(image_factory=qrcode.image.svg.SvgImage)
        raw = image.to_string()
        svg = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)

        svg = re.sub(r"<\?xml[^>]*\?>", "", svg)
        svg = re.sub(r"<!DOCTYPE[^>]*>", "", svg)
        svg = re.sub(r"<(/?)svg:", r"<\1", svg)
        svg = re.sub(r'\sxmlns:svg="[^"]*"', "", svg)
        size = re.search(r'width="([\d.]+)mm"\s+height="([\d.]+)mm"', svg)
        if size:
            svg = (
                svg[: size.start()]
                + f'viewBox="0 0 {size.group(1)} {size.group(2)}" width="100%" height="100%"'
                + svg[size.end():]
            )
        svg = re.sub(r"([\d.]+)mm", r"\1", svg).strip()
        ok = svg.startswith("<svg") and "<svg:" not in svg and 'xmlns="http://www.w3.org/2000/svg"' in svg
        return svg if ok else ""
    except Exception:
        return ""

def _web_dir() -> Path | None:
    env = os.environ.get("DREAM_WEB_DIR", "").strip()
    candidates = [Path(env).expanduser()] if env else [cfg_mod.ROOT / "web"]
    for candidate in candidates:
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    return None

def create_app(state: AppState | None = None) -> FastAPI:
    owns_state = state is None
    state = state or AppState()

    @contextlib.asynccontextmanager
    async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
        await state.build_client()
        session = cfg_mod.load_session()
        if session is not None:
            state.session = session
            state.session_state = "ok"
            state.log(
                "session",
                f"已从本机恢复登录状态（{session.name or session.user_id or '未知用户'}）",
            )
            try:
                alive = await state.require_rc().auth.probe_session(session)
                if not alive:
                    state.mark_session_expired()
                else:
                    await state.require_rc().auth.fetch_profile(session)
                    cfg_mod.save_session(session)
            except (ApiError, NetworkError):
                pass
        state.watch_task = asyncio.create_task(watchdog.run(state))
        yield
        if state.watch_task is not None:
            state.watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await state.watch_task
        if state.rc is not None:
            with contextlib.suppress(Exception):
                await state.rc.aclose()

    app = FastAPI(title="Dream 雨课堂助手", version=VERSION, lifespan=_lifespan)
    app.state.h = state

    def _error_response(exc: Exception) -> JSONResponse:
        payload = _error_payload(exc)
        return JSONResponse(status_code=payload["status"], content=payload["body"])

    @app.exception_handler(_BadRequest)
    async def _bad_request_handler(_: Request, exc: Exception) -> JSONResponse:
        return _error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = "; ".join(
            f"{'.'.join(str(x) for x in err.get('loc', ()))}: {err.get('msg', '')}"
            for err in exc.errors()[:3]
        )
        return _error_response(_BadRequest(f"请求体校验失败（{detail or '格式错误'}）"))

    @app.exception_handler(DreamError)
    async def _protocol_handler(_: Request, exc: Exception) -> JSONResponse:
        return _error_response(exc)

    @app.exception_handler(Exception)
    async def _fallback_handler(_: Request, exc: Exception) -> JSONResponse:
        return _error_response(exc)

    @app.post("/api/auth/qr")
    async def auth_qr() -> dict[str, Any]:
        session_needed_guard(state)
        ticket = await state.require_rc().auth.create_qr_ticket()
        return {
            "ticket": ticket.ticket,
            "qr_url": ticket.qr_url,
            "qr_svg": _render_qr_svg(ticket.qr_url),
            "expires_hint": "约 280 秒内有效，超时请点「重新生成」",
        }

    @app.post("/api/auth/qr/poll")
    async def auth_qr_poll(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        ticket = str(body.get("ticket") or "").strip()
        if not ticket:
            raise _BadRequest("缺少 ticket")
        session = await state.require_rc().auth.poll_auth_status(ticket)
        if session is None:
            return {"status": "pending"}
        if not session.cookie.strip():
            return {"status": "pending"}
        state.set_session(session)
        state.log(
            "session",
            f"扫码登录成功：{session.name or session.user_id or '未知用户'}"
            + (f"（{session.school}）" if session.school else ""),
        )
        return {"status": "success", "user": _session_view(state)}

    @app.post("/api/auth/sms/send")
    async def auth_sms_send(body: dict[str, Any] | None = None) -> dict[str, Any]:
        session_needed_guard(state)
        body = body or {}
        phone = str(body.get("phone") or "").strip()
        if not phone:
            raise _BadRequest("缺少手机号")
        await state.require_rc().auth.request_sms_code(
            phone,
            ticket=str(body.get("ticket") or ""),
            rand=str(body.get("rand") or ""),
        )
        state.log("session", f"已请求发送短信验证码到 {phone[:3]}****{phone[-4:]}")
        return {"ok": True, "message": "验证码已发送，请查收短信"}

    @app.post("/api/auth/sms/login")
    async def auth_sms_login(body: dict[str, Any] | None = None) -> dict[str, Any]:
        session_needed_guard(state)
        body = body or {}
        phone = str(body.get("phone") or "").strip()
        code = str(body.get("code") or "").strip()
        if not phone or not code:
            raise _BadRequest("缺少手机号或验证码")
        session = await state.require_rc().auth.login_with_sms(phone, code)
        if not session.cookie.strip():
            raise ApiError("登录未返回会话凭据，请重试或改用扫码登录")
        state.set_session(session)
        state.log(
            "session",
            f"短信登录成功：{session.name or session.user_id or '未知用户'}",
        )
        return {"status": "success", "user": _session_view(state)}

    @app.post("/api/auth/logout")
    async def auth_logout() -> dict[str, Any]:
        state.logout()
        return {"ok": True}

    @app.get("/api/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        return state.status()

    @app.get("/api/events")
    async def api_events(since: int = 0, limit: int = 200) -> dict[str, Any]:
        limit = max(1, min(400, limit))
        events = state.events_since(since, limit)
        return {"events": events, "latest_seq": state._event_seq}

    @app.post("/api/lessons/live")
    async def lessons_live() -> dict[str, Any]:
        session = _require_session(state)
        lessons = await state.require_rc().courses.get_on_lesson_classrooms(session)
        state.live_lessons = lessons
        state.watch_last_poll = time.time()
        return {
            "lessons": [
                {
                    "lesson_id": l.lesson_id,
                    "name": l.course_name or l.classroom_name or l.lesson_id,
                    "classroom_name": l.classroom_name,
                    "checked_in": l.checked_in,
                }
                for l in lessons
            ]
        }

    @app.post("/api/checkin")
    async def api_checkin(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        session = _require_session(state)
        lessons = await state.require_rc().courses.get_on_lesson_classrooms(session)
        state.live_lessons = lessons
        if not lessons:
            raise _BadRequest("当前没有正在上课的课堂")

        target = str(body.get("lesson_id") or "").strip()
        if target:
            lesson = next((l for l in lessons if str(l.lesson_id) == target), None)
            if lesson is None:
                raise _BadRequest("该课堂不在进行中列表（可能刚下课）")
            result = await watchdog.checkin_lesson(state, lesson, source="手动")
            return {"results": [result]}

        results = []
        for lesson in lessons:
            if state.current is not None and str(lesson.lesson_id) == state.current.lesson_id:
                results.append({"ok": True, "already": True, "message": "已在当前课堂中",
                                "lesson_id": lesson.lesson_id})
                continue
            if str(lesson.lesson_id) in state.entered_lessons:
                results.append({"ok": True, "already": True, "message": "该课堂此前已进班",
                                "lesson_id": lesson.lesson_id})
                continue
            results.append(await watchdog.checkin_lesson(state, lesson, source="手动"))
        return {"results": results}

    @app.post("/api/watch/check")
    async def watch_check() -> dict[str, Any]:
        _require_session(state)
        try:
            await watchdog.tick(state)
        except SessionExpired:
            state.mark_session_expired()
        state.watch_last_poll = time.time()
        return {"ok": True, "message": "已执行一轮检查", "status": state.status()["lesson"]}

    @app.get("/api/quiz/refresh")
    async def quiz_refresh() -> dict[str, Any]:
        _require_session(state)
        if state.current is None:
            raise _BadRequest("尚未进入课堂：请先在「课堂」页签到进入一节课")
        problems = await watchdog.refresh_problems(state)
        return {
            "problems": [state._problem_view(p) for p in problems],
            "pres_id": state.current.pres_id,
        }

    @app.post("/api/quiz/ai-answer")
    async def quiz_ai_answer(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        ai_cfg = ai_mod.ai_config_from_state(state)
        if not ai_cfg.enabled:
            raise _BadRequest("AI 答题未启用：请到「设置」页开启并填好模型配置")
        problems = ai_cfg.problems()
        if problems:
            raise _BadRequest("AI 配置不完整：" + "；".join(problems))

        problem_id = str(body.get("problem_id") or "").strip()
        if problem_id:
            problem = next((p for p in state.problems if p.problem_id == problem_id), None)
            if problem is None:
                raise _BadRequest("题目不在当前列表中，请先刷新题目")
            answer = await ai_mod.answer_problem(state, problem)
            answer["at"] = time.time()
            state.ai_answers[problem.problem_id] = answer
            state.log(
                "ai",
                f"AI 已解答 {watchdog._problem_desc(problem)} → "
                + ("、".join(answer.get("labels") or []) or "（文本作答）" if answer.get("ok") else f"失败：{answer.get('error')}"),
                {"problem_id": problem.problem_id},
            )
            return {"answers": {problem.problem_id: answer}}

        candidates = [p for p in state.problems if watchdog.is_answer_candidate(state, p)]
        answers: dict[str, Any] = {}
        for problem in candidates:
            state.ai_attempts[problem.problem_id] = (
                state.ai_attempts.get(problem.problem_id, 0) + 1
            )
            answer = await ai_mod.answer_problem(state, problem)
            answer["at"] = time.time()
            state.ai_answers[problem.problem_id] = answer
            answers[problem.problem_id] = answer
            if answer.get("ok"):
                state.log(
                    "ai",
                    f"AI 已解答 {watchdog._problem_desc(problem)} → "
                    + ("、".join(answer.get("labels") or []) or "（文本作答）"),
                    {"problem_id": problem.problem_id},
                )
            else:
                state.log(
                    "ai",
                    f"AI 解答失败（{watchdog._problem_desc(problem)}）：{answer.get('error')}",
                    {"problem_id": problem.problem_id},
                )
        return {"answers": answers, "count": len(answers)}

    @app.post("/api/quiz/ai-submit")
    async def quiz_ai_submit(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        problem_id = str(body.get("problem_id") or "").strip()
        if not problem_id:
            raise _BadRequest("缺少 problem_id")
        return await watchdog.submit_ai_answer(state, problem_id)

    @app.post("/api/quiz/submit-all-ai")
    async def quiz_submit_all_ai() -> dict[str, Any]:
        _require_session(state)
        results: list[dict[str, Any]] = []
        pending = [
            p for p in state.problems
            if state.ai_answers.get(p.problem_id, {}).get("ok")
            and p.problem_id not in state.submitted
            and p.user_answer is None
        ]
        if not pending:
            return {"ok": True, "submitted": 0, "results": [], "message": "没有待提交的 AI 建议"}
        for problem in pending:
            try:
                outcome = await watchdog.submit_ai_answer(state, problem.problem_id)
            except (ApiError, NetworkError) as exc:
                outcome = {"ok": False, "message": str(exc)}
            results.append({"problem_id": problem.problem_id, **outcome})
        submitted = sum(1 for r in results if r.get("ok"))
        return {"ok": True, "submitted": submitted, "results": results}

    @app.post("/api/quiz/answer")
    async def quiz_answer(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        problem_id = str(body.get("problem_id") or "").strip()
        result = body.get("result")
        if not problem_id:
            raise _BadRequest("缺少 problem_id")
        if result is None or result == [] or result == "" or result == {}:
            raise _BadRequest("答案内容为空")
        problem = next((p for p in state.problems if p.problem_id == problem_id), None)
        if problem is None:
            raise _BadRequest("题目不在当前列表中，请先刷新题目")
        receipt = await watchdog.submit_result(state, problem, result, source="手动")
        return {"ok": True, "receipt": receipt.to_dict()}

    @app.get("/api/quiz/problem-image")
    async def quiz_problem_image(problem_id: str, width: int = 0) -> Response:
        _require_session(state)
        problem = next((p for p in state.problems if p.problem_id == problem_id), None)
        if problem is None:
            raise _BadRequest("题目不在当前列表中")
        out_w = width if 240 <= width <= 1600 else 1080
        png = await ai_mod.build_problem_png(state, problem, out_w)
        return Response(
            content=png,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=300"},
        )

    @app.get("/api/exam/pending")
    async def exam_pending() -> dict[str, Any]:
        _require_session(state)
        return await exam_mod.list_pending(state)

    @app.get("/api/exam/quiz")
    async def exam_quiz(quiz_id: str) -> dict[str, Any]:
        _require_session(state)
        if not quiz_id.strip():
            raise _BadRequest("缺少 quiz_id")
        await exam_mod.load_quiz(state, quiz_id)
        return {"quiz": state.exam, "ai": state.exam_ai}

    @app.post("/api/exam/ai")
    async def exam_ai(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        quiz_id = str(body.get("quiz_id") or "").strip()
        if not quiz_id:
            raise _BadRequest("缺少 quiz_id")
        await exam_mod.ensure_quiz(state, quiz_id)
        answers = await exam_mod.ai_answer_quiz(state)
        return {"answers": answers, "count": len(answers)}

    @app.get("/api/exam/problem-image")
    async def exam_problem_image(quiz_id: str, problem_id: str, width: int = 0) -> Response:
        _require_session(state)
        await exam_mod.ensure_quiz(state, quiz_id)
        out_w = width if 240 <= width <= 1600 else 1080
        png = await exam_mod.problem_png(state, problem_id, out_w)
        return Response(
            content=png,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=600"},
        )

    @app.post("/api/exam/cache")
    async def exam_cache(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        quiz_id = str(body.get("quiz_id") or "").strip()
        if not quiz_id:
            raise _BadRequest("缺少 quiz_id")
        answers = exam_mod.normalize_answers(body.get("answers") or {})
        if not answers:
            raise _BadRequest("没有可暂存的答案（选择题先点选选项，填空/主观先填写内容）")
        result = await exam_mod.cache_answers(state, quiz_id, answers)
        return {"ok": True, "cached": len(answers), "result": result}

    @app.post("/api/exam/submit")
    async def exam_submit(body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        _require_session(state)
        quiz_id = str(body.get("quiz_id") or "").strip()
        if not quiz_id:
            raise _BadRequest("缺少 quiz_id")
        raw = body.get("answers")
        if isinstance(raw, dict) and raw:
            answers = exam_mod.normalize_answers(raw)
        else:
            await exam_mod.ensure_quiz(state, quiz_id)
            threshold = float(state.config["watch"]["confidence_threshold"])
            answers = exam_mod.ai_answers_for_submit(state, threshold)
        if not answers:
            raise _BadRequest("没有可提交的答案：请先作答或先让 AI 解答")
        await exam_mod.ensure_quiz(state, quiz_id)
        objective_ids = {p.problem_id for p in state.exam_obj.problems if p.is_objective}
        submittable = {k: v for k, v in answers.items() if k in objective_ids}
        if not submittable:
            raise _BadRequest("这些答案里没有客观题（填空/主观题请用「暂存」）")
        result = await exam_mod.submit_quiz(state, quiz_id, answers)
        return {"ok": True, "submitted_objective": len(submittable), "result": result}

    @app.get("/api/config")
    async def config_get() -> dict[str, Any]:
        return {"config": cfg_mod.public_config(state.config)}

    @app.post("/api/config")
    async def config_set(body: dict[str, Any] | None = None) -> dict[str, Any]:
        old = state.config
        new_cfg = cfg_mod.apply_patch(old, body or {})
        region_changed = str(new_cfg["region"]) != str(old["region"])
        state.config = new_cfg
        cfg_mod.save_config(new_cfg)

        if region_changed:
            await state.build_client()
            state.session = None
            state.session_state = "none"
            state.reset_lesson_state()
            state.notified_lessons.clear()
            cfg_mod.clear_session()
            state.log(
                "session",
                f"区域已切换为「{cfg_mod.REGIONS.get(new_cfg['region'], new_cfg['region'])}」，"
                "原区域登录会话不通用，请重新登录",
            )
        else:
            _log_toggle_changes(old, new_cfg, state)

        return {"config": cfg_mod.public_config(new_cfg)}

    @app.post("/api/ai/test")
    async def ai_test(body: dict[str, Any] | None = None) -> dict[str, Any]:
        result = await ai_mod.test_ai(state, body or {})
        if result.get("ok"):
            state.log("ai", f"AI 连接测试通过（{result.get('model') or ''}）")
        else:
            state.log("ai", f"AI 连接测试失败：{result.get('error')}")
        return result

    web = _web_dir()
    if web is not None:
        app.mount("/", StaticFiles(directory=str(web), html=True), name="ui")
    else:
        @app.get("/")
        async def root_hint() -> dict[str, Any]:
            return {
                "ok": True,
                "service": "dream",
                "version": VERSION,
                "hint": "未找到 web/index.html；请保持项目目录完整后重启。",
            }

    return app

def session_needed_guard(state: AppState) -> None:
    if state.session_state == "ok" and state.session is not None:
        return

def _session_view(state: AppState) -> dict[str, Any]:
    session = state.session
    return {
        "name": session.name if session else "",
        "school": session.school if session else "",
        "avatar": session.avatar if session else "",
        "user_id": session.user_id if session else "",
        "region": state.config["region"],
    }

def _log_toggle_changes(old: dict[str, Any], new: dict[str, Any], state: AppState) -> None:
    messages = []
    for key in ("enabled", "auto_checkin", "auto_answer", "auto_submit"):
        if bool(old["watch"].get(key)) != bool(new["watch"][key]):
            label = {
                "enabled": "自动轮询监控",
                "auto_checkin": "自动签到",
                "auto_answer": "AI 自动答题",
                "auto_submit": "AI 自动提交",
            }[key]
            messages.append(f"{label} {'已开启' if new['watch'][key] else '已关闭'}")
    if float(old["watch"]["interval"]) != float(new["watch"]["interval"]):
        messages.append(f"轮询间隔 → {new['watch']['interval']:g}s")
    if bool(old["ai"]["enabled"]) != bool(new["ai"]["enabled"]):
        messages.append(f"AI 答题功能 {'已开启' if new['ai']['enabled'] else '已关闭'}")
    if old["ai"]["model"] != new["ai"]["model"] and new["ai"]["model"]:
        messages.append(f"AI 模型 → {new['ai']['model']}")
    if messages:
        state.log("watch", "；".join(messages))

app = create_app()
