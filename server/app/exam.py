from __future__ import annotations

import asyncio
import time
from typing import Any

from dream.errors import ApiError, NetworkError
from dream.problem_image import DEFAULT_WIDTH
from dream.quiz_homework import Quiz

from . import ai as ai_mod
from .state import AppState

KIND_BY_TYPE: dict[str, str] = {
    "SingleChoice": "single",
    "MultipleChoice": "multiple",
    "MultipleChoiceMA": "multiple",
    "Judgement": "single",
    "Polling": "multiple",
    "FillBlank": "fill",
    "ShortAnswer": "subjective",
}

KIND_LABEL: dict[str, str] = {
    "single": "单选题",
    "multiple": "多选题",
    "vote": "投票题",
    "fill": "填空题",
    "subjective": "主观题",
}


def kind_of(qtype: str) -> str:
    return KIND_BY_TYPE.get(str(qtype or "").strip(), "single")


def is_multi(kind: str) -> bool:
    return kind in ("multiple", "vote")


def answer_string(kind: str, answer: dict[str, Any]) -> str:
    if kind in ("single", "multiple", "vote"):
        labels = [str(x).strip() for x in (answer.get("labels") or []) if str(x).strip()]
        return "".join(sorted(set(labels)))
    texts = [str(x).strip() for x in (answer.get("texts") or []) if str(x).strip()]
    return "\n".join(texts)


def build_prompt(problem: dict[str, Any], kind: str, want_reasoning: bool) -> str:
    labels = "、".join(problem.get("options") or []) or "（无明确选项）"
    if kind == "single":
        kind_text = "单选题（只选一个最恰当的选项）"
    elif kind == "multiple":
        kind_text = "多选题（选出所有正确选项，按字母升序）"
    elif kind == "vote":
        kind_text = "投票题（选择你支持的选项）"
    elif kind == "fill":
        kind_text = "填空题（按空位顺序逐空作答，每个空一条）"
    else:
        kind_text = "主观题（给出完整、条理清晰的作答正文）"

    lines = [
        "你是一个严谨的答题助手。图片是一道来自在线教育平台测验的题目，",
        "题干与选项都在图片里，请仔细读图后作答。",
        "",
        f"题型：{kind_text}。",
        f"可选选项标签：{labels}。",
        "",
        "输出格式（严格遵守）：只输出一个 JSON 对象，不要 Markdown 围栏，",
        "不要任何 JSON 以外的文字。",
        "{",
        '  "answers": [ {"label": "答案"} ]',
        '  , "confidence": 0.0~1.0 的小数',
        '  , "note": "可选补充，没有则空字符串"',
        "}",
    ]
    if kind in ("single", "multiple", "vote"):
        lines.append('answers.label 必须是选项标签本身，只能从给定标签里选，不要编造。')
    elif kind == "fill":
        lines.append("answers.label 为每个空的答案文本，按顺序排列。")
    else:
        lines.append('answers.label 为作答正文全文（可以长，写进一个 label）。')
    if not want_reasoning:
        lines.append('不需要解释。')
    return "\n".join(lines)


def parse_answer(kind: str, allowed: list[str], text: str) -> dict[str, Any]:
    allowed_norm = [str(x).strip() for x in allowed if str(x).strip()]
    data = ai_mod._extract_json(text)
    raw_labels = ai_mod._labels_from_json(data) if data else []
    confidence = 0.0
    if data:
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence"))))
        except (TypeError, ValueError):
            confidence = 0.0
    note = str((data or {}).get("note") or "")[:200]

    if kind in ("single", "multiple", "vote"):
        labels: list[str] = []
        for raw in raw_labels:
            value = str(raw).strip()
            if value in allowed_norm:
                if value not in labels:
                    labels.append(value)
                continue
            for ch in value.upper():
                if ch.isalpha() and ch in [x.upper() for x in allowed_norm] and ch not in labels:
                    labels.append(ch)
        if labels:
            return {
                "ok": True,
                "kind": kind,
                "labels": labels,
                "texts": [],
                "confidence": confidence,
                "reason": "",
                "note": note,
                "raw": text[:600],
            }
        return {
            "ok": False,
            "kind": kind,
            "labels": [],
            "texts": [],
            "confidence": 0.0,
            "reason": "",
            "note": note,
            "error": "模型未能给出可识别的选项",
            "raw": text[:600],
        }

    if raw_labels:
        return {
            "ok": True,
            "kind": kind,
            "labels": [],
            "texts": [str(x) for x in raw_labels],
            "confidence": confidence,
            "reason": "",
            "note": note,
            "raw": text[:600],
        }
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if lines and not lines[0].startswith("{"):
        return {
            "ok": True,
            "kind": kind,
            "labels": [],
            "texts": lines[:8],
            "confidence": 0.3,
            "reason": "",
            "note": "模型未按 JSON 输出，已按行解析",
            "raw": text[:600],
        }
    return {
        "ok": False,
        "kind": kind,
        "labels": [],
        "texts": [],
        "confidence": 0.0,
        "reason": "",
        "note": "",
        "error": "模型输出里没有可用的作答文本",
        "raw": text[:600],
    }


async def list_pending(state: AppState) -> dict[str, Any]:
    session = state.session
    if session is None:
        raise RuntimeError("尚未登录")
    rc = state.require_rc()
    data = await rc.study.list_pending_quizzes(session)
    upcoming: list[dict[str, Any]] = []
    try:
        exams = await rc.courses.list_upcoming_exams(session)
        upcoming = [e.to_dict() for e in exams]
    except (ApiError, NetworkError):
        pass
    data["upcoming"] = upcoming
    return data


async def load_quiz(state: AppState, quiz_id: int | str) -> dict[str, Any]:
    session = state.session
    if session is None:
        raise RuntimeError("尚未登录")
    quiz = await state.require_rc().study.get_quiz(session, int(quiz_id))
    state.exam_obj = quiz
    state.exam = quiz.to_dict()
    state.exam_ai = {}
    state.log(
        "exam",
        f"已读取测验「{quiz.title}」（{len(quiz.problems)} 题，"
        f"已答 {quiz.answered_count}，总分 {quiz.total_score:g}）",
        {"quiz_id": quiz.quiz_id},
    )
    return state.exam


async def ensure_quiz(state: AppState, quiz_id: int | str) -> None:
    if state.exam is None or int(state.exam.get("quiz_id") or 0) != int(quiz_id):
        await load_quiz(state, quiz_id)


def _find_problem(state: AppState, problem_id: int | str) -> dict[str, Any] | None:
    quiz = state.exam or {}
    for p in quiz.get("problems") or []:
        if str(p.get("problem_id")) == str(problem_id):
            return p
    return None


async def problem_png(state: AppState, problem_id: int | str, width: int = DEFAULT_WIDTH) -> bytes:
    problem = _find_problem(state, problem_id)
    if problem is None:
        raise ApiError("题目不在当前已加载的测验中，请先打开这份测验")
    shapes = [
        {
            "url": s.get("url"),
            "left": s.get("left"),
            "top": s.get("top"),
            "width": s.get("width"),
            "height": s.get("height"),
        }
        for s in problem.get("shapes") or []
    ]
    if not shapes:
        raise ApiError("这道题没有图片碎片")
    quiz = state.exam or {}
    session = state.session
    if session is None:
        raise ApiError("尚未登录")
    return await state.require_rc().problem_image.build(
        session,
        str(problem_id),
        shapes=shapes,
        images=[],
        canvas_w=int(float(quiz.get("width") or 0)),
        canvas_h=int(float(quiz.get("height") or 0)),
        width=int(width),
    )


async def ai_answer_quiz(
    state: AppState,
    *,
    only_unanswered: bool = True,
    problem_ids: list[str] | None = None,
    concurrency: int = 3,
) -> dict[str, dict[str, Any]]:
    session = state.session
    quiz = state.exam
    if session is None or quiz is None:
        raise ApiError("请先打开一份测验")
    cfg = ai_mod.ai_config_from_state(state)
    if not cfg.enabled:
        raise ApiError("AI 答题未启用：请到「设置」页开启并填好模型配置")
    missing = cfg.problems()
    if missing:
        raise ApiError("AI 配置不完整：" + "；".join(missing))

    targets: list[dict[str, Any]] = []
    for p in quiz.get("problems") or []:
        pid = str(p.get("problem_id"))
        if problem_ids is not None and pid not in {str(x) for x in problem_ids}:
            continue
        if only_unanswered and p.get("cached_result"):
            continue
        if pid in state.exam_ai and state.exam_ai[pid].get("ok"):
            continue
        targets.append(p)

    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(p: dict[str, Any]) -> dict[str, Any]:
        pid = str(p.get("problem_id"))
        kind = kind_of(p.get("type"))
        async with sem:
            try:
                png = await problem_png(state, pid, DEFAULT_WIDTH)
            except (ApiError, NetworkError) as exc:
                return {"ok": False, "kind": kind, "labels": [], "texts": [],
                        "confidence": 0.0, "error": f"题图生成失败：{exc}", "raw": ""}
            prompt = build_prompt(p, kind, bool(cfg.want_reasoning))
            try:
                text = await ai_mod.call_model(cfg, prompt, png)
            except (ApiError, NetworkError) as exc:
                return {"ok": False, "kind": kind, "labels": [], "texts": [],
                        "confidence": 0.0, "error": str(exc), "raw": ""}
            answer = parse_answer(kind, list(p.get("options") or []), text)
            answer["answer"] = answer_string(kind, answer)
            answer["at"] = time.time()
            answer["model"] = cfg.model
            return answer

    results = await asyncio.gather(*[one(p) for p in targets])
    out: dict[str, dict[str, Any]] = {}
    for p, answer in zip(targets, results):
        pid = str(p.get("problem_id"))
        state.exam_ai[pid] = answer
        out[pid] = answer
        kind = answer.get("kind")
        label = KIND_LABEL.get(kind, kind)
        if answer.get("ok"):
            summary = answer.get("answer") or ""
            preview = summary.replace("\n", " ")[:40]
            state.log(
                "ai",
                f"AI 已解答测验题（{label}）→ {preview}"
                f"（置信度 {answer.get('confidence', 0):.0%}）",
                {"problem_id": pid},
            )
        else:
            state.log("ai", f"AI 解答测验题失败（{label}）：{answer.get('error')}", {"problem_id": pid})
    return out


def normalize_answers(raw: dict[str, Any]) -> dict[int, str]:
    out: dict[int, str] = {}
    for key, value in (raw or {}).items():
        try:
            pid = int(key)
        except (TypeError, ValueError):
            continue
        text = value if isinstance(value, str) else str(value)
        if text.strip():
            out[pid] = text
    return out


async def cache_answers(state: AppState, quiz_id: int | str, answers: dict[int, str]) -> dict[str, Any]:
    session = state.session
    if session is None:
        raise RuntimeError("尚未登录")
    if not answers:
        raise ApiError("没有可暂存的答案")
    result = await state.require_rc().study.answer(session, int(quiz_id), answers)
    state.log(
        "exam",
        f"已暂存 {len(answers)} 题答案（未交卷，可继续修改）",
        {"quiz_id": int(quiz_id)},
    )
    return result


async def submit_quiz(state: AppState, quiz_id: int | str, answers: dict[int, str]) -> dict[str, Any]:
    session = state.session
    if session is None:
        raise RuntimeError("尚未登录")
    await ensure_quiz(state, quiz_id)
    quiz_obj: Quiz = state.exam_obj
    objective = sum(1 for p in quiz_obj.problems if p.is_objective)
    if objective == 0:
        raise ApiError("这份测验没有可整卷提交的客观题")
    result = await state.require_rc().study.submit_quiz(session, quiz_obj, answers)
    state.log(
        "exam",
        f"已整卷提交「{quiz_obj.title}」（客观题 {objective} 题；交卷不可撤销）",
        {"quiz_id": quiz_obj.quiz_id},
    )
    return result


def ai_answers_for_submit(state: AppState, threshold: float) -> dict[int, str]:
    out: dict[int, str] = {}
    quiz = state.exam or {}
    for p in quiz.get("problems") or []:
        pid = str(p.get("problem_id"))
        answer = state.exam_ai.get(pid)
        if not answer or not answer.get("ok"):
            continue
        if float(answer.get("confidence") or 0) < float(threshold):
            continue
        text = str(answer.get("answer") or "")
        if text.strip():
            try:
                out[int(pid)] = text
            except (TypeError, ValueError):
                continue
    return out
