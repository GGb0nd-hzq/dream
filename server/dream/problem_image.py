
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from .errors import ApiError, NetworkError
from .image_compose import ImageError, RawImage, decode_png, encode_png
from .models import Session

DEFAULT_WIDTH = 1080

MAX_CACHE_ENTRIES = 128

CACHE_TTL = 3000

@dataclass(slots=True)
class _CacheEntry:
    png: bytes
    created_at: float = field(default_factory=time.time)

def _resize_nearest(img: RawImage, target_w: int) -> RawImage:
    if target_w <= 0 or img.width == target_w:
        return img

    src_w, src_h = img.width, img.height
    ratio = target_w / src_w
    dst_h = max(1, int(round(src_h * ratio)))
    dst: list[tuple[int, int, int]] = []

    col_map = [min(src_w - 1, int(x / ratio)) for x in range(target_w)]

    for y in range(dst_h):
        src_y = min(src_h - 1, int(y / ratio)) * src_w
        row = img.pixels[src_y:src_y + src_w]
        dst.extend(row[c] for c in col_map)

    return RawImage(width=target_w, height=dst_h, pixels=dst)

class ProblemImageService:

    def __init__(self, transport: Any) -> None:
        self._t = transport
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    def _loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        key = id(loop)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _cache_key(self, problem_id: str, width: int) -> str:
        return f"{problem_id}:{width}"

    def _cache_get(self, key: str) -> bytes | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        if time.time() - entry.created_at > CACHE_TTL:
            self._cache.pop(key, None)
            return None
        return entry.png

    def _cache_put(self, key: str, png: bytes) -> None:
        if len(self._cache) >= MAX_CACHE_ENTRIES:
            oldest = min(self._cache.items(), key=lambda kv: kv[1].created_at)[0]
            self._cache.pop(oldest, None)
        self._cache[key] = _CacheEntry(png=png)

    def clear_cache(self) -> int:
        n = len(self._cache)
        self._cache.clear()
        return n

    async def _fetch(self, url: str, session: Session) -> bytes:
        headers = {
            "Cookie": session.cookie,
            "Referer": "https://www.yuketang.cn/",
            "Accept": "image/png,image/*,*/*",
        }
        if url.startswith(("http://", "https://")):
            return await self._t.get_bytes(url, headers=headers)
        return await self._t.get_bytes(url, headers=headers)

    async def build(
        self,
        session: Session,
        problem_id: str,
        *,
        shapes: list[dict[str, Any]] | None = None,
        images: list[str] | None = None,
        canvas_w: int = 0,
        canvas_h: int = 0,
        width: int = DEFAULT_WIDTH,
    ) -> bytes:
        key = self._cache_key(problem_id, width)
        hit = self._cache_get(key)
        if hit is not None:
            return hit

        async with self._loop_lock():
            hit = self._cache_get(key)
            if hit is not None:
                return hit
            png = await self._compose(session, shapes or [], images or [],
                                      canvas_w, canvas_h, width)
            self._cache_put(key, png)
            return png

    async def _compose(
        self,
        session: Session,
        shapes: list[dict[str, Any]],
        images: list[str],
        canvas_w: int,
        canvas_h: int,
        width: int,
    ) -> bytes:
        usable = [s for s in shapes if s.get("url")]
        if usable:
            results = await asyncio.gather(
                *[self._fetch(str(s["url"]), session) for s in usable],
                return_exceptions=True,
            )
            pieces_img: list[tuple[RawImage, float, float, float, float]] = []
            for sh, data in zip(usable, results):
                if isinstance(data, Exception) or not data:
                    continue
                try:
                    img = decode_png(data)
                except ImageError:
                    continue
                pieces_img.append(
                    (
                        img,
                        float(sh.get("left") or 0),
                        float(sh.get("top") or 0),
                        float(sh.get("width") or img.width or 1),
                        float(sh.get("height") or img.height or 1),
                    )
                )
            if not pieces_img:
                raise ApiError("题目图片全部下载或解码失败")

            w = canvas_w or int(max((l + ww for _, l, _, ww, _h in pieces_img), default=450))
            h = canvas_h or int(max((t + hh for _, _, t, _w, hh in pieces_img), default=720))
            out = _compose_nearest(pieces_img, w, h, width)
            return out

        urls = [u for u in images if u]
        if not urls:
            raise ApiError("这道题没有图片")

        results = await asyncio.gather(
            *[self._fetch(u, session) for u in urls],
            return_exceptions=True,
        )
        imgs: list[RawImage] = []
        for data in results:
            if isinstance(data, Exception) or not data:
                continue
            try:
                imgs.append(decode_png(data))
            except ImageError:
                continue
        if not imgs:
            raise ApiError("题目图片全部下载或解码失败")

        base_w = min(i.width for i in imgs)
        scaled = [_resize_nearest(i, base_w) for i in imgs]
        total_h = sum(i.height for i in scaled)
        canvas: list[tuple[int, int, int]] = []
        for i in scaled:
            canvas.extend(i.pixels)
            if i.width < base_w:
                pad = [(255, 255, 255)] * (base_w - i.width)
                canvas.extend(pad)
        merged = RawImage(width=base_w, height=total_h, pixels=canvas)
        merged = _resize_nearest(merged, width)
        return encode_png(merged.width, merged.height, merged.pixels)

def _compose_nearest(
    pieces: list[tuple[RawImage, float, float, float, float]],
    canvas_w: int,
    canvas_h: int,
    target_w: int,
) -> bytes:
    cw = max(1, int(canvas_w))
    ch = max(1, int(canvas_h))
    white = (255, 255, 255)
    canvas: list[tuple[int, int, int]] = [white] * (cw * ch)

    for img, left, top, pw, ph in pieces:
        x0 = int(round(left))
        y0 = int(round(top))
        box_w = max(1, int(round(pw)))
        box_h = max(1, int(round(ph)))

        ratio_src = img.width / img.height if img.height else 1.0
        ratio_box = box_w / box_h if box_h else 1.0

        if ratio_src > ratio_box:
            draw_w = box_w
            draw_h = max(1, int(round(box_w / ratio_src)))
        else:
            draw_h = box_h
            draw_w = max(1, int(round(box_h * ratio_src)))

        ox = x0 + (box_w - draw_w) // 2
        oy = y0 + (box_h - draw_h) // 2

        for ty in range(draw_h):
            cy = oy + ty
            if cy < 0 or cy >= ch:
                continue
            sy = min(img.height - 1, int(ty * img.height / draw_h))
            src_row = sy * img.width
            dst_row = cy * cw
            for tx in range(draw_w):
                cx = ox + tx
                if cx < 0 or cx >= cw:
                    continue
                sx = min(img.width - 1, int(tx * img.width / draw_w))
                canvas[dst_row + cx] = img.pixels[src_row + sx]

    merged = RawImage(width=cw, height=ch, pixels=canvas)
    merged = _resize_nearest(merged, target_w)
    return encode_png(merged.width, merged.height, merged.pixels)
