import os
import argparse
import json
import struct
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

HDR_END = 0x0020B4
PREV_REL_OFF = 0x000000
BG_REL_OFF = 0x026494
DIGIT_DESC_W_OFF = 0x00C2
DIGIT_TABLE_OFF = 0x00D0
MIN_DESC_OFF = 0x014A
HOUR_DESC_OFF = 0x0162

PREV_W, PREV_H = 280, 280
BG_W, BG_H = 466, 466
CENTER_X, CENTER_Y = 233, 233
DIGIT_W, DIGIT_H = 20, 44
DIGIT_PIX_BYTES = DIGIT_W * DIGIT_H * 2

DEFAULT_FONTS = [
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\consolab.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    r"C:\Windows\Fonts\impact.ttf",
]

DEFAULT_CONFIG = {
    "template": "watchface_dump.bin",
    "output": "custom_built_wf.bin",
    "preview_dir": "wf_assets/build_preview",
    "background": {
        "mode": "demo_gradient",
        "image": "my_photo.jpg",
        "circular_preview": True,
        "hands_on_preview": False,
    },
    "hands": {
        "allow_resize": False,
        "minute": {"mode": "demo", "image": None, "pivot": None},
        "hour": {"mode": "demo", "image": None, "pivot": None},
    },
    "digits": {
        "mode": "demo",
        "dir": "wf_assets/digits_orig",
        "font": None,
        "size": 38,
        "color": "#FFFFFF",
        "bg": "#000000",
        "stroke_color": None,
        "stroke_width": 0,
        "accent_bar": None,
    },
    "upload": {
        "script": "upload_wf.py",
        "addr": "",
        "f5_hi": "0x0511",
        "f6": "0xA001",
        "delay": 0.005,
    },
}


def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc


def to_rgb565_le(img: Image.Image) -> bytes:
    raw = img.convert("RGB").tobytes()
    out = bytearray((len(raw) // 3) * 2)
    j = 0
    for i in range(0, len(raw), 3):
        px = ((raw[i] & 0xF8) << 8) | ((raw[i + 1] & 0xFC) << 3) | (raw[i + 2] >> 3)
        out[j] = px & 0xFF
        out[j + 1] = px >> 8
        j += 2
    return bytes(out)


def rgb565_le_to_image(buf: bytes, w: int, h: int) -> Image.Image:
    out = bytearray((len(buf) // 2) * 3)
    j = 0
    for (p,) in struct.iter_unpack("<H", buf):
        out[j] = ((p >> 11) & 0x1F) * 255 // 31
        out[j + 1] = ((p >> 5) & 0x3F) * 255 // 63
        out[j + 2] = (p & 0x1F) * 255 // 31
        j += 3
    return Image.frombytes("RGB", (w, h), bytes(out))


def parse_color(val, field: str, allow_none: bool = False):
    if val is None:
        if allow_none:
            return None
        raise SystemExit(f"Missing color value for {field}")
    if isinstance(val, list) and len(val) == 3:
        rgb = tuple(int(c) for c in val)
        if not all(0 <= c <= 255 for c in rgb):
            raise SystemExit(f"RGB channel out of range (0-255) for {field}: {val!r}")
        return rgb
    if isinstance(val, str):
        s = val.strip().lstrip("#")
        if len(s) != 6:
            raise SystemExit(f"Use 6-digit hex color like #00DCFF for {field} (got {val!r})")
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    raise SystemExit(f"Invalid color for {field}: {val!r}")


def parse_pivot(val, field: str):
    if val is None:
        return None
    if isinstance(val, list) and len(val) == 2:
        return int(val[0]), int(val[1])
    if isinstance(val, str):
        parts = [p.strip() for p in val.split(",")]
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    raise SystemExit(f"Invalid pivot for {field}; use [x, y] or null (got {val!r})")


def parse_int(val, field: str) -> int:
    if isinstance(val, bool):
        raise SystemExit(f"Invalid integer for {field}: {val!r}")
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        return int(val.strip(), 0)
    raise SystemExit(f"Invalid integer for {field}: {val!r}")


def resolve_path(cfg_dir: Path, raw) -> Path | None:
    if not raw:
        return None
    p = Path(str(raw))
    return p if p.is_absolute() else (cfg_dir / p)


def verify_rgb565_slot(buf: bytes, rel_off: int, exp_w: int, exp_h: int, label: str) -> int:
    sub_off = HDR_END + rel_off
    exp_bytes = exp_w * exp_h * 2
    if sub_off + 20 + exp_bytes > len(buf):
        raise SystemExit(f"{label}: template too short for slot at 0x{sub_off:06x}")
    word0, px_len, data_rel, _z, _word4 = struct.unpack_from("<5I", buf, sub_off)
    w = (word0 >> 10) & 0x7FF
    h = (word0 >> 21) & 0x7FF
    cf = word0 & 0x1F
    if (w, h, px_len, cf) != (exp_w, exp_h, exp_bytes, 0x15):
        raise SystemExit(
            f"Unexpected {label} header @0x{sub_off:06x}: "
            f"{w}x{h}, len={px_len}, cf=0x{cf:x}"
        )
    px_off = HDR_END + data_rel
    if px_off != sub_off + 20:
        raise SystemExit(f"{label} offset mismatch: 0x{px_off:06x} != 0x{sub_off + 20:06x}")
    return px_off


def read_digit_slots(buf: bytes) -> list[int]:
    offsets = struct.unpack_from("<10I", buf, DIGIT_TABLE_OFF)
    return [verify_rgb565_slot(buf, rel, DIGIT_W, DIGIT_H, f"digit_{d}") for d, rel in enumerate(offsets)]


def read_hand(buf: bytes, desc_off: int) -> dict:
    x, y, _z0, rel, h, w, _z1, deg, px, py = struct.unpack_from("<HHHIHHHHHH", buf, desc_off)
    start = HDR_END + rel + 20
    raw = bytes(buf[start:start + (w * h * 4)])
    if len(raw) != w * h * 4:
        raise SystemExit(f"Hand descriptor @0x{desc_off:04x} exceeds template length")
    return {
        "x": x, "y": y, "rel": rel, "w": w, "h": h,
        "deg": deg, "px": px, "py": py,
        "img": Image.frombytes("RGBA", (w, h), raw),
    }


def make_demo_background() -> Image.Image:
    img = Image.new("RGB", (BG_W, BG_H))
    px = img.load()
    for y in range(BG_H):
        for x in range(BG_W):
            px[x, y] = (int(x * 255 / (BG_W - 1)), 40, int(y * 255 / (BG_H - 1)))
    ImageDraw.Draw(img).ellipse((8, 8, BG_W - 8, BG_H - 8), outline=(255, 255, 255), width=6)
    return img


def make_demo_hands() -> tuple[Image.Image, Image.Image]:
    min_img = Image.new("RGBA", (12, 232), (0, 0, 0, 0))
    d = ImageDraw.Draw(min_img)
    d.polygon([(6, 4), (9, 32), (8, 224), (4, 224), (3, 32)], fill=(0, 220, 255, 255))
    d.line([(6, 20), (6, 190)], fill=(255, 255, 255, 255), width=2)
    d.ellipse((1, 195, 11, 205), fill=(255, 255, 255, 255))
    d.ellipse((4, 198, 8, 202), fill=(0, 170, 220, 255))

    hour_img = Image.new("RGBA", (28, 112), (0, 0, 0, 0))
    d = ImageDraw.Draw(hour_img)
    d.polygon([(14, 4), (20, 28), (18, 105), (10, 105), (8, 28)], fill=(255, 165, 0, 255))
    d.line([(14, 18), (14, 72)], fill=(255, 255, 255, 255), width=2)
    d.ellipse((7, 76, 21, 90), fill=(255, 255, 255, 255))
    d.ellipse((11, 80, 17, 86), fill=(255, 120, 0, 255))
    return min_img, hour_img


def pick_font_path(cfg_dir: Path, raw_font) -> str | None:
    if raw_font:
        p = Path(str(raw_font))
        if not p.is_absolute():
            candidate = cfg_dir / p
            p = candidate if candidate.exists() else p
        if not p.exists():
            raise SystemExit(f"Font file not found: {p}")
        return str(p)
    for fp in DEFAULT_FONTS:
        if Path(fp).exists():
            return fp
    return None


def render_font_digits(
    font_path: str | None,
    target_size: int,
    fg: tuple[int, int, int],
    bg: tuple[int, int, int],
    stroke_color: tuple[int, int, int] | None,
    stroke_width: int,
    accent_bar: tuple[int, int, int] | None,
) -> list[Image.Image]:
    probe = ImageDraw.Draw(Image.new("RGB", (DIGIT_W, DIGIT_H)))
    sw = stroke_width if (stroke_color and stroke_width > 0) else 0
    max_w = DIGIT_W - 2
    max_h = DIGIT_H - (6 if accent_bar else 4)

    size = max(8, int(target_size))
    if font_path:
        while size >= 8:
            font = ImageFont.truetype(font_path, size)
            fits = True
            for d in range(10):
                b = probe.textbbox((0, 0), str(d), font=font, stroke_width=sw)
                if (b[2] - b[0]) > max_w or (b[3] - b[1]) > max_h:
                    fits = False
                    break
            if fits:
                break
            size -= 1
        print(f"  digits font: {font_path} (fitted size={size}px)")
    else:
        font = ImageFont.load_default()
        print("  digits font: Pillow default bitmap (no TTF found)")

    usable_h = DIGIT_H - (4 if accent_bar else 0)
    digits = []
    for d in range(10):
        im = Image.new("RGB", (DIGIT_W, DIGIT_H), bg)
        draw = ImageDraw.Draw(im)
        ch = str(d)
        b = draw.textbbox((0, 0), ch, font=font, stroke_width=sw)
        tw, th = b[2] - b[0], b[3] - b[1]
        tx = round((DIGIT_W - tw) / 2 - b[0])
        ty = round((usable_h - th) / 2 - b[1])
        if sw > 0:
            draw.text((tx, ty), ch, font=font, fill=fg, stroke_width=sw, stroke_fill=stroke_color)
        else:
            draw.text((tx, ty), ch, font=font, fill=fg)
        if accent_bar:
            draw.rectangle((3, DIGIT_H - 3, DIGIT_W - 4, DIGIT_H - 2), fill=accent_bar)
        digits.append(im)
    return digits


def load_dir_digits(folder: Path, bg: tuple[int, int, int]) -> list[Image.Image]:
    if not folder.exists():
        raise SystemExit(f"Digit folder not found: {folder}")
    digits = []
    for d in range(10):
        p = folder / f"{d}.png"
        if not p.exists():
            raise SystemExit(f"Missing digit sprite: {p}")
        src = Image.open(p).convert("RGBA")
        if src.size != (DIGIT_W, DIGIT_H):
            raise SystemExit(f"{p} is {src.size}, expected ({DIGIT_W}, {DIGIT_H})")
        canvas = Image.new("RGBA", (DIGIT_W, DIGIT_H), (*bg, 255))
        digits.append(Image.alpha_composite(canvas, src).convert("RGB"))
    return digits


def make_digit_sheet(digits: list[Image.Image]) -> Image.Image:
    pad = 4
    sheet = Image.new("RGB", (10 * (DIGIT_W + pad) + pad, DIGIT_H + 2 * pad), (42, 42, 42))
    for i, im in enumerate(digits):
        sheet.paste(im.convert("RGB"), (pad + i * (DIGIT_W + pad), pad))
    return sheet


def check_hand_bounds(label: str, w: int, h: int, px: int, py: int) -> tuple[int, int]:
    x, y = CENTER_X - px, CENTER_Y - py
    if not (0 < w < 2048 and 0 < h < 2048):
        raise SystemExit(f"{label}: width/height must be between 1 and 2047 (got {w}x{h})")
    if not (0 <= px < w and 0 <= py < h):
        raise SystemExit(f"{label}: pivot ({px},{py}) must lie inside {w}x{h}")
    if not (0 <= x < BG_W and 0 <= y < BG_H):
        raise SystemExit(f"{label}: top-left ({x},{y}) falls outside {BG_W}x{BG_H} dial; adjust pivot")
    return x, y


def resolve_pivot(info: dict, img: Image.Image, explicit, label: str) -> tuple[int, int]:
    if explicit is not None:
        return explicit
    if img.size == (info["w"], info["h"]):
        return info["px"], info["py"]
    px = img.width // 2
    py = min(img.height - 1, max(0, round(info["py"] * img.height / info["h"])))
    print(f"  auto-estimated {label} pivot=({px},{py}) — override in wf_config.json if off-center")
    return px, py


def make_circular_preview(src_rgb: Image.Image, mask_circle: bool) -> Image.Image:
    prev = ImageOps.fit(src_rgb.convert("RGB"), (PREV_W, PREV_H), method=Image.Resampling.LANCZOS)
    if not mask_circle:
        return prev
    mask = Image.new("L", (PREV_W, PREV_H), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, PREV_W - 1, PREV_H - 1), fill=255)
    out = Image.new("RGB", (PREV_W, PREV_H), (0, 0, 0))
    out.paste(prev, (0, 0), mask)
    return out


def overlay_hand(base: Image.Image, hand: Image.Image, px: int, py: int, angle_cw_deg: float) -> Image.Image:
    layer = Image.new("RGBA", (BG_W, BG_H), (0, 0, 0, 0))
    layer.paste(hand, (CENTER_X - px, CENTER_Y - py))
    rotated = layer.rotate(-angle_cw_deg, resample=Image.Resampling.BICUBIC, center=(CENTER_X, CENTER_Y))
    return Image.alpha_composite(base, rotated)


def make_composite(
    wf: bytes,
    bg_img: Image.Image,
    digits: list[Image.Image],
    min_img: Image.Image,
    min_px: int,
    min_py: int,
    hour_img: Image.Image,
    hour_px: int,
    hour_py: int,
) -> tuple[Image.Image, Image.Image]:
    raw_comp = bg_img.convert("RGBA")
    dw, _dh, dx, dy = struct.unpack_from("<4H", wf, DIGIT_DESC_W_OFF)
    raw_comp.paste(digits[1].convert("RGBA"), (dx, dy))
    raw_comp.paste(digits[9].convert("RGBA"), (dx + max(DIGIT_W, dw - DIGIT_W), dy))
    # Classic 10:10 analog pose (hour=305 deg CW, minute=60 deg CW)
    raw_comp = overlay_hand(raw_comp, hour_img, hour_px, hour_py, 305.0)
    raw_comp = overlay_hand(raw_comp, min_img, min_px, min_py, 60.0)

    bezel = Image.new("RGBA", (BG_W, BG_H), (18, 18, 18, 255))
    mask = Image.new("L", (BG_W, BG_H), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, BG_W - 1, BG_H - 1), fill=255)
    bezeled = Image.composite(raw_comp, bezel, mask)
    return raw_comp.convert("RGB"), bezeled


def run_upload(upload_cfg: dict, cfg_dir: Path, out_bin: Path) -> None:
    script = resolve_path(cfg_dir, upload_cfg.get("script", "upload_wf.py"))
    if not script or not script.exists():
        raise SystemExit(f"Uploader script not found: {script}")
    addr = str(upload_cfg.get("addr") or os.environ.get("WATCH_MAC", "")).strip()
    if not addr or "XX" in addr.upper():
        raise SystemExit("Set upload.addr in config or set the WATCH_MAC environment variable (e.g. AA:BB:CC:DD:EE:FF).")
    f5_hi = parse_int(upload_cfg.get("f5_hi", "0x0511"), "upload.f5_hi")
    f6 = parse_int(upload_cfg.get("f6", "0xA001"), "upload.f6")
    delay = float(upload_cfg.get("delay", 0.005))
    cmd = [
        sys.executable, str(script),
        "--addr", addr,
        "--send", str(out_bin),
        "--f5-hi", hex(f5_hi),
        "--f6", hex(f6),
        "--delay", str(delay),
    ]
    print(f"\nUploading via: {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Unified boAt Lunar Connect Ace watch face builder")
    ap.add_argument("--config", type=Path, default=Path("wf_config.json"), help="Path to JSON config file")
    ap.add_argument("--init-config", action="store_true", help="Write starter wf_config.json and exit")
    ap.add_argument("--force", action="store_true", help="Allow --init-config to overwrite existing file")
    ap.add_argument("--out", type=Path, help="Override output .bin path from config")
    ap.add_argument("--no-preview", action="store_true", help="Skip saving preview PNGs")
    ap.add_argument("--upload", action="store_true", help="Upload built .bin using upload_wf.py")
    args = ap.parse_args()

    if args.init_config:
        if args.config.exists() and not args.force:
            raise SystemExit(f"{args.config} already exists (pass --force to overwrite).")
        args.config.parent.mkdir(parents=True, exist_ok=True)
        args.config.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote starter config to {args.config.resolve()}")
        return

    cfg_path = args.config.resolve()
    if not cfg_path.exists():
        raise SystemExit(f"Config not found: {cfg_path}\nRun: python build_wf.py --init-config")
    cfg_dir = cfg_path.parent
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    template_path = resolve_path(cfg_dir, cfg.get("template", "watchface_dump.bin"))
    if not template_path or not template_path.exists():
        raise SystemExit(f"Template .bin not found: {template_path}")
    out_path = args.out.resolve() if args.out else resolve_path(cfg_dir, cfg.get("output", "custom_built_wf.bin"))
    preview_dir = resolve_path(cfg_dir, cfg.get("preview_dir", "wf_assets/build_preview"))

    template_bytes = template_path.read_bytes()
    orig_size = len(template_bytes)
    wf = bytearray(template_bytes)

    prev_off = verify_rgb565_slot(wf, PREV_REL_OFF, PREV_W, PREV_H, "preview")
    bg_off = verify_rgb565_slot(wf, BG_REL_OFF, BG_W, BG_H, "background")
    digit_offsets = read_digit_slots(wf)
    min_info = read_hand(wf, MIN_DESC_OFF)
    hour_info = read_hand(wf, HOUR_DESC_OFF)
    exp_hour_start = HDR_END + min_info["rel"] + 20 + min_info["w"] * min_info["h"] * 4
    if exp_hour_start != HDR_END + hour_info["rel"]:
        raise SystemExit(
            f"Unexpected hand layout: minute ends at 0x{exp_hour_start:06x}, "
            f"hour starts at 0x{HDR_END + hour_info['rel']:06x}"
        )

    print(f"Config:   {cfg_path}")
    print(f"Template: {template_path} ({orig_size} bytes)")

    # --- Background ---
    bg_cfg = cfg.get("background", {})
    bg_mode = str(bg_cfg.get("mode", "keep")).lower()
    if bg_mode == "keep":
        bg_img = rgb565_le_to_image(bytes(wf[bg_off:bg_off + BG_W * BG_H * 2]), BG_W, BG_H)
        print("  background: kept from template")
    elif bg_mode == "demo_gradient":
        bg_img = make_demo_background()
        print("  background: generated demo gradient")
    elif bg_mode == "image":
        img_path = resolve_path(cfg_dir, bg_cfg.get("image"))
        if not img_path or not img_path.exists():
            raise SystemExit(f"Background image not found: {img_path}")
        bg_img = ImageOps.fit(Image.open(img_path).convert("RGB"), (BG_W, BG_H), method=Image.Resampling.LANCZOS)
        print(f"  background: {img_path.name} -> {BG_W}x{BG_H}")
    else:
        raise SystemExit(f"Invalid background.mode {bg_mode!r} (use keep, demo_gradient, or image)")

    # --- Digits ---
    d_cfg = cfg.get("digits", {})
    d_mode = str(d_cfg.get("mode", "keep")).lower()
    d_bg = parse_color(d_cfg.get("bg", "#000000"), "digits.bg")
    if d_mode == "keep":
        digits = [rgb565_le_to_image(bytes(wf[off:off + DIGIT_PIX_BYTES]), DIGIT_W, DIGIT_H) for off in digit_offsets]
        print("  digits: kept from template")
    elif d_mode == "demo":
        digits = render_font_digits(
            pick_font_path(cfg_dir, d_cfg.get("font")),
            int(d_cfg.get("size", 38)),
            fg=(0, 220, 255),
            bg=d_bg,
            stroke_color=(0, 90, 120),
            stroke_width=1,
            accent_bar=(255, 165, 0),
        )
    elif d_mode == "font":
        digits = render_font_digits(
            pick_font_path(cfg_dir, d_cfg.get("font")),
            int(d_cfg.get("size", 38)),
            fg=parse_color(d_cfg.get("color", "#FFFFFF"), "digits.color"),
            bg=d_bg,
            stroke_color=parse_color(d_cfg.get("stroke_color"), "digits.stroke_color", allow_none=True),
            stroke_width=int(d_cfg.get("stroke_width", 0)),
            accent_bar=parse_color(d_cfg.get("accent_bar"), "digits.accent_bar", allow_none=True),
        )
    elif d_mode == "dir":
        d_dir = resolve_path(cfg_dir, d_cfg.get("dir"))
        if not d_dir:
            raise SystemExit("digits.dir is required when digits.mode is 'dir'")
        digits = load_dir_digits(d_dir, d_bg)
        print(f"  digits: loaded 0.png..9.png from {d_dir}")
    else:
        raise SystemExit(f"Invalid digits.mode {d_mode!r} (use keep, demo, font, or dir)")

    # --- Analog Hands ---
    h_cfg = cfg.get("hands", {})
    allow_resize = bool(h_cfg.get("allow_resize", False))
    demo_min, demo_hour = make_demo_hands()

    def build_hand(slot_name: str, info: dict, demo_img: Image.Image):
        scfg = h_cfg.get(slot_name, {})
        mode = str(scfg.get("mode", "keep")).lower()
        if mode == "keep":
            img = info["img"]
            src_label = "kept"
        elif mode == "demo":
            img = demo_img
            src_label = "demo"
        elif mode == "image":
            hp = resolve_path(cfg_dir, scfg.get("image"))
            if not hp or not hp.exists():
                raise SystemExit(f"{slot_name} hand image not found: {hp}")
            img = Image.open(hp).convert("RGBA")
            src_label = hp.name
        else:
            raise SystemExit(f"Invalid hands.{slot_name}.mode {mode!r} (use keep, demo, or image)")

        if not allow_resize and img.size != (info["w"], info["h"]):
            raise SystemExit(
                f"{slot_name} hand is {img.size}, expected {(info['w'], info['h'])}. "
                "Match that size or set hands.allow_resize to true."
            )
        explicit_pivot = parse_pivot(scfg.get("pivot"), f"hands.{slot_name}.pivot")
        px, py = resolve_pivot(info, img, explicit_pivot, slot_name)
        x, y = check_hand_bounds(slot_name, img.width, img.height, px, py)
        return mode, img, px, py, x, y, src_label

    min_mode, min_img, min_px, min_py, min_x, min_y, min_lbl = build_hand("minute", min_info, demo_min)
    hour_mode, hour_img, hour_px, hour_py, hour_x, hour_y, hour_lbl = build_hand("hour", hour_info, demo_hour)

    # --- Preview & Composite ---
    comp_raw, comp_bezel = make_composite(wf, bg_img, digits, min_img, min_px, min_py, hour_img, hour_px, hour_py)
    hands_on_prev = bool(bg_cfg.get("hands_on_preview", False))
    circle_prev = bool(bg_cfg.get("circular_preview", True))
    if bg_mode == "keep" and not hands_on_prev:
        prev_img = rgb565_le_to_image(bytes(wf[prev_off:prev_off + PREV_W * PREV_H * 2]), PREV_W, PREV_H)
    else:
        prev_src = comp_raw if hands_on_prev else bg_img
        prev_img = make_circular_preview(prev_src, circle_prev)

    # --- Write Binary Slots ---
    if bg_mode != "keep":
        bg_px = to_rgb565_le(bg_img)
        assert len(bg_px) == BG_W * BG_H * 2
        wf[bg_off:bg_off + len(bg_px)] = bg_px

    if bg_mode != "keep" or hands_on_prev:
        prev_px = to_rgb565_le(prev_img)
        assert len(prev_px) == PREV_W * PREV_H * 2
        wf[prev_off:prev_off + len(prev_px)] = prev_px

    if d_mode != "keep":
        for off, im in zip(digit_offsets, digits):
            raw = to_rgb565_le(im)
            assert len(raw) == DIGIT_PIX_BYTES
            wf[off:off + DIGIT_PIX_BYTES] = raw

    if min_mode != "keep" or hour_mode != "keep":
        del wf[HDR_END + min_info["rel"]:]

        def append_hand(desc_off: int, label: str, img: Image.Image, px: int, py: int, x: int, y: int, deg: int):
            w, h = img.size
            rel = len(wf) - HDR_END
            raw = img.tobytes()
            hdr = struct.pack(
                "<5I",
                (h << 21) | (w << 10) | 0x04,
                len(raw),
                rel + 20,
                0,
                (h << 21) | (w << 10) | 0x08,
            )
            wf.extend(hdr)
            wf.extend(raw)
            struct.pack_into("<HHHIHHHHHH", wf, desc_off, x, y, 0, rel, h, w, 0, deg, px, py)
            print(f"  hand {label:<6} {w}x{h} pivot=({px},{py}) pos=({x},{y}) rel=0x{rel:06x}")

        append_hand(MIN_DESC_OFF, "minute", min_img, min_px, min_py, min_x, min_y, min_info["deg"])
        append_hand(HOUR_DESC_OFF, "hour", hour_img, hour_px, hour_py, hour_x, hour_y, hour_info["deg"])
    else:
        print(f"  hands: kept from template ({min_lbl}/{hour_lbl})")

    if not allow_resize and len(wf) != orig_size:
        raise SystemExit(f"Size changed unexpectedly: {len(wf)} != {orig_size}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(wf)
    crc = crc16_ccitt(wf)
    delta = len(wf) - orig_size
    size_note = "exact template size" if delta == 0 else f"delta {delta:+d} bytes vs template — test carefully"
    print(f"Output:   {out_path} ({len(wf)} bytes, {size_note}) | crc16_ccitt=0x{crc:04x}")

    if not args.no_preview and preview_dir:
        preview_dir.mkdir(parents=True, exist_ok=True)
        prev_img.save(preview_dir / "preview_280x280.png")
        bg_img.save(preview_dir / "bg_466x466.png")
        make_digit_sheet(digits).save(preview_dir / "digits_sheet.png")
        min_img.save(preview_dir / "hand_min.png")
        hour_img.save(preview_dir / "hand_hour.png")
        comp_bezel.save(preview_dir / "composite_preview.png")
        print(f"Previews: {preview_dir}")

    if args.upload:
        run_upload(cfg.get("upload", {}), cfg_dir, out_path)


if __name__ == "__main__":
    main()