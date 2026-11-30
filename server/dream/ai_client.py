
from __future__ import annotations

import base64
import json
from typing import Any

from .ai_config import (
    AIConfig,
    AIAnswer,
    build_vision_prompt,
    parse_ai_answer,
    to_data_url,
)
from .ai_transport import TransportError, TransportTimeout, post_json
from .errors import ApiError, NetworkError

_HINTS = {
    401: "API Key 无效或已过期",
    403: "API Key 没有该模型的权限",
    404: "基地址或模型名不对（404）；确认 base_url 是否包含 /v1 等前缀",
    429: "请求太频繁或额度用尽（429）",
    500: "AI 服务端内部错误（500）",
    502: "AI 网关错误（502）",
    503: "AI 服务暂不可用（503）",
}

def _explain(status: int, body: str) -> str:
    hint = _HINTS.get(status, f"HTTP {status}")
    snippet = (body or "").strip().replace("\n", " ")[:200]
    return f"{hint}。服务端原话：{snippet}" if snippet else hint

class AIClient:

    def __init__(self, config: AIConfig) -> None:
        self._cfg = config.normalized()

    async def recognize(
        self,
        png_bytes: bytes,
        *,
        option_labels: list[str],
        problem_type: str = "MultipleChoice",
        score: float = 0.0,
        is_multi: bool | None = None,
    ) -> AIAnswer:
        cfg = self._cfg
        probs = cfg.problems()
        if probs:
            return AIAnswer(error="AI 配置不完整：" + "；".join(probs))
        if not png_bytes:
            return AIAnswer(error="题目图片为空，无法识别")

        multi = is_multi
        if multi is None:
            multi = problem_type in ("MultipleChoice", "MultipleChoiceMA")

        prompt = build_vision_prompt(
            problem_type=problem_type,
            option_labels=option_labels,
            is_multi=bool(multi),
            score=score,
            want_reasoning=cfg.want_reasoning,
        )

        try:
            if cfg.protocol == "openai":
                text = await self._call_openai(png_bytes, prompt)
            elif cfg.protocol == "anthropic":
                text = await self._call_anthropic(png_bytes, prompt)
            elif cfg.protocol == "gemini":
                text = await self._call_gemini(png_bytes, prompt)
            else:
                return AIAnswer(error=f"不支持的协议：{cfg.protocol}")
        except NetworkError as exc:
            return AIAnswer(error=f"网络请求失败：{exc}")
        except ApiError as exc:
            return AIAnswer(error=str(exc))
        except Exception as exc:
            return AIAnswer(error=f"调用 AI 时发生意外错误：{type(exc).__name__}: {exc}")

        return parse_ai_answer(text, option_labels)

    async def _post(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        cfg = self._cfg
        try:
            status, text = await post_json(url, payload, headers, cfg.timeout)
        except TransportTimeout as exc:
            raise NetworkError(f"AI 请求超时（{cfg.timeout:.0f} 秒）") from exc
        except TransportError as exc:
            raise NetworkError(str(exc)) from exc

        if status >= 400:
            raise ApiError(_explain(status, text), code=status)
        try:
            return json.loads(text)
        except Exception as exc:
            raise ApiError(f"AI 返回的不是 JSON：{text[:200]}") from exc

    async def _call_openai(self, png: bytes, prompt: str) -> str:
        cfg = self._cfg
        url = f"{cfg.base_url}/chat/completions"
        payload = {
            "model": cfg.model,
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": to_data_url(png)}},
                    ],
                }
            ],
        }
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        data = await self._post(url, payload, headers)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ApiError(f"响应里没有 choices：{json.dumps(data, ensure_ascii=False)[:200]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(
                str(p.get("text") or "") for p in content if isinstance(p, dict)
            )
        return str(content or "")

    async def _call_anthropic(self, png: bytes, prompt: str) -> str:
        cfg = self._cfg
        url = f"{cfg.base_url}/v1/messages"
        payload = {
            "model": cfg.model,
            "max_tokens": cfg.max_tokens,
            "temperature": cfg.temperature,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": base64.b64encode(png).decode("ascii"),
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        headers = {
            "x-api-key": cfg.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        data = await self._post(url, payload, headers)
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ApiError(f"响应里没有 content：{json.dumps(data, ensure_ascii=False)[:200]}")
        return "".join(
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )

    async def _call_gemini(self, png: bytes, prompt: str) -> str:
        cfg = self._cfg
        url = f"{cfg.base_url}/v1beta/models/{cfg.model}:generateContent?key={cfg.api_key}"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {
                            "inline_data": {
                                "mime_type": "image/png",
                                "data": base64.b64encode(png).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {
                "maxOutputTokens": cfg.max_tokens,
                "temperature": cfg.temperature,
            },
        }
        headers = {"Content-Type": "application/json"}
        data = await self._post(url, payload, headers)
        cands = data.get("candidates")
        if not isinstance(cands, list) or not cands:
            raise ApiError(f"响应里没有 candidates：{json.dumps(data, ensure_ascii=False)[:200]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))

async def test_connection(config: AIConfig) -> dict[str, Any]:
    cfg = config.normalized()
    probs = cfg.problems()
    if probs:
        return {"ok": False, "error": "配置不完整：" + "；".join(probs)}

    ping = {
        "model": cfg.model,
        "max_tokens": 8,
        "messages": [{"role": "user", "content": "ping"}],
    }
    if cfg.protocol == "openai":
        url = f"{cfg.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        payload = ping
    elif cfg.protocol == "anthropic":
        url = f"{cfg.base_url}/v1/messages"
        headers = {
            "x-api-key": cfg.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = ping
    else:
        url = f"{cfg.base_url}/v1beta/models/{cfg.model}:generateContent?key={cfg.api_key}"
        headers = {"Content-Type": "application/json"}
        payload = {"contents": [{"parts": [{"text": "ping"}]}]}

    try:
        status, text = await post_json(url, payload, headers, 20.0)
    except TransportTimeout:
        return {"ok": False, "error": "连接超时（20 秒）"}
    except TransportError as exc:
        return {"ok": False, "error": f"网络错误：{exc}"}

    if status >= 400:
        return {"ok": False, "error": _explain(status, text or "")}
    return {"ok": True, "status": status, "model": cfg.model, "protocol": cfg.protocol}
