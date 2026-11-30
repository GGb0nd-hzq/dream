
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

Protocol = Literal["openai", "anthropic", "gemini"]

PROTOCOLS: tuple[str, ...] = ("openai", "anthropic", "gemini")

PROTOCOL_LABELS: dict[str, str] = {
    "openai": "OpenAI 兼容（/chat/completions）",
    "anthropic": "Anthropic Messages（/v1/messages）",
    "gemini": "Google Gemini（generateContent）",
}

PRESETS: dict[str, dict[str, str]] = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    "anthropic": {
        "base_url": "https://api.anthropic.com",
        "model": "claude-3-5-sonnet-20241022",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-2.0-flash",
    },
    "zhipu": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-flash",
    },
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-max",
    },
    "moonshot": {
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k-vision-preview",
    },
    "local": {
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "llava",
    },
}

@dataclass(slots=True)
class AIConfig:

    enabled: bool = False
    protocol: str = "openai"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    max_tokens: int = 1024
    temperature: float = 0.0
    timeout: float = 90.0
    want_reasoning: bool = True

    def normalized(self) -> "AIConfig":
        return AIConfig(
            enabled=bool(self.enabled),
            protocol=(self.protocol or "openai").strip().lower(),
            base_url=(self.base_url or "").strip().rstrip("/"),
            model=(self.model or "").strip(),
            api_key=(self.api_key or "").strip(),
            max_tokens=max(64, min(8192, int(self.max_tokens or 1024))),
            temperature=max(0.0, min(2.0, float(self.temperature or 0.0))),
            timeout=max(10.0, min(300.0, float(self.timeout or 90.0))),
            want_reasoning=bool(self.want_reasoning),
        )

    def problems(self) -> list[str]:
        out: list[str] = []
        if not self.enabled:
            out.append("AI 识别未启用")
        if self.protocol not in PROTOCOLS:
            out.append(f"不支持协议 {self.protocol!r}（可选：{', '.join(PROTOCOLS)}）")
        if not self.base_url:
            out.append("未填写基地址")
        elif not re.match(r"^https?://", self.base_url):
            out.append("基地址必须以 http:// 或 https:// 开头")
        if not self.model:
            out.append("未填写模型名")
        if not self.api_key:
            out.append("未填写 API Key")
        return out

    @property
    def ready(self) -> bool:
        return not self.problems()

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "api_key_masked": mask_key(self.api_key),
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "timeout": self.timeout,
            "want_reasoning": self.want_reasoning,
            "ready": self.ready,
            "problems": self.problems(),
        }

def mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "•" * len(k)
    return f"{k[:5]}…{k[-4:]}"

OUTPUT_SCHEMA_DOC = """\
你必须只输出一个 JSON 对象，不要任何解释文字、不要 Markdown 代码块围栏。

JSON 结构：
{
  "answers": [
    {"label": "A", "reason": "为什么选它（一句话）"},
    ...
  ],
  "confidence": 0.0 到 1.0 之间的小数,
  "note": "可选补充说明，没有就填空字符串"
}

字段规则：
- answers：数组，元素是本次作答选中的选项标签。单选/判断只放 1 个；
  多选按字母升序放多个；无法判断时给空数组 []。
- label：必须是选项标签（如 "A"、"B"），不要写选项内容，不要加标点。
- reason：一句话说明依据，不超过 60 字。
- confidence：你对本次作答的整体把握，0 = 完全瞎猜，1 = 完全确定。
- note：题目有歧义、图片不清、或需要额外说明时写这里，否则空字符串。

严禁：
- 输出 JSON 以外的任何内容（包括 ```json 围栏）
- 编造选项标签（只能用下面给出的标签）
- 在 label 里写 "A." 或 "选项A"，只能是单个大写字母
"""

def build_vision_prompt(
    *,
    problem_type: str,
    option_labels: list[str],
    is_multi: bool,
    score: float = 0.0,
    want_reasoning: bool = True,
) -> str:
    labels = "、".join(option_labels) if option_labels else "（无明确选项）"
    kind = "多选题（可能不止一个正确选项）" if is_multi else "单选题（只有一个正确选项）"

    parts = [
        "你是一个严谨的答题助手。图片里是一道来自在线教育平台的题目，",
        "包含题干（可能有数学公式）和若干选项。",
        "",
        "任务：",
        f"1. 仔细阅读图片中的题目文字与公式；",
        f"2. 判断题型：{kind}（题型标识：{problem_type}，分值 {score}）；",
        f"3. 从这些选项标签中选择答案：{labels}；",
        "4. 如果图片模糊或信息不足，把 confidence 调低，并在 note 里说明。",
        "",
        "注意：",
        "- 数学公式请按图片实际内容理解，不要按常识猜测。",
        "- 多选时把所有正确选项都列出，按字母升序。",
        "- 不要因为选项排列顺序而偏向某个答案，要看选项内容本身。",
        "",
        OUTPUT_SCHEMA_DOC,
    ]
    if not want_reasoning:
        parts.insert(-1, "- reason 字段填空字符串即可。")
    return "\n".join(parts)

@dataclass(slots=True)
class AIAnswer:

    labels: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    confidence: float = 0.0
    note: str = ""
    raw_text: str = ""
    error: str = ""

    @property
    def result(self) -> str:
        return "".join(self.labels)

    @property
    def ok(self) -> bool:
        return bool(self.labels) and not self.error

    def to_dict(self) -> dict[str, Any]:
        return {
            "result": self.result,
            "labels": self.labels,
            "reason": "；".join(x for x in self.reasons if x),
            "confidence": self.confidence,
            "note": self.note,
            "ok": self.ok,
            "error": self.error,
        }

def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.+?)\s*```", t, re.S)
    if m:
        return m.group(1).strip()
    return t

def parse_ai_answer(text: str, allowed: list[str]) -> AIAnswer:
    raw = _strip_fences(text)
    allowed_set = {x.upper() for x in allowed}
    data: dict[str, Any] | None = None

    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            data = parsed
    except Exception:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    data = parsed
            except Exception:
                data = None

    if data is None:
        found = re.findall(r'"label"\s*:\s*"([A-Za-z])"', raw)
        if not found:
            found = re.findall(r"\b([A-Z])\b", raw)
        labels = [x.upper() for x in found if x.upper() in allowed_set]
        if labels:
            return AIAnswer(
                labels=sorted(set(labels)),
                confidence=0.3,
                note="模型未按 JSON 输出，已从文本推断",
                raw_text=text,
            )
        return AIAnswer(
            raw_text=text,
            error="模型输出无法解析成答案（既不是 JSON，也没有可识别的选项标签）",
        )

    answers = data.get("answers")
    labels: list[str] = []
    reasons: list[str] = []
    if isinstance(answers, list):
        for item in answers:
            if isinstance(item, dict):
                lab = str(item.get("label") or "").strip().upper()
                chars = [c for c in re.sub(r"[^A-Z]", "", lab)]
                picked = [c for c in chars if c in allowed_set]
                if not picked:
                    continue
                for c in picked:
                    if c not in labels:
                        labels.append(c)
                r = item.get("reason")
                if r:
                    reasons.append(str(r)[:120])
            elif isinstance(item, str):
                for c in re.sub(r"[^A-Za-z]", "", item).upper():
                    if c in allowed_set and c not in labels:
                        labels.append(c)

    conf = data.get("confidence")
    try:
        confidence = max(0.0, min(1.0, float(conf)))
    except (TypeError, ValueError):
        confidence = 0.0

    note = str(data.get("note") or "")[:200]

    if not labels:
        return AIAnswer(
            confidence=confidence,
            note=note,
            raw_text=text,
            error="模型认为无法确定答案（answers 为空）",
        )

    return AIAnswer(
        labels=sorted(labels),
        reasons=reasons,
        confidence=confidence,
        note=note,
        raw_text=text,
    )

def to_data_url(png_bytes: bytes) -> str:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"
