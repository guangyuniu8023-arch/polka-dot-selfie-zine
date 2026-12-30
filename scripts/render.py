#!/usr/bin/env python3
"""Polka-Dot Selfie Zine (b5-f051 · 波点自拍海报集) offline video renderer.

Self-contained in-app renderer using Python stdlib, Pillow, NumPy, optional
OpenCV (guarded face-anchoring), and ffmpeg (argv pipe, shell=False).
Supports 1..N arbitrary count of photos and/or video clips mixed freely,
cycling cleanly across the 6 iconic f051 editorial zine archetypes.
Output: 736x984 @ 30fps, 60 frames (2.0s) per page with 12-frame quintic
        horizontal page slide (configurable duration/speed),
        H.264 yuv420p +faststart MP4 + QA keyframe contact sheet.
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

try:
    import cv2  # type: ignore
except Exception:
    cv2 = None

CANVAS_W = 736
CANVAS_H = 984
FPS = 30
DEFAULT_FRAMES_PER_PAGE = 60
DEFAULT_SLIDE_FRAMES = 12
NUM_ARCHETYPES = 6

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".mts", ".m2ts"}

SKILL_ROOT = Path(__file__).resolve().parent.parent
FONTS_DIR = SKILL_ROOT / "assets" / "fonts"
FONT_OSWALD = FONTS_DIR / "Oswald-Bold.ttf"
FONT_MONO = FONTS_DIR / "CourierPrime-Regular.ttf"
FONT_CJK = FONTS_DIR / "NotoSansSC-Bold.ttf"
REF_AUDIO_PATH = SKILL_ROOT / "assets" / "reference.m4a"

DEFAULT_SLOTS = {
    "matrix": "NIGHT FRAME SOFT LIGHT",
    "pink_word": "NOW.",
    "split_caption": "quiet frame / daily log",
    "cover_title": "CITY\nLIGHTS\nNOW",
    "cover_sub": "editorial frame 06",
}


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
                return ImageFont.truetype(str(path), max(10, int(size))), True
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


def is_video_path(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTS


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


def region_luma_255(rgb_arr: np.ndarray, box: tuple[int, int, int, int]) -> float:
    h, w, _ = rgb_arr.shape
    x0 = max(0, min(w - 1, int(box[0])))
    y0 = max(0, min(h - 1, int(box[1])))
    x1 = max(x0 + 1, min(w, int(box[2])))
    y1 = max(y0 + 1, min(h, int(box[3])))
    patch = rgb_arr[y0:y1, x0:x1].astype(np.float32)
    return float(np.mean(0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2]))


def detect_face_box_px(rgb_arr: np.ndarray) -> tuple[int, int, int, int] | None:
    """Optional guarded OpenCV Haar frontal face detector returning (x, y, w, h) in pixels."""
    if cv2 is None:
        return None
    try:
        gray = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape
        for xml_name in ("haarcascade_frontalface_alt2.xml", "haarcascade_frontalface_default.xml"):
            cascade_path = Path(cv2.data.haarcascades) / xml_name
            if not cascade_path.is_file():
                continue
            clf = cv2.CascadeClassifier(str(cascade_path))
            faces = clf.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=4, minSize=(int(w * 0.18), int(h * 0.14)))
            if len(faces) > 0:
                fx, fy, fw, fh = max(faces, key=lambda b: int(b[2]) * int(b[3]))
                # Sanity guard: ignore spurious detections outside upper/mid portrait zone
                if 0.05 * h <= fy <= 0.52 * h and fw >= 0.22 * w:
                    return (int(fx), int(fy), int(fw), int(fh))
        return None
    except Exception:
        return None


class VideoWindowReader:
    """Streams live cover-cropped RGB24 frames into a target window via ffmpeg rawvideo pipe."""

    def __init__(self, ffmpeg_bin: str, path: Path, w: int, h: int, focus: tuple[float, float]):
        self.ffmpeg_bin = ffmpeg_bin
        self.path = path
        self.w = w
        self.h = h
        self.focus = focus
        self.frame_bytes = w * h * 3
        self.proc: subprocess.Popen[bytes] | None = None
        self.last_frame: np.ndarray | None = None
        self.first_frame: np.ndarray = self._probe_first_frame()

    def _build_vf(self) -> str:
        fx = float(np.clip(self.focus[0], 0.0, 1.0))
        fy = float(np.clip(self.focus[1], 0.0, 1.0))
        return (
            f"fps={FPS},"
            f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,"
            f"crop={self.w}:{self.h}:(iw-{self.w})*{fx:.4f}:(ih-{self.h})*{fy:.4f}"
        )

    def _probe_first_frame(self) -> np.ndarray:
        cmd = [
            self.ffmpeg_bin,
            "-loglevel",
            "error",
            "-i",
            str(self.path),
            "-vf",
            self._build_vf(),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        if res.returncode != 0 or len(res.stdout) < self.frame_bytes:
            raise RenderError(
                "VIDEO_DECODE_ERROR",
                f"Cannot decode video '{self.path.name}'.",
                "Provide a valid MP4/MOV/WebM video file.",
                {"stderr": res.stderr.decode("utf-8", errors="replace")[:300]},
            )
        return np.frombuffer(res.stdout[: self.frame_bytes], dtype=np.uint8).reshape((self.h, self.w, 3)).copy()

    def start(self) -> None:
        if self.proc is not None:
            return
        cmd = [
            self.ffmpeg_bin,
            "-loglevel",
            "error",
            "-stream_loop",
            "-1",
            "-i",
            str(self.path),
            "-vf",
            self._build_vf(),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)

    def next_frame(self) -> np.ndarray:
        if self.proc is None:
            self.start()
        assert self.proc is not None and self.proc.stdout is not None
        buf = self.proc.stdout.read(self.frame_bytes)
        if len(buf) == self.frame_bytes:
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((self.h, self.w, 3))
            self.last_frame = arr
            return arr
        return self.last_frame if self.last_frame is not None else self.first_frame

    def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdout:
                    self.proc.stdout.close()
                self.proc.terminate()
                self.proc.wait(timeout=1.5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None


def sample_cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    n: int,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(n):
        t = i / float(max(1, n - 1))
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def draw_pearl_streams_overlay(ref_rgb: np.ndarray, pearl_rgb: tuple[int, int, int]) -> Image.Image:
    """Archetype 0 (f051 panel 1): Two delicate curved dotted streams of tiny glossy cyan 3D pearls."""
    face = detect_face_box_px(ref_rgb)
    if face is not None:
        fx, fy, fw, fh = face
        # Stream 1: starts along left cheek/jaw contour, sweeps smoothly down collar/chest
        x1_top = float(np.clip(fx + fw * 0.06, 96.0, CANVAS_W * 0.42))
        y1_top = float(np.clip(fy + fh * 0.48, 280.0, 440.0))
        s1 = sample_cubic_bezier(
            (x1_top, y1_top),
            (x1_top + 42.0, y1_top + 165.0),
            (x1_top - 14.0, y1_top + 350.0),
            (x1_top + 86.0, CANVAS_H - 34.0),
            11,
        )
        # Stream 2: gracefully separated (~110-150px right) draping along chin/collarbone
        x2_top = float(np.clip(x1_top + max(115.0, fw * 0.46), 240.0, CANVAS_W * 0.64))
        y2_top = float(np.clip(y1_top + 115.0, 380.0, 560.0))
        s2 = sample_cubic_bezier(
            (x2_top, y2_top),
            (x2_top + 96.0, y2_top + 130.0),
            (x2_top - 26.0, y2_top + 260.0),
            (x2_top + 52.0, CANVAS_H - 42.0),
            9,
        )
    else:
        # Tasteful gracefully separated S-curves matching f051 panel 1 cheek-to-collar drape
        s1 = sample_cubic_bezier((196.0, 388.0), (242.0, 536.0), (192.0, 718.0), (288.0, 952.0), 11)
        s2 = sample_cubic_bezier((342.0, 512.0), (458.0, 636.0), (326.0, 782.0), (406.0, 944.0), 9)

    ss = 4
    layer = Image.new("RGBA", (CANVAS_W * ss, CANVAS_H * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    all_pts = [(x, y, 6.8 if i % 3 != 1 else 6.0) for i, (x, y) in enumerate(s1)] + [
        (x, y, 6.4 if i % 2 == 0 else 5.8) for i, (x, y) in enumerate(s2)
    ]

    for cx, cy, r in all_pts:
        if cx < 10 or cx > CANVAS_W - 10 or cy < 10 or cy > CANVAS_H - 10:
            continue
        sx, sy, sr = cx * ss, cy * ss, r * ss
        # Soft drop shadow
        d.ellipse([sx - sr, sy - sr + 2.2 * ss, sx + sr, sy + sr + 2.2 * ss], fill=(12, 24, 42, 92))
        # Subtle sky outer glow
        gr = sr * 1.25
        d.ellipse([sx - gr, sy - gr, sx + gr, sy + gr], fill=(*pearl_rgb, 48))
        # Main pearl body
        d.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(*pearl_rgb, 248))
        # Bright white upper-left specular highlight
        hr = sr * 0.36
        hx, hy = sx - sr * 0.28, sy - sr * 0.28
        d.ellipse([hx - hr, hy - hr, hx + hr, hy + hr], fill=(248, 254, 255, 240))

    return layer.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS)


def draw_micro_matrix_overlay(
    ref_rgb: np.ndarray,
    win_y0: int,
    win_h: int,
    phrase: str,
) -> tuple[Image.Image, bool]:
    """Archetype 1 (f051 panel 2): Airy full-frame thin white monospace letter matrix + crisp white accent line."""
    layer = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    clean = "".join(ch.upper() for ch in phrase if not ch.isspace())
    if not clean:
        clean = "NIGHTFRAMESOFTLIGHT"
    font, ok = load_font(clean, 24, family="mono")

    # Shadow layer & crisp glyph layer
    sh = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    fd = ImageDraw.Draw(layer)

    step_x, step_y = 64, 56
    start_x, start_y = 24, win_y0 + 14
    idx = 0
    for gy in range(start_y, win_y0 + win_h - 24, step_y):
        for gx in range(start_x, CANVAS_W - 24, step_x):
            ch = clean[idx % len(clean)]
            idx += 1
            loc_luma = region_luma_255(ref_rgb, (gx - 6, gy - 6, gx + 22, gy + 24))
            # Airy translucent white matching f051 panel 2; subtle shadow keeps it crisp on bright skin/shirts
            alpha_fg = 186 if loc_luma < 175 else 208
            alpha_sh = 88 if loc_luma < 175 else 135
            sd.text((gx + 1, gy + 1), ch, font=font, fill=(10, 14, 24, alpha_sh))
            fd.text((gx, gy), ch, font=font, fill=(248, 250, 255, alpha_fg))

    # Crisp thin white horizontal accent line near lower third (signature f051 panel 2 detail!)
    line_y = win_y0 + int(round(win_h * 0.885))
    lx0, lx1 = 290, 540
    sd.line([(lx0, line_y + 1), (lx1, line_y + 1)], fill=(8, 12, 20, 110), width=4)
    fd.line([(lx0, line_y), (lx1, line_y)], fill=(255, 255, 255, 238), width=3)

    out = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    out.alpha_composite(sh.filter(ImageFilter.GaussianBlur(radius=1.5)))
    out.alpha_composite(layer)
    return out, ok


def draw_hot_pink_word_overlay(
    ref_rgb: np.ndarray,
    win_y0: int,
    win_h: int,
    word: str,
    pink_rgb: tuple[int, int, int],
) -> tuple[Image.Image, bool]:
    """Archetype 2 (f051 panel 3): ONE punchy ultra-tall vertically stretched hot-pink condensed word."""
    text = word.strip() or "DO."
    if not contains_cjk(text):
        text = text.upper()

    target_h = int(round(win_h * 0.65))  # ~442px tall inside 680px window
    max_w = int(round(CANVAS_W * 0.56))
    stretch_y = 2.35

    ss = 2
    base_fs = max(36, int(round(target_h / stretch_y)))
    font_hi, ok = load_font(text, base_fs * ss, family="oswald")
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bb = probe.textbbox((0, 0), text, font=font_hi)
    raw_w = max(1, (bb[2] - bb[0]) // ss)
    raw_h = max(1, (bb[3] - bb[1]) // ss)

    # Compute exact output size: tall (~65% window height), width clamped cleanly to max_w
    out_h = target_h
    natural_w = int(round(raw_w * (target_h / max(1.0, raw_h * stretch_y))))
    out_w = min(max_w, max(120, natural_w))

    pad = 14
    hi_w = (bb[2] - bb[0]) + pad * 2 * ss
    hi_h = (bb[3] - bb[1]) + pad * 2 * ss
    hi = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)
    hd.text((pad * ss - bb[0], pad * ss - bb[1]), text, font=font_hi, fill=(*pink_rgb, 255))

    pad_x = int(round(pad * (out_w / max(1.0, raw_w))))
    pad_y = int(round(pad * (out_h / max(1.0, raw_h))))
    fg = hi.resize((out_w + pad_x * 2, out_h + pad_y * 2), Image.Resampling.LANCZOS)

    # Slightly off-center-left overlapping subject just like f051 panel 3 ("DO.")
    cx = int(round(CANVAS_W * 0.41))
    cy = win_y0 + win_h // 2
    dest_x = max(24, min(CANVAS_W - fg.width - 24, cx - fg.width // 2))
    dest_y = cy - fg.height // 2

    # Clean solid fill; very subtle soft shadow only if underlying area is bright
    luma = region_luma_255(ref_rgb, (dest_x, dest_y, dest_x + fg.width, dest_y + fg.height))
    out = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    if luma > 165:
        sh_hi = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
        ImageDraw.Draw(sh_hi).text((pad * ss - bb[0], pad * ss - bb[1]), text, font=font_hi, fill=(28, 6, 20, 95))
        sh = sh_hi.resize((out_w + pad_x * 2, out_h + pad_y * 2), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=4))
        out.alpha_composite(sh, dest=(dest_x, dest_y + 3))
    out.alpha_composite(fg, dest=(dest_x, dest_y))
    return out, ok


def draw_thick_segment_poly(
    dr: ImageDraw.ImageDraw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    width: float,
    fill: tuple[int, int, int, int],
) -> None:
    """Draw a crisp flat-ended geometric vector bar between p0 and p1."""
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return
    nx = -dy / length * (width * 0.5)
    ny = dx / length * (width * 0.5)
    poly = [
        (p0[0] + nx, p0[1] + ny),
        (p1[0] + nx, p1[1] + ny),
        (p1[0] - nx, p1[1] - ny),
        (p0[0] - nx, p0[1] - ny),
    ]
    dr.polygon(poly, fill=fill)


def draw_geometric_ok_overlay(win_y0: int, win_h: int, sky_rgb: tuple[int, int, int]) -> Image.Image:
    """Archetype 3 (f051 panel 4): Huge ultra-clean geometric sky-blue lowercase 'ok' (4x supersampled)."""
    ss = 4
    hi = Image.new("RGBA", (CANVAS_W * ss, CANVAS_H * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(hi)
    col = (*sky_rgb, 255)

    sw = 34.0 * ss
    # 'o': large clean slightly-oval geometric ring, bold & centered-low
    ocx = 232.0 * ss
    ocy = (win_y0 + win_h * 0.585) * ss
    orx = 114.0 * ss
    ory = 122.0 * ss
    d.ellipse([ocx - orx, ocy - ory, ocx + orx, ocy + ory], fill=col)
    irx = orx - sw
    iry = ory - sw
    # Punch crisp transparent hole in 'o'
    d.ellipse([ocx - irx, ocy - iry, ocx + irx, ocy + iry], fill=(0, 0, 0, 0))

    # 'k': tall crisp vertical stem snug beside 'o' + crisp angled diagonal arms
    kx = 374.0 * ss
    k_top = (win_y0 + win_h * 0.205) * ss
    k_bot = (win_y0 + win_h * 0.768) * ss
    d.rectangle([kx - sw * 0.5, k_top, kx + sw * 0.5, k_bot], fill=col)

    # Upper arm & lower leg meeting cleanly at stem with crisp geometric cuts
    join_x = kx + sw * 0.08
    join_y = (win_y0 + win_h * 0.565) * ss
    upper_end = (514.0 * ss, (win_y0 + win_h * 0.395) * ss)
    # Lower leg springs cleanly off the upper arm right near the stem (authentic geometric sans 'k')
    lower_start = (kx + sw * 0.72, (win_y0 + win_h * 0.525) * ss)
    lower_end = (526.0 * ss, (win_y0 + win_h * 0.768) * ss)
    draw_thick_segment_poly(d, (join_x, join_y), upper_end, sw * 0.92, col)
    draw_thick_segment_poly(d, lower_start, lower_end, sw * 0.94, col)

    return hi.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS)


def draw_polka_split_overlay(
    win_y0: int,
    win_h: int,
    split_x: int,
    caption: str,
    navy_rgb: tuple[int, int, int],
) -> tuple[Image.Image, bool]:
    """Archetype 4 (f051 panel 5): Left 33% white band + 8 large deep-navy polka dots crossing seam + micro-caption."""
    out = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    # Crisp pure-white left vertical band inside letterbox window
    ImageDraw.Draw(out).rectangle([0, win_y0, split_x, win_y0 + win_h], fill=(250, 250, 250, 255))

    # 8 large deep-navy polka dots (diameter ~72-78px, several overlapping the white/photo dividing seam!)
    ss = 4
    dots_hi = Image.new("RGBA", (CANVAS_W * ss, CANVAS_H * ss), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots_hi)
    dots = [
        (4.0, win_y0 + 82.0, 36.0),
        (118.0, win_y0 + 158.0, 38.0),
        (split_x + 0.0, win_y0 + 56.0, 39.0),
        (split_x + 2.0, win_y0 + 208.0, 39.0),
        (split_x + 22.0, win_y0 + 356.0, 39.0),
        (152.0, win_y0 + 446.0, 38.0),
        (6.0, win_y0 + 476.0, 36.0),
        (split_x + 0.0, win_y0 + 542.0, 39.0),
    ]
    for cx, cy, r in dots:
        sx, sy, sr = cx * ss, cy * ss, r * ss
        dd.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(*navy_rgb, 255))
    dots_img = dots_hi.resize((CANVAS_W, CANVAS_H), Image.Resampling.LANCZOS)

    # Clip dots cleanly to the horizontal letterbox window
    mask = Image.new("L", (CANVAS_W, CANVAS_H), 0)
    ImageDraw.Draw(mask).rectangle([0, win_y0, CANVAS_W, win_y0 + win_h], fill=255)
    clipped = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    clipped.paste(dots_img, (0, 0), mask)
    out.alpha_composite(clipped)

    # ONE tiny single-line dark-navy monospace micro-caption centered horizontally across middle of white band
    cap = caption.strip() or "quiet frame / daily log"
    fs = 15
    font, ok = load_font(cap, fs, family="mono")
    d = ImageDraw.Draw(out)
    bb = d.textbbox((0, 0), cap, font=font)
    tw = bb[2] - bb[0]
    while fs > 10 and tw > split_x - 24:
        fs -= 1
        font, ok = load_font(cap, fs, family="mono")
        bb = d.textbbox((0, 0), cap, font=font)
        tw = bb[2] - bb[0]
    th = bb[3] - bb[1]
    tx = (split_x - tw) // 2 - bb[0]
    ty = win_y0 + (win_h - th) // 2 - bb[1] - 4
    d.text((tx, ty), cap, font=font, fill=(*navy_rgb, 245))
    return out, ok


def split_cover_lines(title: str) -> list[str]:
    t = title.strip()
    if not t:
        return ["CITY", "LIGHTS", "NOW"]
    if "\n" in t:
        return [ln.strip() for ln in t.splitlines() if ln.strip()][:3]
    if contains_cjk(t):
        if len(t) <= 3:
            return [t]
        if len(t) <= 6:
            mid = math.ceil(len(t) / 2)
            return [t[:mid], t[mid:]]
        c1 = math.ceil(len(t) / 3)
        c2 = math.ceil((2 * len(t)) / 3)
        return [t[:c1], t[c1:c2], t[c2:]]
    words = [w.upper() for w in t.split() if w.strip()]
    if len(words) <= 3:
        return words
    c1 = max(1, len(words) // 3)
    c2 = max(c1 + 1, (2 * len(words)) // 3)
    return [" ".join(words[:c1]), " ".join(words[c1:c2]), " ".join(words[c2:])]


def draw_editorial_cover_overlay(
    ref_rgb: np.ndarray,
    title: str,
    sub_caption: str,
    royal_rgb: tuple[int, int, int],
) -> tuple[Image.Image, bool]:
    """Archetype 5 (f051 panel 6): Full-bleed editorial poster finale with stacked ultra-condensed royal-blue headline."""
    out = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
    lines = split_cover_lines(title)
    is_cjk = contains_cjk(title)

    # Auto-contrast protection: switch royal-blue to crisp luminous light cream/sky if top-left luminance < 85
    ul_luma = region_luma_255(ref_rgb, (34, 128, 430, 470))
    if ul_luma >= 85.0:
        fg_rgb = royal_rgb
        need_shadow = False
    else:
        fg_rgb = (238, 246, 255)
        need_shadow = True

    fs = 114 if not is_cjk else 92
    probe = ImageDraw.Draw(out)
    while fs > 48:
        f_test, _ = load_font(title, fs, family="oswald")
        max_w = max((probe.textbbox((0, 0), ln, font=f_test)[2] - probe.textbbox((0, 0), ln, font=f_test)[0]) for ln in lines)
        if max_w * 0.90 <= CANVAS_W * 0.56:
            break
        fs -= 6

    ss = 2
    font_hi, ok = load_font(title, fs * ss, family="oswald")
    cur_y = 148
    line_step = int(round(fs * (0.90 if not is_cjk else 1.06)))

    for ln in lines:
        bb = probe.textbbox((0, 0), ln, font=font_hi)
        lw_hi = max(1, bb[2] - bb[0])
        lh_hi = max(1, bb[3] - bb[1])
        pad_hi = 10 * ss
        hi = Image.new("RGBA", (lw_hi + pad_hi * 2, lh_hi + pad_hi * 2), (0, 0, 0, 0))
        ImageDraw.Draw(hi).text((pad_hi - bb[0], pad_hi - bb[1]), ln, font=font_hi, fill=(*fg_rgb, 252))
        # Ultra-condensed editorial proportion matching f051 panel 6
        out_w = max(1, int(round((lw_hi / ss + 20) * (0.88 if not is_cjk else 0.96))))
        out_h = max(1, int(round((lh_hi / ss + 20) * (1.06 if not is_cjk else 1.02))))
        fg_ln = hi.resize((out_w, out_h), Image.Resampling.LANCZOS)

        if need_shadow:
            sh_hi = Image.new("RGBA", (lw_hi + pad_hi * 2, lh_hi + pad_hi * 2), (0, 0, 0, 0))
            ImageDraw.Draw(sh_hi).text((pad_hi - bb[0], pad_hi - bb[1]), ln, font=font_hi, fill=(8, 16, 40, 185))
            sh_ln = sh_hi.resize((out_w, out_h), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=4))
            out.alpha_composite(sh_ln, dest=(44 - 8, cur_y - 8 + 3))
        out.alpha_composite(fg_ln, dest=(44 - 8, cur_y - 8))
        cur_y += line_step

    # Tiny fine monospace micro-caption on upper-right (matching f051 panel 6)
    sub = sub_caption.strip()
    if sub:
        ur_luma = region_luma_255(ref_rgb, (CANVAS_W - 280, 195, CANVAS_W - 32, 265))
        sub_rgb = (10, 26, 98) if ur_luma >= 85.0 else (238, 246, 255)
        sub_f, ok_s = load_font(sub, 17, family="mono")
        ok = ok and ok_s
        bb_s = probe.textbbox((0, 0), sub, font=sub_f)
        sw = bb_s[2] - bb_s[0]
        sx = CANVAS_W - 44 - sw - bb_s[0]
        sy = 224 - bb_s[1]
        if ur_luma < 85.0:
            ImageDraw.Draw(out).text((sx + 1, sy + 1), sub, font=sub_f, fill=(8, 16, 40, 160))
        ImageDraw.Draw(out).text((sx, sy), sub, font=sub_f, fill=(*sub_rgb, 245))

    return out, ok


def parse_text_slots(cfg: dict[str, Any]) -> dict[str, list[str]]:
    """Parse flexible `text` config (list of 5+ strings or dict) into per-slot cyclic lists."""
    slots: dict[str, list[str]] = {
        "matrix": [DEFAULT_SLOTS["matrix"]],
        "pink_word": [DEFAULT_SLOTS["pink_word"]],
        "split_caption": [DEFAULT_SLOTS["split_caption"]],
        "cover_title": [DEFAULT_SLOTS["cover_title"]],
        "cover_sub": [DEFAULT_SLOTS["cover_sub"]],
    }
    raw = cfg.get("text", cfg.get("texts", cfg.get("captions")))
    if isinstance(raw, dict):
        for k in slots:
            v = raw.get(k)
            if isinstance(v, list) and v:
                slots[k] = [str(x).strip() for x in v if str(x).strip()] or slots[k]
            elif isinstance(v, str) and v.strip():
                slots[k] = [v.strip()]
    elif isinstance(raw, list) and raw:
        cleaned = [str(x).strip() for x in raw]
        key_order = ["matrix", "pink_word", "split_caption", "cover_title", "cover_sub"]
        for i, k in enumerate(key_order):
            if i < len(cleaned) and cleaned[i]:
                slots[k] = [cleaned[i]]
        # If user passed >5 strings for multi-cycle (>6 pages), append extras to matrix/pink/split/cover cyclically
        if len(cleaned) > 5:
            extra_order = ["matrix", "pink_word", "split_caption", "cover_title", "cover_sub"]
            for j, val in enumerate(cleaned[5:]):
                if val:
                    slots[extra_order[j % len(extra_order)]].append(val)
    elif isinstance(raw, str) and raw.strip():
        slots["cover_title"] = [raw.strip()]
    return slots


def alpha_composite_full(base_rgb: np.ndarray, overlay_rgba: np.ndarray) -> np.ndarray:
    """Fast numpy alpha composite of full-frame RGBA overlay onto RGB base."""
    a = overlay_rgba[..., 3:4].astype(np.float32) / 255.0
    out = base_rgb.astype(np.float32) * (1.0 - a) + overlay_rgba[..., :3].astype(np.float32) * a
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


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


def make_qa_contact_sheet(frames: list[tuple[int, int, float, np.ndarray]], out_path: Path) -> None:
    count = len(frames)
    cols = 3
    rows = 2 if count <= 6 else 3
    max_tiles = cols * rows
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

    for idx, (page_no, f_idx, t_sec, arr) in enumerate(frames[:max_tiles]):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = pad + r * (th + label_h + pad)
        thumb = Image.fromarray(arr, mode="RGB").resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x0, y0))
        draw.rectangle([x0 - 1, y0 - 1, x0 + tw, y0 + th], outline=(62, 68, 78), width=1)
        draw.text((x0 + 4, y0 + th + 6), f"P{page_no} | f{f_idx:03d} ({t_sec:.2f}s)", font=lbl_font, fill=(224, 228, 236))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def run_render(cfg: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RenderError("FFMPEG_NOT_FOUND", "ffmpeg binary is not available.", "Install ffmpeg in the runtime environment.")

    # Resolve 1..N arbitrary count of photos and/or video clips mixed freely
    raw_items = cfg.get("photos", cfg.get("media", cfg.get("items", cfg.get("clips"))))
    item_list: list[str] = []
    if isinstance(raw_items, list):
        item_list = [str(p).strip() for p in raw_items if str(p).strip()]
    elif isinstance(cfg.get("photo"), str) and cfg["photo"].strip():
        item_list = [cfg["photo"].strip()]
    elif isinstance(cfg.get("source"), str) and cfg["source"].strip():
        item_list = [cfg["source"].strip()]
    if not item_list:
        raise RenderError(
            "MISSING_MEDIA",
            "At least one photo or video clip is required.",
            "Pass 1..N workspace-relative image/video paths in `photos` (or `media`).",
        )

    num_pages = len(item_list)
    slots = parse_text_slots(cfg)

    raw_pal = cfg.get("palette", {})
    if not isinstance(raw_pal, dict):
        raw_pal = {}
    navy = parse_hex_color(raw_pal.get("navy", "#121d42"), (18, 29, 66))
    pink = parse_hex_color(raw_pal.get("pink", "#ff2a85"), (255, 42, 133))
    sky = parse_hex_color(raw_pal.get("sky", "#4bc3ff"), (75, 195, 255))
    pearl = parse_hex_color(raw_pal.get("pearl", "#4dd2ff"), (77, 210, 255))
    royal = parse_hex_color(raw_pal.get("royal", raw_pal.get("cobalt", "#142a8c")), (20, 42, 140))

    raw_focuses = cfg.get("focus")
    user_focuses: dict[int, tuple[float, float]] = {}
    if isinstance(raw_focuses, list) and raw_focuses:
        if isinstance(raw_focuses[0], (int, float)) and len(raw_focuses) >= 2:
            user_focuses[0] = (float(raw_focuses[0]), float(raw_focuses[1]))
        else:
            for idx, item in enumerate(raw_focuses):
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    user_focuses[idx] = (float(item[0]), float(item[1]))

    raw_archs = cfg.get("archetypes")
    archetypes: list[int] = [i % NUM_ARCHETYPES for i in range(num_pages)]
    if isinstance(raw_archs, list) and raw_archs:
        archetypes = [int(raw_archs[i % len(raw_archs)]) % NUM_ARCHETYPES for i in range(num_pages)]

    # Timing: 60 frames (2.0s) per page, last 12 frames smooth quintic slide (1 page -> 90 frames / 3.0s)
    if num_pages == 1:
        frames_per_page = 90
        slide_frames = 0
        if cfg.get("duration") is not None:
            frames_per_page = max(30, int(round(float(np.clip(float(cfg["duration"]), 1.5, 15.0)) * FPS)))
    else:
        frames_per_page = DEFAULT_FRAMES_PER_PAGE
        if cfg.get("duration") is not None:
            dur = float(np.clip(float(cfg["duration"]), 2.0, 120.0))
            frames_per_page = max(20, int(round((dur * FPS) / num_pages)))
        elif cfg.get("speed") is not None:
            spd = float(np.clip(float(cfg["speed"]), 0.5, 3.0))
            frames_per_page = max(20, int(round(DEFAULT_FRAMES_PER_PAGE / spd)))
        slide_frames = max(6, min(frames_per_page // 2, int(round(frames_per_page * (DEFAULT_SLIDE_FRAMES / DEFAULT_FRAMES_PER_PAGE)))))

    total_frames = num_pages * frames_per_page
    duration_sec = total_frames / FPS
    audio_path = resolve_audio_track(cfg)

    # Build page specs (static pre-composited frames for photos; live VideoWindowReader + cached RGBA overlay for videos)
    pages_spec: list[dict[str, Any]] = []
    video_readers: list[VideoWindowReader] = []
    glyph_ok = True
    photo_count = 0
    video_count = 0
    arch_counts = {k: 0 for k in range(NUM_ARCHETYPES)}

    try:
        for p_idx, rp in enumerate(item_list):
            p = resolve_input_path(rp, f"photos[{p_idx}]")
            arch = archetypes[p_idx]
            arch_occ = arch_counts[arch]
            arch_counts[arch] += 1

            # Define exact photo/video placement window (x0, y0, w, h) per archetype matching f051.jpg
            if arch == 0:  # Full-bleed Pearl Bead Portrait
                wx, wy, ww, wh = 0, 0, CANVAS_W, CANVAS_H
                def_focus = (0.50, 0.38)
            elif arch == 1:  # Black-Letterbox Airy Micro-Type Matrix
                wx, wy, ww, wh = 0, 170, CANVAS_W, 644
                def_focus = (0.50, 0.44)
            elif arch == 2:  # Black-Letterbox Ultra-Tall Hot-Pink Condensed Word
                wx, wy, ww, wh = 0, 152, CANVAS_W, 680
                def_focus = (0.54, 0.44)
            elif arch == 3:  # Black-Letterbox Giant Sky-Blue Geometric ok
                wx, wy, ww, wh = 0, 152, CANVAS_W, 680
                def_focus = (0.54, 0.42)
            elif arch == 4:  # Black-Letterbox White Polka-Dot Split Panel (left 33% white, right 67% photo)
                split_x = 244
                wx, wy, ww, wh = split_x, 192, CANVAS_W - split_x, 600
                def_focus = (0.50, 0.42)
            else:  # Archetype 5: Full-Bleed Editorial Poster Finale
                wx, wy, ww, wh = 0, 0, CANVAS_W, CANVAS_H
                def_focus = (0.52, 0.44)

            focus = user_focuses.get(p_idx, def_focus)
            reader: VideoWindowReader | None = None
            static_base = np.zeros((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)

            if is_video_path(p):
                video_count += 1
                reader = VideoWindowReader(ffmpeg_bin, p, ww, wh, focus)
                video_readers.append(reader)
                static_base[wy : wy + wh, wx : wx + ww, :] = reader.first_frame
            else:
                photo_count += 1
                try:
                    img = ImageOps.exif_transpose(Image.open(p)).convert("RGB")
                except Exception as exc:
                    raise RenderError(
                        "PHOTO_DECODE_ERROR",
                        f"Cannot decode image '{rp}': {exc}",
                        "Provide valid JPEG/PNG/WebP images or MP4/MOV clips.",
                    )
                cropped = cover_crop(img, ww, wh, focus, zoom=1.0)
                static_base[wy : wy + wh, wx : wx + ww, :] = np.asarray(cropped, dtype=np.uint8)

            # Build the archetype's crisp RGBA overlay once
            if arch == 0:
                ov_pil = draw_pearl_streams_overlay(static_base, pearl)
                ok = True
            elif arch == 1:
                phrase = slots["matrix"][arch_occ % len(slots["matrix"])]
                ov_pil, ok = draw_micro_matrix_overlay(static_base, wy, wh, phrase)
            elif arch == 2:
                word = slots["pink_word"][arch_occ % len(slots["pink_word"])]
                ov_pil, ok = draw_hot_pink_word_overlay(static_base, wy, wh, word, pink)
            elif arch == 3:
                ov_pil = draw_geometric_ok_overlay(wy, wh, sky)
                ok = True
            elif arch == 4:
                cap = slots["split_caption"][arch_occ % len(slots["split_caption"])]
                ov_pil, ok = draw_polka_split_overlay(wy, wh, wx, cap, navy)
            else:
                title = slots["cover_title"][arch_occ % len(slots["cover_title"])]
                sub = slots["cover_sub"][arch_occ % len(slots["cover_sub"])]
                ov_pil, ok = draw_editorial_cover_overlay(static_base, title, sub, royal)

            glyph_ok = glyph_ok and ok
            ov_np = np.asarray(ov_pil, dtype=np.uint8)
            static_comp = alpha_composite_full(static_base, ov_np) if reader is None else None

            # Visibility window on timeline
            p_start = p_idx * frames_per_page
            p_end = p_start + frames_per_page - 1
            vis_start = max(0, p_start - slide_frames) if p_idx > 0 else 0
            vis_end = p_end

            pages_spec.append(
                {
                    "idx": p_idx,
                    "arch": arch,
                    "wx": wx,
                    "wy": wy,
                    "ww": ww,
                    "wh": wh,
                    "reader": reader,
                    "overlay_np": ov_np,
                    "static_comp": static_comp,
                    "vis_start": vis_start,
                    "vis_end": vis_end,
                    "cached_f": -1,
                    "cached_frame": None,
                }
            )

        def get_page_frame(p_idx: int, f_idx: int) -> np.ndarray:
            spec = pages_spec[p_idx]
            if spec["reader"] is None:
                return spec["static_comp"]
            if spec["cached_f"] == f_idx and spec["cached_frame"] is not None:
                return spec["cached_frame"]
            base = np.zeros((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)
            vid_rgb = spec["reader"].next_frame()
            wy, wx, wh, ww = spec["wy"], spec["wx"], spec["wh"], spec["ww"]
            base[wy : wy + wh, wx : wx + ww, :] = vid_rgb
            comp = alpha_composite_full(base, spec["overlay_np"])
            spec["cached_f"] = f_idx
            spec["cached_frame"] = comp
            return comp

        # Subtle vertical seam shadow during quintic horizontal page slide
        seam_w = 20
        seam_grad = np.linspace(0.62, 1.0, seam_w, dtype=np.float32)[None, :, None]

        # Select calm center frame of each page (up to 9 evenly sampled pages) for QA sheet
        if num_pages <= 9:
            qa_page_indices = list(range(num_pages))
        else:
            qa_page_indices = np.linspace(0, num_pages - 1, 9).round().astype(int).tolist()
        qa_targets: dict[int, int] = {}
        for p_i in qa_page_indices:
            center_f = p_i * frames_per_page + max(1, (frames_per_page - slide_frames) // 2)
            qa_targets[center_f] = p_i + 1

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

        qa_frames: list[tuple[int, int, float, np.ndarray]] = []
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
        assert proc.stdin is not None
        try:
            for f_idx in range(total_frames):
                # Close readers that are strictly past their visible window
                for spec in pages_spec:
                    if spec["reader"] is not None and f_idx > spec["vis_end"]:
                        spec["reader"].close()

                page_idx = min(num_pages - 1, f_idx // frames_per_page)
                local_f = f_idx - page_idx * frames_per_page
                slide_start = frames_per_page - slide_frames

                if num_pages > 1 and page_idx < num_pages - 1 and local_f >= slide_start:
                    u = (local_f - slide_start + 1) / float(slide_frames)
                    shift = max(0, min(CANVAS_W, int(round(CANVAS_W * quintic_ease(u)))))
                    cur_img = get_page_frame(page_idx, f_idx)
                    nxt_img = get_page_frame(page_idx + 1, f_idx)
                    if shift == 0:
                        frame = cur_img
                    elif shift == CANVAS_W:
                        frame = nxt_img
                    else:
                        frame = np.empty((CANVAS_H, CANVAS_W, 3), dtype=np.uint8)
                        rem = CANVAS_W - shift
                        frame[:, :rem, :] = cur_img[:, shift:, :]
                        frame[:, rem:, :] = nxt_img[:, :shift, :]
                        sw = min(seam_w, shift)
                        if sw > 0:
                            seg = frame[:, rem : rem + sw, :].astype(np.float32) * seam_grad[:, :sw, :]
                            frame[:, rem : rem + sw, :] = np.clip(seg, 0.0, 255.0).astype(np.uint8)
                else:
                    frame = get_page_frame(page_idx, f_idx)

                proc.stdin.write(np.ascontiguousarray(frame).tobytes())
                if f_idx in qa_targets:
                    qa_frames.append((qa_targets[f_idx], f_idx, f_idx / FPS, frame.copy()))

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
    finally:
        for vr in video_readers:
            vr.close()

    qa_frames.sort(key=lambda item: item[1])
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
            "input_count": num_pages,
            "photo_count": photo_count,
            "video_count": video_count,
            "pages": num_pages,
            "archetypes": archetypes,
            "frames_per_page": frames_per_page,
            "slide_frames": slide_frames,
        },
        "checks": {
            "glyph_coverage": "ok" if glyph_ok else "partial",
            "external_network_urls": 0,
        },
        "visual_review": "not_performed",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Polka-Dot Selfie Zine (b5-f051) offline renderer.")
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
