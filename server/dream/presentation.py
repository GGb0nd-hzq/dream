
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

@dataclass(slots=True)
class Slide:

    slide_id: str
    index: int
    cover: str
    has_problem: bool = False
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slide_id": self.slide_id,
            "index": self.index,
            "cover": self.cover,
            "has_problem": self.has_problem,
        }

@dataclass(slots=True)
class Presentation:

    presentation_id: str
    title: str = ""
    slides: list[Slide] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def page_count(self) -> int:
        return len(self.slides)

    def to_dict(self) -> dict[str, Any]:
        return {
            "presentation_id": self.presentation_id,
            "title": self.title,
            "page_count": self.page_count,
            "slides": [s.to_dict() for s in self.slides],
        }

def pick_presentation_id(hello: dict[str, Any]) -> str:
    if not isinstance(hello, dict):
        return ""

    direct = hello.get("presentation") or hello.get("presentationid")
    if direct:
        return str(direct)

    timeline = hello.get("timeline")
    if isinstance(timeline, list):
        for item in reversed(timeline):
            if not isinstance(item, dict):
                continue
            pres = item.get("pres") or item.get("presentation")
            if pres:
                return str(pres)
    return ""

def parse_presentation(payload: dict[str, Any], presentation_id: str = "") -> Presentation:
    if not isinstance(payload, dict):
        return Presentation(presentation_id=presentation_id)

    if "slides" in payload:
        data = payload
    else:
        inner = payload.get("data")
        data = inner if isinstance(inner, dict) else {}

    raw_slides = data.get("slides")
    slides: list[Slide] = []
    if isinstance(raw_slides, list):
        for i, item in enumerate(raw_slides):
            if not isinstance(item, dict):
                continue
            cover = str(item.get("cover") or item.get("cover_url") or "")
            slides.append(
                Slide(
                    slide_id=str(item.get("id") or item.get("sid") or ""),
                    index=int(item.get("index") or i + 1),
                    cover=cover,
                    has_problem=bool(
                        item.get("hasProblem") or item.get("problem") or item.get("prob")
                    ),
                    raw=item,
                )
            )

    return Presentation(
        presentation_id=presentation_id,
        title=str(data.get("title") or data.get("Title") or ""),
        slides=slides,
        raw=data,
    )
