
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Iterable, Sequence

BACKGROUND = (255, 255, 255)

class ImageError(Exception):
    pass

@dataclass(slots=True)
class RawImage:

    width: int
    height: int
    pixels: list[tuple[int, int, int]]

    def get(self, x: int, y: int) -> tuple[int, int, int]:
        if 0 <= x < self.width and 0 <= y < self.height:
            return self.pixels[y * self.width + x]
        return BACKGROUND

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c

def decode_png(data: bytes) -> RawImage:
    if not data or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError("不是合法的 PNG（签名不对）")

    pos = 8
    width = height = 0
    bit_depth = color_type = 0
    idat = bytearray()
    palette: list[tuple[int, int, int]] = []
    trns: bytes | None = None

    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length

        if ctype == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", body[:10])
            interlace = body[12]
            if interlace != 0:
                raise ImageError("不支持隔行扫描 PNG")
        elif ctype == b"PLTE":
            palette = [
                (body[i], body[i + 1], body[i + 2]) for i in range(0, len(body), 3)
            ]
        elif ctype == b"tRNS":
            trns = body
        elif ctype == b"IDAT":
            idat.extend(body)
        elif ctype == b"IEND":
            break

    if width <= 0 or height <= 0:
        raise ImageError("PNG 缺少 IHDR")
    if bit_depth != 8:
        raise ImageError(f"只支持 8 位色深，实际 {bit_depth}")

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ImageError(f"不支持的 PNG 颜色类型 {color_type}")
    if color_type == 3 and not palette:
        raise ImageError("调色板 PNG 缺少 PLTE")

    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        raise ImageError(f"IDAT 解压失败：{exc}") from exc

    stride = width * channels
    out = bytearray(height * stride)
    prev = bytearray(stride)
    src = 0

    for y in range(height):
        if src >= len(raw):
            raise ImageError("像素数据提前结束")
        filt = raw[src]
        src += 1
        line = bytearray(raw[src : src + stride])
        src += stride
        if len(line) < stride:
            raise ImageError("扫描行长度不足")

        if filt == 0:
            pass
        elif filt == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                up_left = prev[i - channels] if i >= channels else 0
                line[i] = (line[i] + _paeth(left, prev[i], up_left)) & 0xFF
        else:
            raise ImageError(f"未知的行过滤器 {filt}")

        out[y * stride : (y + 1) * stride] = line
        prev = line

    pixels: list[tuple[int, int, int]] = []
    if color_type == 0:
        transparent_g: int | None = None
        if trns is not None and len(trns) >= 2:
            transparent_g = (trns[0] << 8) | trns[1]
        for i in range(0, len(out), 1):
            g = out[i]
            pixels.append(BACKGROUND if g == transparent_g else (g, g, g))
    elif color_type == 2:
        transparent_rgb: tuple[int, int, int] | None = None
        if trns is not None and len(trns) >= 6:
            transparent_rgb = (trns[0] << 8 | trns[1], trns[2] << 8 | trns[3],
                               trns[4] << 8 | trns[5])
        for i in range(0, len(out), 3):
            rgb = (out[i], out[i + 1], out[i + 2])
            pixels.append(BACKGROUND if rgb == transparent_rgb else rgb)
    elif color_type == 3:
        for i in range(len(out)):
            idx = out[i]
            if idx >= len(palette):
                pixels.append(BACKGROUND)
                continue
            r, g, bb = palette[idx]
            if trns is not None and idx < len(trns):
                a = trns[idx]
                if a < 255:
                    inv = 255 - a
                    r = (r * a + 255 * inv) // 255
                    g = (g * a + 255 * inv) // 255
                    bb = (bb * a + 255 * inv) // 255
            pixels.append((r, g, bb))
    elif color_type == 4:
        for i in range(0, len(out), 2):
            g, a = out[i], out[i + 1]
            pixels.append(
                (
                    (g * a + 255 * (255 - a)) // 255,
                    (g * a + 255 * (255 - a)) // 255,
                    (g * a + 255 * (255 - a)) // 255,
                )
            )
    else:
        for i in range(0, len(out), 4):
            r, g, b, a = out[i], out[i + 1], out[i + 2], out[i + 3]
            if a == 255:
                pixels.append((r, g, b))
            else:
                inv = 255 - a
                pixels.append(
                    (
                        (r * a + 255 * inv) // 255,
                        (g * a + 255 * inv) // 255,
                        (b * a + 255 * inv) // 255,
                    )
                )

    if len(pixels) != width * height:
        raise ImageError("像素数量与尺寸不符")
    return RawImage(width=width, height=height, pixels=pixels)

def encode_png(width: int, height: int, pixels: Sequence[tuple[int, int, int]]) -> bytes:
    if width <= 0 or height <= 0:
        raise ImageError("尺寸必须为正")

    raw = bytearray()
    for y in range(height):
        raw.append(0)
        base = y * width
        for x in range(width):
            r, g, b = pixels[base + x]
            raw.append(r & 0xFF)
            raw.append(g & 0xFF)
            raw.append(b & 0xFF)

    def chunk(ctype: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + ctype
            + body
            + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )

@dataclass(slots=True)
class Piece:

    png: bytes
    left: float
    top: float
    width: float
    height: float

def compose(pieces: Iterable[Piece], canvas_w: float, canvas_h: float, *, scale: float = 2.0) -> bytes:
    W = max(1, int(round(canvas_w * scale)))
    H = max(1, int(round(canvas_h * scale)))
    if W * H > 40_000_000:
        raise ImageError(f"画布过大：{W}×{H}")

    canvas: list[tuple[int, int, int]] = [BACKGROUND] * (W * H)

    for piece in pieces:
        try:
            img = decode_png(piece.png)
        except ImageError:
            continue

        x0 = int(round(piece.left * scale))
        y0 = int(round(piece.top * scale))
        tw = max(1, int(round(piece.width * scale)))
        th = max(1, int(round(piece.height * scale)))

        for ty in range(th):
            sy = min(img.height - 1, int(ty * img.height / th))
            cy = y0 + ty
            if cy < 0 or cy >= H:
                continue
            row = cy * W
            for tx in range(tw):
                cx = x0 + tx
                if cx < 0 or cx >= W:
                    continue
                sx = min(img.width - 1, int(tx * img.width / tw))
                canvas[row + cx] = img.pixels[sy * img.width + sx]

    return encode_png(W, H, canvas)

def fallback_html(pieces: list[tuple[str, float, float, float, float]], w: float, h: float) -> str:
    imgs = "".join(
        f'<img src="{url}" style="position:absolute;left:{l}px;top:{t}px;'
        f'width:{pw}px;height:{ph}px">'
        for url, l, t, pw, ph in pieces
        if url
    )
    return (
        f'<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        f'<body style="margin:0;background:#fff">'
        f'<div style="position:relative;width:{w}px;height:{h}px;background:#fff">'
        f"{imgs}</div></body></html>"
    )
