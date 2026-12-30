#!/usr/bin/env python3
"""Polka-Dot Selfie Zine (f051 · 波点自拍海报集) offline video renderer.

Self-contained in-app renderer using only Python stdlib, Pillow, NumPy,
and ffmpeg (argv pipe, shell=False).
Output: 736x984 @ 30fps, default 540 frames (18.0s, 9 pages x 60 frames,
        last 12 frames quintic horizontal slide; configurable duration/speed)
        H.264 yuv420p MP4 + 3x3 QA keyframe contact sheet (all 9 pages).
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

CANVAS_W = 736
CANVAS_H = 984
FPS = 30
NUM_PAGES = 9
DEFAULT_FRAMES_PER_PAGE = 60
DEFAULT_SLIDE_FRAMES = 12

SKILL_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"
FONT_OSWALD = FONTS_DIR / "Oswald-Bold.ttf"
FONT_MONO = FONTS_DIR / "JetBrainsMono-Bold.ttf"
FONT_CJK = FONTS_DIR / "NotoSansSC-Bold.ttf"
REF_AUDIO_PATH = SKILL_ROOT / "assets" / "reference.m4a"

REPEAT_FOCUSES: list[tuple[float, float, float]] = [
    (0.50, 0.40, 1.00),
    (0.44, 0.35, 1.12),
    (0.56, 0.48, 1.10),
    (0.50, 0.56, 1.14),
    (0.38, 0.42, 1.14),
    (0.62, 0.38, 1.14),
    (0.50, 0.32, 1.15),
    (0.46, 0.52, 1.10),
    (0.54, 0.44, 1.06),
]

DEFAULT_TEXTS = [
    "DO.",
    "ISSUE 04",
    "MOOD",
    "SOFT LIGHT",
    "FRAME BY FRAME",
    "QUIET MOMENTS",
    "CITY LIGHTS NOW",
]


class RenderError(Exception):
    def __init__(self, code: str, message: str, remedy: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.details = details or {}


def emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def quintic_ease(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (6.0 * u - 15.0) + 10.0)


def parse_hex_color(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def contains_cjk(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x3000 <= cp <= 0x303F or 0xFF00 <= cp <= 0xFFEF:
            return True
    return False


def load_font(text: str, size: int, family: str = "oswald") -> tuple[ImageFont.FreeTypeFont, bool]:
    if contains_cjk(text):
        candidates = [FONT_CJK, FONT_OSWALD, FONT_MONO]
    elif family == "mono":
        candidates = [FONT_MONO, FONT_OSWALD, FONT_CJK]
    else:
        candidates = [FONT_OSWALD, FONT_MONO, FONT_CJK]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), max(12, int(size))), True
            except OSError:
                continue
    return ImageFont.load_default(), False


def resolve_input_path(raw: str, field: str) -> Path:
    if not raw or not isinstance(raw, str):
        raise RenderError("MISSING_INPUT", f"Missing path for '{field}'.", f"Provide a valid relative path for '{field}'.")
    if "://" in raw:
        raise RenderError("REMOTE_URL_FORBIDDEN", f"Remote URL forbidden for '{field}'.", "Use a workspace-relative path.")
    p = Path(raw)
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.is_file():
        raise RenderError(
            "FILE_NOT_FOUND",
            f"File not found for '{field}': {raw}",
            "Upload the file to the sandbox workspace and pass its exact relative path.",
            {"field": field, "path": raw},
        )
    return p


def cover_crop(img: Image.Image, target_w: int, target_h: int, focus: tuple[float, float], zoom: float = 1.0) -> Image.Image:
    src_w, src_h = img.size
    fx = float(np.clip(focus[0], 0.0, 1.0))
    fy = float(np.clip(focus[1], 0.0, 1.0))
    zoom = max(1.0, float(zoom))
    scale = max(target_w / src_w, target_h / src_h) * zoom
    crop_w = max(1, min(src_w, int(round(target_w / scale))))
    crop_h = max(1, min(src_h, int(round(target_h / scale))))
    x0 = int(round(np.clip(fx * src_w - crop_w / 2.0, 0.0, max(0.0, src_w - crop_w))))
    y0 = int(round(np.clip(fy * src_h - crop_h / 2.0, 0.0, max(0.0, src_h - crop_h))))
    return img.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((target_w, target_h), Image.Resampling.LANCZOS)


def region_luma(img: Image.Image, box: tuple[int, int, int, int]) -> float:
    w, h = img.size
    x0 = max(0, min(w - 1, int(box[0])))
    y0 = max(0, min(h - 1, int(box[1])))
    x1 = max(x0 + 1, min(w, int(box[2])))
    y1 = max(y0 + 1, min(h, int(box[3])))
    arr = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.float32) / 255.0
    return float(np.mean(0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]))


def draw_glossy_pearls(
    canvas: Image.Image,
    pts: list[tuple[float, float, float]],
    pearl_rgb: tuple[int, int, int],
) -> None:
    """Draw supersampled cute glossy sky-blue pearl dots with subtle white specular highlights."""
    ss = 3
    w, h = canvas.size
    layer = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for cx, cy, r in pts:
        sx, sy, sr = cx * ss, cy * ss, r * ss
        # Soft dark base shadow
        d.ellipse([sx - sr, sy - sr + 2 * ss, sx + sr, sy + sr + 2 * ss], fill=(16, 24, 42, 72))
        # Main pearl body
        d.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(*pearl_rgb, 245))
        # Crisp glossy upper-left highlight
        hr = sr * 0.34
        hx, hy = sx - sr * 0.28, sy - sr * 0.28
        d.ellipse([hx - hr, hy - hr, hx + hr, hy + hr], fill=(242, 252, 255, 225))
    canvas.alpha_composite(layer.resize((w, h), Image.Resampling.LANCZOS))


def draw_stretched_display_text(
    canvas: Image.Image,
    text: str,
    x: int,
    y: int,
    max_w: int,
    font_size: int,
    stretch_y: float,
    color_rgb: tuple[int, int, int],
) -> bool:
    """Render vertically-stretched neon display text (Oswald-Bold / NotoSansSC) with contrast protection."""
    if not text.strip():
        return True
    fs = font_size
    font, ok = load_font(text, fs, family="oswald")
    tmp = ImageDraw.Draw(canvas)
    bb = tmp.textbbox((0, 0), text, font=font)
    tw, th = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
    while fs > 24 and tw > max_w:
        fs -= 4
        font, ok = load_font(text, fs, family="oswald")
        bb = tmp.textbbox((0, 0), text, font=font)
        tw, th = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])

    ss = 2
    font_hi, ok_hi = load_font(text, fs * ss, family="oswald")
    ok = ok and ok_hi
    pad = 16
    raw_w = (tw + pad * 2) * ss
    raw_h = (th + pad * 2) * ss
    hi = Image.new("RGBA", (raw_w, raw_h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)
    bb_hi = hd.textbbox((0, 0), text, font=font_hi)
    ox = (raw_w - (bb_hi[2] - bb_hi[0])) // 2 - bb_hi[0]
    oy = (raw_h - (bb_hi[3] - bb_hi[1])) // 2 - bb_hi[1]

    # Measure target region luminance for automatic readability protection
    out_w = tw + pad * 2
    out_h = max(1, int(round((th + pad * 2) * stretch_y)))
    luma = region_luma(canvas, (x, y, x + out_w, y + out_h))

    # Shadow layer
    sh_hi = Image.new("RGBA", (raw_w, raw_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh_hi)
    sh_alpha = 185 if luma > 0.55 else 130
    sd.text((ox, oy + 4 * ss), text, font=font_hi, fill=(14, 6, 18, sh_alpha))
    sh_out = sh_hi.resize((out_w, out_h), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=5))

    stroke_w = 2 * ss if luma > 0.72 else 0
    hd.text(
        (ox, oy),
        text,
        font=font_hi,
        fill=(*color_rgb, 252),
        stroke_width=stroke_w,
        stroke_fill=(32, 8, 28, 170) if stroke_w else None,
    )
    fg_out = hi.resize((out_w, out_h), Image.Resampling.LANCZOS)
    canvas.alpha_composite(sh_out, dest=(x - pad, y - int(pad * stretch_y)))
    canvas.alpha_composite(fg_out, dest=(x - pad, y - int(pad * stretch_y)))
    return ok


def draw_ok_graphic_badge(
    canvas: Image.Image,
    cx: float,
    cy: float,
    scale: float,
    color_rgb: tuple[int, int, int],
) -> None:
    """Draw the iconic sky-blue geometric 'ok' graphic badge on Page 6 (3x supersampled)."""
    ss = 3
    w, h = canvas.size
    layer = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    sw = max(6, int(round(30 * scale * ss)))

    # Letter 'o': crisp geometric ring
    orx = 84 * scale * ss
    ory = 90 * scale * ss
    ocx = (cx - 72 * scale) * ss
    ocy = (cy + 26 * scale) * ss
    # Soft drop shadow
    sh = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)

    def draw_ok_shapes(dr: ImageDraw.ImageDraw, col: tuple[int, int, int, int], dy: float = 0.0) -> None:
        # Geometric 'o'
        dr.ellipse([ocx - orx, ocy - ory + dy, ocx + orx, ocy + ory + dy], outline=col, width=sw)
        # Geometric 'k': tall crisp stem + clean angled arms
        kx = (cx + 42 * scale) * ss
        k_top = (cy - 146 * scale) * ss + dy
        k_bot = (cy + 118 * scale) * ss + dy
        k_mid_y = (cy + 24 * scale) * ss + dy
        k_arm_x = (cx + 150 * scale) * ss
        k_upper_y = (cy - 62 * scale) * ss + dy
        k_lower_y = (cy + 118 * scale) * ss + dy
        dr.line([(kx, k_top), (kx, k_bot)], fill=col, width=sw)
        dr.line([(kx + sw * 0.25, k_mid_y + 6 * ss), (k_arm_x, k_upper_y)], fill=col, width=int(sw * 0.94))
        dr.line([(kx + sw * 0.45, k_mid_y - 4 * ss), (k_arm_x + 8 * scale * ss, k_lower_y)], fill=col, width=int(sw * 0.94))

    draw_ok_shapes(sd, (8, 18, 32, 115), dy=5 * ss)
    sh_small = sh.resize((w, h), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=4))
    draw_ok_shapes(d, (*color_rgb, 250), dy=0.0)
    fg_small = layer.resize((w, h), Image.Resampling.LANCZOS)
    canvas.alpha_composite(sh_small)
    canvas.alpha_composite(fg_small)


def draw_polka_dots(
    canvas: Image.Image,
    dots: list[tuple[float, float, float]],
    color_rgb: tuple[int, int, int],
    alpha: int = 250,
    clip_box: tuple[int, int, int, int] | None = None,
) -> None:
    ss = 3
    w, h = canvas.size
    layer = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for cx, cy, r in dots:
        sx, sy, sr = cx * ss, cy * ss, r * ss
        d.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(*color_rgb, alpha))
    down = layer.resize((w, h), Image.Resampling.LANCZOS)
    if clip_box is not None:
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rectangle(clip_box, fill=255)
        clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        clipped.paste(down, (0, 0), mask)
        canvas.alpha_composite(clipped)
    else:
        canvas.alpha_composite(down)


def draw_clean_label(
    canvas: Image.Image,
    text: str,
    x: int,
    y: int,
    size: int,
    family: str,
    color_rgb: tuple[int, int, int],
    align: str = "left",
    shadow: bool = True,
) -> bool:
    if not text.strip():
        return True
    font, ok = load_font(text, size, family=family)
    d = ImageDraw.Draw(canvas)
    bb = d.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    px = x - tw if align == "right" else (x - tw // 2 if align == "center" else x)
    py = y
    if shadow:
        pad = 10
        sh = Image.new("RGBA", (tw + pad * 2, th + pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((pad - bb[0], pad - bb[1] + 2), text, font=font, fill=(8, 12, 22, 150))
        canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=3)), dest=(px - pad, py - pad))
    d.text((px - bb[0], py - bb[1]), text, font=font, fill=(*color_rgb, 250))
    return ok


def split_closing_lines(title: str) -> list[str]:
    t = title.strip()
    if not t:
        return ["CITY", "LIGHTS", "NOW"]
    if "\n" in t:
        lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
        return lines[:3]
    if contains_cjk(t):
        if len(t) <= 4:
            return [t]
        mid = math.ceil(len(t) / 2)
        return [t[:mid], t[mid:]]
    words = t.split()
    if len(words) <= 3:
        return [w.upper() for w in words]
    # Group into 3 balanced lines
    n = len(words)
    c1 = max(1, n // 3)
    c2 = max(c1 + 1, (2 * n) // 3)
    return [" ".join(words[:c1]).upper(), " ".join(words[c1:c2]).upper(), " ".join(words[c2:]).upper()]


def build_zine_pages(
    photos: list[Image.Image],
    texts: list[str],
    palette: dict[str, tuple[int, int, int]],
    user_focuses: dict[int, tuple[float, float]],
) -> tuple[list[np.ndarray], bool]:
    """Render all 9 distinct editorial zine cards at 736x984."""
    n = len(photos)
    pages: list[np.ndarray] = []
    glyph_ok = True
    usage: dict[int, int] = {}

    navy = palette["navy"]
    pink = palette["pink"]
    sky = palette["sky"]
    cream = palette["cream"]
    cobalt = palette["cobalt"]

    def get_photo(page_idx: int, target_w: int, target_h: int, default_focus: tuple[float, float] = (0.50, 0.42)) -> Image.Image:
        p_idx = page_idx % n
        occ = usage.get(p_idx, 0)
        usage[p_idx] = occ + 1
        if page_idx in user_focuses:
            fx, fy = user_focuses[page_idx]
            zoom = 1.0
        elif p_idx in user_focuses and occ == 0:
            fx, fy = user_focuses[p_idx]
            zoom = 1.0
        elif occ == 0:
            fx, fy, zoom = default_focus[0], default_focus[1], 1.0
        else:
            fx, fy, zoom = REPEAT_FOCUSES[(occ * 2 + page_idx) % len(REPEAT_FOCUSES)]
        src = photos[p_idx]
        if occ >= 2 and occ % 2 == 1:
            src = ImageOps.mirror(src)
        return cover_crop(src, target_w, target_h, (fx, fy), zoom=zoom)

    # --- Page 1 (idx 0): Full-bleed portrait + cascading glossy sky-blue pearls ---
    p1 = get_photo(0, CANVAS_W, CANVAS_H, (0.50, 0.38)).convert("RGBA")
    pearls_p1 = [
        (214, 388, 7.0), (228, 434, 6.2), (242, 480, 6.8), (235, 532, 6.4),
        (256, 578, 7.2), (278, 622, 6.0), (264, 672, 6.6), (294, 718, 6.8),
        (240, 760, 5.8), (318, 768, 6.5), (274, 822, 7.0), (350, 816, 5.8),
        (308, 876, 6.6), (376, 868, 5.4), (344, 922, 6.0),
    ]
    draw_glossy_pearls(p1, pearls_p1, sky)
    pages.append(np.asarray(p1.convert("RGB"), dtype=np.uint8))

    # --- Page 2 (idx 1): Black-letterbox horizontal frame + airy monospace zine char overlay ---
    p2 = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 255))
    win2_y0, win2_h = 186, 612
    p2_photo = get_photo(1, CANVAS_W, win2_h, (0.50, 0.44)).convert("RGBA")
    p2.paste(p2_photo, (0, win2_y0))
    mono_f, ok = load_font("A", 20, family="mono")
    glyph_ok = glyph_ok and ok
    grid_layer = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid_layer)
    charset = "ZINELIGHTFRAME02STEP"
    k = 0
    for gy in range(win2_y0 + 18, win2_y0 + win2_h - 24, 58):
        for gx in range(28, CANVAS_W - 28, 66):
            # Keep central face/subject region clear & airy
            nx, ny = gx / CANVAS_W, (gy - win2_y0) / win2_h
            if 0.30 < nx < 0.70 and 0.24 < ny < 0.76:
                k += 1
                continue
            ch = charset[k % len(charset)]
            k += 1
            loc_luma = region_luma(p2, (gx - 6, gy - 6, gx + 22, gy + 24))
            if loc_luma > 0.68:
                gd.text((gx + 1, gy + 1), ch, font=mono_f, fill=(255, 255, 255, 110))
                gd.text((gx, gy), ch, font=mono_f, fill=(22, 34, 62, 165))
            else:
                gd.text((gx + 1, gy + 1), ch, font=mono_f, fill=(8, 12, 22, 130))
                gd.text((gx, gy), ch, font=mono_f, fill=(246, 249, 255, 195))
    p2.alpha_composite(grid_layer)
    pages.append(np.asarray(p2.convert("RGB"), dtype=np.uint8))

    # --- Page 3 (idx 2): Full-bleed photo + oversized deep-navy & cream polka dots ---
    p3 = get_photo(2, CANVAS_W, CANVAS_H, (0.50, 0.44)).convert("RGBA")
    navy_dots_p3 = [
        (36, 94, 48), (112, 46, 28), (696, 134, 54), (622, 68, 30),
        (56, 862, 52), (144, 926, 34), (684, 846, 46), (608, 924, 30),
    ]
    draw_polka_dots(p3, navy_dots_p3, navy, alpha=244)
    draw_glossy_pearls(p3, [(112, 134, 7.5), (636, 186, 7.5), (124, 872, 7.0), (626, 818, 7.5)], sky)
    pages.append(np.asarray(p3.convert("RGB"), dtype=np.uint8))

    # --- Page 4 (idx 3): Black-letterbox + tall vertically-stretched neon-pink display type (Text 0 & 1) ---
    p4 = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 255))
    win4_y0, win4_h = 114, 756
    p4_photo = get_photo(3, CANVAS_W, win4_h, (0.55, 0.44)).convert("RGBA")
    p4.paste(p4_photo, (0, win4_y0))
    ok = draw_stretched_display_text(
        p4,
        texts[0],
        x=48,
        y=win4_y0 + 115,
        max_w=int(CANVAS_W * 0.56),
        font_size=230,
        stretch_y=1.82,
        color_rgb=pink,
    )
    glyph_ok = glyph_ok and ok
    if texts[1]:
        ok = draw_clean_label(p4, texts[1], CANVAS_W - 34, win4_y0 + win4_h + 36, 22, "mono", (232, 236, 244), align="right", shadow=False)
        glyph_ok = glyph_ok and ok
    pages.append(np.asarray(p4.convert("RGB"), dtype=np.uint8))

    # --- Page 5 (idx 4): Split zine card (cream paper + bold deep-navy polka dots | framed photo) ---
    p5 = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 255))
    win5_y0, win5_h = 172, 640
    split_x = 264
    ImageDraw.Draw(p5).rectangle([0, win5_y0, split_x, win5_y0 + win5_h], fill=(*cream, 255))
    p5_photo = get_photo(4, CANVAS_W - split_x, win5_h, (0.50, 0.40)).convert("RGBA")
    p5.paste(p5_photo, (split_x, win5_y0))
    dots_p5 = [
        (16, win5_y0 + 96, 42),
        (140, win5_y0 + 158, 44),
        (256, win5_y0 + 56, 42),
        (264, win5_y0 + 214, 46),
        (280, win5_y0 + 372, 44),
        (164, win5_y0 + 474, 42),
        (18, win5_y0 + 506, 40),
        (248, win5_y0 + 584, 44),
    ]
    draw_polka_dots(p5, dots_p5, navy, alpha=252, clip_box=(0, win5_y0, split_x + 48, win5_y0 + win5_h))
    # Subtle zine micro-rule on left cream strip
    ImageDraw.Draw(p5).line([(24, win5_y0 + 318), (206, win5_y0 + 318)], fill=(*navy, 210), width=4)
    pages.append(np.asarray(p5.convert("RGB"), dtype=np.uint8))

    # --- Page 6 (idx 5): Black-letterbox + iconic sky-blue bold graphic "ok" badge ---
    p6 = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 255))
    win6_y0, win6_h = 114, 756
    p6_photo = get_photo(5, CANVAS_W, win6_h, (0.56, 0.40)).convert("RGBA")
    p6.paste(p6_photo, (0, win6_y0))
    draw_ok_graphic_badge(p6, cx=CANVAS_W * 0.42, cy=win6_y0 + win6_h * 0.62, scale=1.22, color_rgb=sky)
    pages.append(np.asarray(p6.convert("RGB"), dtype=np.uint8))

    # --- Page 7 (idx 6): Full-bleed editorial poster + stretched neon-pink headline & tag (Text 2 & 3) ---
    p7 = get_photo(6, CANVAS_W, CANVAS_H, (0.50, 0.44)).convert("RGBA")
    ok = draw_stretched_display_text(
        p7,
        texts[2],
        x=44,
        y=62,
        max_w=int(CANVAS_W * 0.72),
        font_size=148,
        stretch_y=1.52,
        color_rgb=pink,
    )
    glyph_ok = glyph_ok and ok
    if texts[3]:
        # High-contrast editorial pill tag in bottom-left
        tag_f, ok = load_font(texts[3], 24, family="mono")
        glyph_ok = glyph_ok and ok
        bb = ImageDraw.Draw(p7).textbbox((0, 0), texts[3], font=tag_f)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        px, py = 44, CANVAS_H - 94
        pill = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
        ImageDraw.Draw(pill).rounded_rectangle(
            [px - 16, py - 10, px + tw + 18, py + th + 12],
            radius=18,
            fill=(*navy, 224),
        )
        p7.alpha_composite(pill)
        ImageDraw.Draw(p7).text((px - bb[0], py - bb[1]), texts[3], font=tag_f, fill=(248, 250, 255, 252))
    draw_glossy_pearls(p7, [(642, 112, 8.5), (674, 152, 6.5), (632, 186, 7.0), (664, 224, 5.5)], sky)
    pages.append(np.asarray(p7.convert("RGB"), dtype=np.uint8))

    # --- Page 8 (idx 7): Zine monospace typography spread + deep-navy polka dots (Text 4 & 5) ---
    p8 = Image.new("RGBA", (CANVAS_W, CANVAS_H), (*cream, 255))
    frame_m = 46
    photo8_h = 688
    p8_photo = get_photo(7, CANVAS_W - frame_m * 2, photo8_h, (0.50, 0.44)).convert("RGBA")
    p8.paste(p8_photo, (frame_m, frame_m))
    # Playful deep-navy polka dots overlapping corners of the zine photo card
    dots_p8 = [
        (38, 64, 34), (694, 108, 42), (662, 694, 46), (52, 712, 32),
        (580, 916, 36), (696, 868, 48),
    ]
    draw_polka_dots(p8, dots_p8, navy, alpha=248)
    # Monospace editorial lines cleanly placed on the warm cream lower zine band (100% readable!)
    ok = draw_clean_label(p8, texts[4], frame_m, frame_m + photo8_h + 44, 36, "mono", navy, align="left", shadow=False)
    glyph_ok = glyph_ok and ok
    if texts[5]:
        ok = draw_clean_label(p8, texts[5], frame_m, frame_m + photo8_h + 104, 24, "mono", (76, 88, 116), align="left", shadow=False)
        glyph_ok = glyph_ok and ok
    ImageDraw.Draw(p8).line([(frame_m, frame_m + photo8_h + 150), (frame_m + 170, frame_m + photo8_h + 150)], fill=(*pink, 245), width=5)
    pages.append(np.asarray(p8.convert("RGB"), dtype=np.uint8))

    # --- Page 9 (idx 8): Iconic closing cover poster with deep-navy condensed stacked title (Text 6) ---
    p9 = get_photo(8, CANVAS_W, CANVAS_H, (0.52, 0.44)).convert("RGBA")
    lines = split_closing_lines(texts[6])
    # Measure upper-left luminance to guarantee razor-sharp readability
    ul_luma = region_luma(p9, (28, 70, 410, 390))
    if ul_luma >= 0.52:
        title_rgb = cobalt
        sh_col = (242, 246, 255, 120)
    else:
        # Mid-dark or dark photo background: auto-protect with crisp luminous ice-white & deep navy shadow
        title_rgb = (244, 248, 255)
        sh_col = (12, 24, 64, 210)

    fs9 = 104 if not contains_cjk(texts[6]) else 88
    # Ensure widest line fits comfortably inside 58% of width
    tmp_d = ImageDraw.Draw(p9)
    while fs9 > 44:
        f_test, _ = load_font(texts[6], fs9, family="oswald")
        max_lw = max((tmp_d.textbbox((0, 0), ln, font=f_test)[2] - tmp_d.textbbox((0, 0), ln, font=f_test)[0]) for ln in lines)
        if max_lw <= CANVAS_W * 0.58:
            break
        fs9 -= 6

    f9, ok = load_font(texts[6], fs9, family="oswald")
    glyph_ok = glyph_ok and ok
    cur_y = 84
    line_step = int(round(fs9 * 0.94))
    for ln in lines:
        bb = tmp_d.textbbox((0, 0), ln, font=f9)
        lw, lh = bb[2] - bb[0], bb[3] - bb[1]
        pad = 14
        sh_l = Image.new("RGBA", (lw + pad * 2, lh + pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(sh_l).text((pad - bb[0], pad - bb[1] + 3), ln, font=f9, fill=sh_col)
        p9.alpha_composite(sh_l.filter(ImageFilter.GaussianBlur(radius=4)), dest=(38 - pad, cur_y - pad))
        ImageDraw.Draw(p9).text((38 - bb[0], cur_y - bb[1]), ln, font=f9, fill=(*title_rgb, 252))
        cur_y += line_step

    # Refined upper-right editorial dot accent
    dot_col = cobalt if ul_luma >= 0.52 else (244, 248, 255)
    for di in range(3):
        dx = CANVAS_W - 48 - di * 18
        ImageDraw.Draw(p9).ellipse([dx - 4, 110 - 4, dx + 4, 110 + 4], fill=(*dot_col, 225))
    pages.append(np.asarray(p9.convert("RGB"), dtype=np.uint8))

    return pages, glyph_ok


def resolve_audio_track(cfg: dict[str, Any]) -> Path | None:
    audio_mode = str(cfg.get("audio_mode", "reference")).strip().lower()
    if audio_mode in {"mute", "silent", "none", "off"}:
        return None
    bgm_raw = str(cfg.get("bgm_path", cfg.get("bgm", "")) or "").strip()
    if bgm_raw:
        return resolve_input_path(bgm_raw, "bgm_path")
    if REF_AUDIO_PATH.is_file():
        return REF_AUDIO_PATH
    return None


def make_qa_contact_sheet(frames: list[tuple[int, float, np.ndarray]], out_path: Path) -> None:
    cols, rows = 3, 3
    tw, th = 240, 320
    pad = 14
    label_h = 28
    sheet_w = cols * tw + (cols + 1) * pad
    sheet_h = rows * (th + label_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (18, 20, 24))
    draw = ImageDraw.Draw(sheet)
    try:
        lbl_font = ImageFont.truetype(str(FONT_MONO), 13) if FONT_MONO.is_file() else ImageFont.load_default()
    except OSError:
        lbl_font = ImageFont.load_default()

    for idx, (f_idx, t_sec, arr) in enumerate(frames[:9]):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = pad + r * (th + label_h + pad)
        thumb = Image.fromarray(arr, mode="RGB").resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x0, y0))
        draw.rectangle([x0 - 1, y0 - 1, x0 + tw, y0 + th], outline=(62, 68, 78), width=1)
        draw.text((x0 + 4, y0 + th + 6), f"P{idx + 1} · f{f_idx:03d} ({t_sec:.2f}s)", font=lbl_font, fill=(224, 228, 236))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def run_render(cfg: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RenderError("FFMPEG_NOT_FOUND", "ffmpeg binary is not available.", "Install ffmpeg in the runtime environment.")

    # Resolve 1..N input photos gracefully
    raw_photos = cfg.get("photos")
    photo_list: list[str] = []
    if isinstance(raw_photos, list):
        photo_list = [str(p).strip() for p in raw_photos if str(p).strip()]
    elif isinstance(cfg.get("photo"), str) and cfg["photo"].strip():
        photo_list = [cfg["photo"].strip()]
    elif isinstance(cfg.get("source"), str) and cfg["source"].strip():
        photo_list = [cfg["source"].strip()]
    if not photo_list:
        raise RenderError("MISSING_PHOTO", "At least one input photo is required.", "Pass 1 to 9 relative photo paths in `photos`.")

    src_images: list[Image.Image] = []
    for idx, rp in enumerate(photo_list):
        p = resolve_input_path(rp, f"photos[{idx}]")
        try:
            src_images.append(ImageOps.exif_transpose(Image.open(p)).convert("RGB"))
        except Exception as exc:
            raise RenderError("PHOTO_DECODE_ERROR", f"Cannot decode photo '{rp}': {exc}", "Provide valid JPEG/PNG/WebP images.")

    # Parse up to 7 customizable text slots across pages 4, 7, 8, 9
    texts = DEFAULT_TEXTS[:]
    raw_text = cfg.get("text", cfg.get("texts"))
    if isinstance(raw_text, list) and raw_text:
        for i in range(min(7, len(raw_text))):
            val = str(raw_text[i]).strip()
            texts[i] = val
    elif isinstance(raw_text, str) and raw_text.strip():
        texts[6] = raw_text.strip()

    # Configurable duration or speed (default: 18.0s = 540 frames = 9 pages x 60 frames)
    frames_per_page = DEFAULT_FRAMES_PER_PAGE
    if cfg.get("duration") is not None:
        dur = float(np.clip(float(cfg["duration"]), 4.5, 36.0))
        frames_per_page = max(15, int(round((dur * FPS) / NUM_PAGES)))
    elif cfg.get("speed") is not None:
        spd = float(np.clip(float(cfg["speed"]), 0.5, 3.0))
        frames_per_page = max(15, int(round(DEFAULT_FRAMES_PER_PAGE / spd)))
    slide_frames = max(6, min(frames_per_page // 2, int(round(frames_per_page * (DEFAULT_SLIDE_FRAMES / DEFAULT_FRAMES_PER_PAGE)))))
    total_frames = NUM_PAGES * frames_per_page
    duration_sec = total_frames / FPS

    raw_pal = cfg.get("palette", {})
    if not isinstance(raw_pal, dict):
        raw_pal = {}
    palette = {
        "navy": parse_hex_color(raw_pal.get("navy", "#111d3c"), (17, 29, 60)),
        "pink": parse_hex_color(raw_pal.get("pink", "#ff2b85"), (255, 43, 133)),
        "sky": parse_hex_color(raw_pal.get("sky", "#4ec3f7"), (78, 195, 247)),
        "cream": parse_hex_color(raw_pal.get("cream", "#f7f5f0"), (247, 245, 240)),
        "cobalt": parse_hex_color(raw_pal.get("cobalt", "#10378a"), (16, 55, 138)),
    }

    raw_focuses = cfg.get("focus")
    user_focuses: dict[int, tuple[float, float]] = {}
    if isinstance(raw_focuses, list) and raw_focuses:
        if isinstance(raw_focuses[0], (int, float)) and len(raw_focuses) >= 2:
            user_focuses[0] = (float(raw_focuses[0]), float(raw_focuses[1]))
        else:
            for idx, item in enumerate(raw_focuses):
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    user_focuses[idx] = (float(item[0]), float(item[1]))

    audio_path = resolve_audio_track(cfg)
    pages, glyph_ok = build_zine_pages(src_images, texts, palette, user_focuses)

    # Precompute subtle 20px vertical seam gradient multiplier for smooth page-turn depth
    seam_w = 22
    seam_grad = np.linspace(0.58, 1.0, seam_w, dtype=np.float32)[None, :, None]

    outputs_dir = out_dir / "outputs"
    work_dir = out_dir / "work"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    mp4_path = outputs_dir / "final.mp4"
    qa_path = work_dir / "qa_keyframes.png"

    cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{CANVAS_W}x{CANVAS_H}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
    ]
    if audio_path is not None:
        cmd.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
    else:
        cmd.append("-an")
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
    )

    # Sample the exact calm center frame of each of the 9 pages for the 3x3 QA contact sheet
    qa_targets = {p * frames_per_page + max(1, (frames_per_page - slide_frames) // 2) for p in range(NUM_PAGES)}
    qa_frames: list[tuple[int, float, np.ndarray]] = []

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    assert proc.stdin is not None
    try:
        for f_idx in range(total_frames):
            page_idx = min(NUM_PAGES - 1, f_idx // frames_per_page)
            local_f = f_idx - page_idx * frames_per_page
            slide_start = frames_per_page - slide_frames

            if page_idx < NUM_PAGES - 1 and local_f >= slide_start:
                u = (local_f - slide_start + 1) / float(slide_frames)
                shift = int(round(CANVAS_W * quintic_ease(u)))
                shift = max(0, min(CANVAS_W, shift))
                if shift == 0:
                    frame = pages[page_idx]
                elif shift == CANVAS_W:
                    frame = pages[page_idx + 1]
                else:
                    frame = np.empty((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)
                    rem = CANVAS_W - shift
                    frame[:, :rem, :] = pages[page_idx][:, shift:, :]
                    frame[:, rem:, :] = pages[page_idx + 1][:, :shift, :]
                    # Subtle editorial shadow along the incoming page seam
                    sw = min(seam_w, shift)
                    if sw > 0:
                        seg = frame[:, rem : rem + sw, :].astype(np.float32) * seam_grad[:, :sw, :]
                        frame[:, rem : rem + sw, :] = np.clip(seg, 0.0, 255.0).astype(np.uint8)
            else:
                frame = pages[page_idx]

            proc.stdin.write(np.ascontiguousarray(frame).tobytes())
            if f_idx in qa_targets:
                qa_frames.append((f_idx, f_idx / FPS, frame.copy()))

        proc.stdin.close()
        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        ret = proc.wait()
        if ret != 0:
            raise RenderError(
                "FFMPEG_ENCODE_FAILED",
                f"ffmpeg exited with status {ret}.",
                "Check ffmpeg encoder availability and output directory permissions.",
                {"stderr": stderr_bytes.decode("utf-8", errors="replace")[:500]},
            )
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise

    qa_frames.sort(key=lambda item: item[0])
    make_qa_contact_sheet(qa_frames, qa_path)

    cwd = Path.cwd().resolve()
    try:
        rel_mp4 = mp4_path.resolve().relative_to(cwd).as_posix()
        rel_qa = qa_path.resolve().relative_to(cwd).as_posix()
    except ValueError:
        rel_mp4 = mp4_path.as_posix()
        rel_qa = qa_path.as_posix()

    return {
        "status": "success",
        "artifact": {
            "type": "video/mp4",
            "relative_path": rel_mp4,
            "width": CANVAS_W,
            "height": CANVAS_H,
            "fps": FPS,
            "frames": total_frames,
            "duration_sec": round(duration_sec, 3),
            "has_audio": audio_path is not None,
        },
        "qa": {
            "keyframes_relative_path": rel_qa,
        },
        "metadata": {
            "input_photo_count": len(src_images),
            "pages": NUM_PAGES,
            "frames_per_page": frames_per_page,
            "slide_frames": slide_frames,
            "texts": texts,
        },
        "checks": {
            "glyph_coverage": "ok" if glyph_ok else "partial",
            "external_network_urls": 0,
        },
        "visual_review": "not_performed",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Polka-Dot Selfie Zine (f051) offline renderer.")
    parser.add_argument("--out", required=True, help="Output directory inside workspace.")
    parser.add_argument("--config-json", dest="config_json", default=None, help="JSON config string.")
    parser.add_argument("--config", dest="config_path", default=None, help="Optional JSON config file or '-' for stdin.")
    args = parser.parse_args()

    try:
        if args.config_json is not None:
            cfg = json.loads(args.config_json)
        elif args.config_path == "-":
            cfg = json.loads(sys.stdin.read())
        elif args.config_path is not None:
            cfg = json.loads(Path(args.config_path).read_text(encoding="utf-8"))
        else:
            raise RenderError("MISSING_CONFIG", "No --config-json provided.", "Pass task parameters via --config-json '<json>'.")
        if not isinstance(cfg, dict):
            raise RenderError("INVALID_CONFIG", "Config root must be a JSON object.", "Pass a JSON object.")

        result = run_render(cfg, Path(args.out))
        emit_json(result)
        return 0
    except RenderError as err:
        emit_json({"status": "failed", "error": {"code": err.code, "message": err.message, "remedy": err.remedy, "details": err.details}})
        return 1
    except json.JSONDecodeError as exc:
        emit_json(
            {
                "status": "failed",
                "error": {
                    "code": "INVALID_JSON",
                    "message": f"Invalid JSON in --config-json: {exc}",
                    "remedy": "Ensure valid double-quoted JSON wrapped in single quotes.",
                    "details": {},
                },
            }
        )
        return 1
    except Exception as exc:
        emit_json(
            {
                "status": "failed",
                "error": {
                    "code": "UNEXPECTED_ERROR",
                    "message": str(exc),
                    "remedy": "Verify input paths and config values and retry once.",
                    "details": {"type": type(exc).__name__},
                },
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
