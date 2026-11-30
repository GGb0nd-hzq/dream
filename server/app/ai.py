
from __future__ import annotations

import base64
import json
import re
from typing import Any

from dream.ai_config import AIAnswer, AIConfig, parse_ai_answer, to_data_url
from dream.ai_transport import TransportError, TransportTimeout, post_json
from dream.errors import ApiError, NetworkError
from dream.models import Problem
from dream.problem_image import DEFAULT_WIDTH

from .state import AppState

_HINTS = {
    401: "API Key 无效或已过期",
    403: "API Key 没有该模型的权限",
    404: "基地址或模型名不对（404）；确认 base_url 是否包含 /v1 等前缀",
    429: "请求太频繁或额度用尽（429）",
    500: "AI 服务端内部错误（500）",
    502: "AI 网关错误（502）",
    503: "AI 服务暂不可用（503）",
}

_KIND_LABEL = {
    1: ("单选题", "single", False),
    2: ("多选题", "multiple", True),
    3: ("投票题", "vote", True),
    4: ("填空题", "fill", None),
    5: ("主观题", "subjective", None),
}

def _describe(problem: Problem) -> tuple[str, str, bool | None]:
    label, kind, multi = _KIND_LABEL.get(problem.problem_type, ("单选题", "single", False))
    return label, kind, multi

def build_prompt(state: AppState, problem: Problem) -> str:
    type_label, kind, _ = _describe(problem)
    body = (problem.body or "").strip()
    if not body and (problem.shapes or problem.images):
        body = "（题干见附图）"

    lines = [
        f"你是一个严谨的答题助手。下面是一道在线教育平台的随堂{type_label}。",
        "",
        "题目：",
        body or "（无文字题干）",
    ]
    if problem.options:
        lines.append("")
        lines.append("选项：")
        for option in problem.options:
            lines.append(f"{option.key}. {option.text}")
    if problem.shapes or problem.images:
        lines.append("")
        lines.append("（另有题目图片，请结合图片内容作答。）")

    lines += ["", "答题要求：", f"- 题型：{type_label}。"]
    if kind in ("single", "vote"):
        lines.append("- 只选择一个最恰当的选项标签。")
    elif kind == "multiple":
        lines.append("- 选出所有正确选项，按字母升序，至少一个。")
    elif kind == "fill":
        lines.append("- 按空位顺序逐空作答，每个空一条；不要编号、不要解释。")
    elif kind == "subjective":
        lines.append("- 给出完整、条理清晰的作答正文，直接可提交。")

    lines += [
        "",
        "输出格式（严格遵守）：只输出一个 JSON 对象，不要 Markdown 围栏，"
        "不要任何 JSON 以外的文字。",
        "{",
        '  "answers": [ {"label": "答案"} ]',
        '  , "confidence": 0.0~1.0 的小数',
        '  , "note": "可选补充，没有则空字符串"',
        "}",
    ]
    if kind in ("single", "multiple", "vote"):
        lines.append("answers.label 必须是选项标签（如 \"A\"），只能从给定选项里选。")
    elif kind == "fill":
        lines.append('answers.label 为每个空的答案文本，按顺序排列。')
    else:
        lines.append('answers.label 为作答正文全文（可以长，写进一个 label）。')
    lines.append('confidence 为你对答案的把握（0=完全不确定，1=完全确定）。')
    return "\n".join(lines)

async def _post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    try:
        status, text = await post_json(url, payload, headers, timeout)
    except TransportTimeout as exc:
        raise NetworkError(f"AI 请求超时（{timeout:.0f} 秒）") from exc
    except TransportError as exc:
        raise NetworkError(str(exc)) from exc
    if status >= 400:
        hint = _HINTS.get(status, f"HTTP {status}")
        snippet = (text or "").strip().replace("\n", " ")[:200]
        raise ApiError(f"{hint}。服务端原话：{snippet}" if snippet else hint, code=status)
    try:
        return json.loads(text)
    except Exception as exc:
        raise ApiError(f"AI 返回的不是 JSON：{(text or '')[:200]}") from exc

def _image_blocks_openai(png: bytes) -> dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": to_data_url(png)}}

def _image_blocks_anthropic(png: bytes) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(png).decode("ascii"),
        },
    }

def _image_blocks_gemini(png: bytes) -> dict[str, Any]:
    return {
        "inline_data": {
            "mime_type": "image/png",
            "data": base64.b64encode(png).decode("ascii"),
        }
    }

async def call_model(cfg: AIConfig, prompt: str, png: bytes | None) -> str:
    if cfg.protocol == "openai":
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if png:
            content.append(_image_blocks_openai(png))
        payload = {
            "model": cfg.model,
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "messages": [{"role": "user", "content": content}],
        }
        headers = {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"}
        data = await _post(f"{cfg.base_url}/chat/completions", payload, headers, cfg.timeout)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ApiError(f"响应里没有 choices：{json.dumps(data, ensure_ascii=False)[:200]}")
        message = (choices[0] or {}).get("message") or {}
        text = message.get("content")
        if isinstance(text, list):
            text = "".join(str(p.get("text") or "") for p in text if isinstance(p, dict))
        return str(text or "")

    if cfg.protocol == "anthropic":
        blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if png:
            blocks.insert(0, _image_blocks_anthropic(png))
        payload = {
            "model": cfg.model,
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "messages": [{"role": "user", "content": blocks}],
        }
        headers = {
            "x-api-key": cfg.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        data = await _post(f"{cfg.base_url}/v1/messages", payload, headers, cfg.timeout)
        parts = data.get("content")
        if not isinstance(parts, list):
            raise ApiError(f"响应里没有 content：{json.dumps(data, ensure_ascii=False)[:200]}")
        return "".join(
            str(b.get("text") or "") for b in parts if isinstance(b, dict) and b.get("type") == "text"
        )

    if cfg.protocol == "gemini":
        parts_list: list[dict[str, Any]] = [{"text": prompt}]
        if png:
            parts_list.append(_image_blocks_gemini(png))
        payload = {
            "contents": [{"parts": parts_list}],
            "generationConfig": {"maxOutputTokens": cfg.max_tokens, "temperature": cfg.temperature},
        }
        headers = {"Content-Type": "application/json"}
        data = await _post(
            f"{cfg.base_url}/v1beta/models/{cfg.model}:generateContent?key={cfg.api_key}",
            payload,
            headers,
            cfg.timeout,
        )
        cands = data.get("candidates")
        if not isinstance(cands, list) or not cands:
            raise ApiError(f"响应里没有 candidates：{json.dumps(data, ensure_ascii=False)[:200]}")
        parts = (cands[0] or {}).get("content") or {}
        return "".join(
            str(p.get("text") or "") for p in (parts.get("parts") or []) if isinstance(p, dict)
        )

    raise ApiError(f"不支持的协议：{cfg.protocol}")

def _strip_fences(text: str) -> str:
    raw = (text or "").strip()
    match = re.search(r"```(?:json)?\s*(.+?)\s*```", raw, re.S)
    return match.group(1).strip() if match else raw

def _extract_json(text: str) -> dict[str, Any] | None:
    raw = _strip_fences(text)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        match = re.search(r"\{.*\}", raw, re.S)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return None
    return None

def _parse_confidence(data: dict[str, Any]) -> float:
    try:
        return max(0.0, min(1.0, float(data.get("confidence"))))
    except (TypeError, ValueError):
        return 0.0

def _labels_from_json(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    answers = data.get("answers")
    if isinstance(answers, list):
        for item in answers:
            if isinstance(item, dict):
                value = str(item.get("label") or "").strip()
            elif isinstance(item, str):
                value = item.strip()
            else:
                continue
            if value:
                out.append(value)
    return out

def answer_result(problem: Problem, model_text: str) -> dict[str, Any]:
    _, kind, _multi = _describe(problem)

    if kind in ("single", "multiple", "vote"):
        allowed = [o.key for o in problem.options] or list("ABCDEFGH")
        parsed: AIAnswer = parse_ai_answer(model_text, allowed)
        if parsed.ok:
            return {
                "ok": True, "kind": kind, "labels": parsed.labels, "texts": [],
                "confidence": parsed.confidence, "reason": "；".join(x for x in parsed.reasons if x),
                "note": parsed.note, "error": "", "raw": model_text[:600],
            }
        return {
            "ok": False, "kind": kind, "labels": [], "texts": [],
            "confidence": 0.0, "reason": "", "note": parsed.note,
            "error": parsed.error or "模型未能给出选项答案", "raw": model_text[:600],
        }

    data = _extract_json(model_text)
    texts = _labels_from_json(data) if data else []
    if not texts:
        lines = [ln.strip() for ln in _strip_fences(model_text).splitlines() if ln.strip()]
        if lines and not lines[0].startswith("{"):
            texts = lines[:8]
    if texts:
        return {
            "ok": True, "kind": kind, "labels": [], "texts": texts,
            "confidence": _parse_confidence(data or {}), "reason": "",
            "note": str((data or {}).get("note") or "")[:200],
            "error": "", "raw": model_text[:600],
        }
    return {
        "ok": False, "kind": kind, "labels": [], "texts": [],
        "confidence": 0.0, "reason": "", "note": "",
        "error": "模型输出里没有可用的作答文本", "raw": model_text[:600],
    }

def to_wire_result(problem: Problem, answer: dict[str, Any]) -> Any:
    _, kind, _ = _describe(problem)
    if kind in ("single", "multiple", "vote"):
        return sorted({str(x).strip().upper() for x in answer.get("labels") or [] if str(x).strip()})
    texts = [str(x) for x in answer.get("texts") or []]
    if kind == "fill":
        return texts
    return {"content": "\n".join(texts), "pics": [], "videos": []}

def ai_config_from_state(state: AppState) -> AIConfig:
    ai = state.config.get("ai") or {}
    return AIConfig(
        enabled=bool(ai.get("enabled")),
        protocol=str(ai.get("protocol") or "openai"),
        base_url=str(ai.get("base_url") or ""),
        model=str(ai.get("model") or ""),
        api_key=str(ai.get("api_key") or ""),
        max_tokens=int(ai.get("max_tokens") or 1024),
        temperature=float(ai.get("temperature") or 0.0),
        timeout=float(ai.get("timeout") or 90.0),
        want_reasoning=bool(ai.get("want_reasoning", True)),
    )

async def build_problem_png(state: AppState, problem: Problem, width: int = DEFAULT_WIDTH) -> bytes | None:
    if not (problem.shapes or problem.images):
        return None
    rc = state.require_rc()
    session = state.session
    if session is None:
        return None
    try:
        return await rc.problem_image.build(
            session,
            problem.problem_id,
            shapes=[
                {"url": s.get("url"), "left": s.get("left"), "top": s.get("top"),
                 "width": s.get("width"), "height": s.get("height")}
                for s in problem.shapes
            ],
            images=list(problem.images),
            canvas_w=int(problem.canvas_width or 0),
            canvas_h=int(problem.canvas_height or 0),
            width=int(width),
        )
    except (ApiError, NetworkError):
        return None
    except Exception:
        return None

async def answer_problem(state: AppState, problem: Problem) -> dict[str, Any]:
    cfg = ai_config_from_state(state)
    if not cfg.enabled:
        return {"ok": False, "error": "AI 答题未启用（设置页可开启）", "kind": "unknown"}
    problems = cfg.problems()
    if problems:
        return {"ok": False, "error": "AI 配置不完整：" + "；".join(problems), "kind": "unknown"}

    png = await build_problem_png(state, problem)
    if png is None and not (problem.body or "").strip() and (problem.shapes or problem.images):
        return {
            "ok": False,
            "error": "题干图片拼接失败，且没有可用的文字题干",
            "kind": "unknown",
        }
    prompt = build_prompt(state, problem)
    if png is None and (problem.shapes or problem.images):
        prompt += "\n\n注意：题目图片不可用，仅依据选项与常识作答，并请在 note 中说明。"

    try:
        model_text = await call_model(cfg, prompt, png)
    except (ApiError, NetworkError) as exc:
        return {"ok": False, "error": str(exc), "kind": "unknown"}
    except Exception as exc:
        return {"ok": False, "error": f"调用 AI 发生意外错误：{type(exc).__name__}: {exc}", "kind": "unknown"}

    result = answer_result(problem, model_text)
    result["model"] = cfg.model
    result["protocol"] = cfg.protocol
    return result

async def test_ai(state: AppState, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    from dream.ai_client import test_connection

    base = ai_config_from_state(state)
    if overrides:
        merged = {
            "enabled": True,
            "protocol": str(overrides.get("protocol") or base.protocol),
            "base_url": str(overrides.get("base_url") or base.base_url),
            "model": str(overrides.get("model") or base.model),
            "api_key": str(overrides.get("api_key") or base.api_key),
            "timeout": base.timeout,
        }
        base = AIConfig(**merged).normalized()
    return await test_connection(base)
