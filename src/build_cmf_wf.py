import argparse
import math
import struct
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

HDR_END = 0x0020B4
PREV_W, PREV_H = 280, 280
BG_W, BG_H = 466, 466
CX, CY = 233, 233

# CMF Watch Pro 2 palette
COL_BG = (0, 0, 0)
COL_PURPLE = (132, 114, 255)     # #8472FF (hours, active weekday/underline, translucent bubble)
COL_BUBBLE_DARK = (14, 12, 34)   # #0E0C22 (dark digits inside bubble)
COL_WHITE = (244, 245, 248)      # #F4F5F8 (minute tens + bottom date + optional white bubble text)
COL_GRAY_MIN = (176, 182, 194)   # #B0B6C2 (minute ones cool silver)
COL_GRAY_DAY = (146, 152, 164)   # #9298A4 (inactive curved weekday labels)

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
DAY_LAYOUT = [
    ("MONDAY", -94.0),
    ("TUESDAY", -63.0),
    ("WEDNESDAY", -32.0),
    ("THURSDAY", 0.0),
    ("FRIDAY", 32.0),
    ("SATURDAY", 63.0),
    ("SUNDAY", 94.0),
]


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


def find_font_file(folder: Path, explicit: Path | None, keywords: tuple[str, ...], label: str) -> Path:
    if explicit is not None:
        p = explicit if explicit.is_absolute() else (folder / explicit)
        if not p.exists():
            raise SystemExit(f"{label} not found: {p}")
        return p
    exts = {".ttf", ".otf", ".ttc"}
    for kw in keywords:
        matches = sorted(
            p for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in exts and kw in p.stem.lower()
        )
        if matches:
            return matches[0]
    found = ", ".join(p.name for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in exts)
    raise SystemExit(
        f"Could not auto-detect {label} in {folder} (looked for {keywords}).\n"
        f"Font files found: {found or '(none)'}\nPass the exact file with --time-font or --font."
    )


def parse_size(text: str) -> tuple[int, int]:
    parts = text.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("Use WxH format, e.g. 98x86")
    w, h = int(parts[0]), int(parts[1])
    if not (24 <= w <= 160 and 24 <= h <= 160):
        raise argparse.ArgumentTypeError("Digit size must be between 24x24 and 160x160")
    return w, h


def even_bounds(x0: int, y0: int, x1: int, y1: int, lim_w: int, lim_h: int) -> tuple[int, int, int, int]:
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(lim_w, x1), min(lim_h, y1)
    if (x1 - x0) % 2:
        if x1 < lim_w:
            x1 += 1
        elif x0 > 0:
            x0 -= 1
    if (y1 - y0) % 2:
        if y1 < lim_h:
            y1 += 1
        elif y0 > 0:
            y0 -= 1
    return x0, y0, x1, y1


def tight_crop_even(img: Image.Image) -> tuple[int, int, Image.Image]:
    bbox = img.getbbox()
    if not bbox:
        return 0, 0, Image.new("RGBA", (2, 2), (0, 0, 0, 0))
    x0, y0, x1, y1 = even_bounds(bbox[0], bbox[1], bbox[2], bbox[3], img.width, img.height)
    return x0, y0, img.crop((x0, y0, x1, y1))


def crop_groups_shared_y(*groups: list[Image.Image]) -> list[list[Image.Image]]:
    """Tight-crops each sprite group horizontally while sharing one vertical baseline band."""
    all_imgs = [im for g in groups for im in g]
    h = all_imgs[0].height
    bboxes = [im.getbbox() for im in all_imgs if im.getbbox()]
    if not bboxes:
        return list(groups)
    uy0 = max(0, min(b[1] for b in bboxes) - 1)
    uy1 = min(h, max(b[3] for b in bboxes) + 1)
    _, uy0, _, uy1 = even_bounds(0, uy0, 2, uy1, 2, h)

    out = []
    for g in groups:
        w = g[0].width
        gb = [im.getbbox() for im in g if im.getbbox()]
        if not gb:
            out.append(g)
            continue
        gx0 = max(0, min(b[0] for b in gb) - 1)
        gx1 = min(w, max(b[2] for b in gb) + 1)
        gx0, _, gx1, _ = even_bounds(gx0, 0, gx1, 2, w, 2)
        out.append([im.crop((gx0, uy0, gx1, uy1)) for im in g])
    return out


def measure_time_font(font_path: Path, ref_size: int) -> tuple[list[Image.Image], int, int]:
    render_px = ref_size * 3
    canvas_s = ref_size * 8
    font = ImageFont.truetype(str(font_path), render_px)
    crops = []
    max_cw, max_ch = 1, 1
    for d in range(10):
        m = Image.new("L", (canvas_s, canvas_s), 0)
        ImageDraw.Draw(m).text((canvas_s // 2, canvas_s // 2), str(d), font=font, fill=255, anchor="mm")
        bbox = m.getbbox()
        if not bbox:
            raise SystemExit(f"Font {font_path.name} rendered empty glyph for digit {d}")
        c = m.crop(bbox)
        max_cw = max(max_cw, c.width)
        max_ch = max(max_ch, c.height)
        crops.append(c)
    return crops, max_cw, max_ch


def build_tight_digit_set(
    crops: list[Image.Image],
    max_cw: int,
    max_ch: int,
    target_w: int,
    target_h: int,
    color: tuple[int, int, int],
    fit_mode: str = "soft",
) -> tuple[list[Image.Image], int, int]:
    """Scales 0-9 uniformly and trims unused transparent border to even DMA-safe dimensions."""
    base_x = target_w / max_cw
    base_y = target_h / max_ch
    if fit_mode == "keep":
        sx = sy = min(base_x, base_y)
    elif fit_mode == "stretch":
        sx, sy = base_x, base_y
    else:
        sx = min(base_x, base_y * 1.25)
        sy = min(base_y, base_x * 1.25)

    scaled = []
    used_w, used_h = 2, 2
    for c in crops:
        nw = max(1, min(target_w, int(round(c.width * sx))))
        nh = max(1, min(target_h, int(round(c.height * sy))))
        used_w = max(used_w, nw)
        used_h = max(used_h, nh)
        scaled.append(c.resize((nw, nh), Image.Resampling.LANCZOS))

    out_w = used_w + (used_w % 2)
    out_h = used_h + (used_h % 2)
    out = []
    for s in scaled:
        alpha = Image.new("L", (out_w, out_h), 0)
        alpha.paste(s, ((out_w - s.width) // 2, (out_h - s.height) // 2))
        im = Image.new("RGBA", (out_w, out_h), (*color, 255))
        im.putalpha(alpha)
        out.append(im)
    return out, out_w, out_h


def render_curved_day(
    word: str,
    center_deg: float,
    color: tuple[int, int, int],
    font_path: Path,
    r_text: float = 205.0,
    font_px: int = 14,
    tracking_px: float = 1.6,
    draw_underline: bool = False,
    underline_gap: float = 4.0,
    arc_width: float = 2.6,
) -> tuple[Image.Image, float]:
    S = 4
    canvas = Image.new("RGBA", (BG_W * S, BG_H * S), (0, 0, 0, 0))
    font = ImageFont.truetype(str(font_path), font_px * S)
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    tracking = tracking_px * S

    wb = probe.textbbox((0, 0), word, font=font)
    wh = wb[3] - wb[1]
    widths = [probe.textlength(ch, font=font) for ch in word]
    total_w = sum(widths) + tracking * (len(word) - 1)

    r_s = r_text * S
    span_rad = total_w / r_s
    span_deg = math.degrees(span_rad)
    ang = math.radians(center_deg) - span_rad / 2.0

    box = int(max(font_px * S * 2.2, max(widths, default=font_px * S) * 1.8))
    wy_off = (box - wh) / 2.0 - wb[1]

    for ch, cw in zip(word, widths):
        char_ang = ang + (cw / 2.0) / r_s
        tile = Image.new("RGBA", (box, box), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        cb = td.textbbox((0, 0), ch, font=font)
        tx = (box - (cb[2] - cb[0])) / 2.0 - cb[0]
        td.text((tx, wy_off), ch, font=font, fill=(*color, 255))
        rot = tile.rotate(-math.degrees(char_ang), resample=Image.Resampling.BICUBIC)
        px = int(round(CX * S + r_s * math.sin(char_ang) - box / 2.0))
        py = int(round(CY * S - r_s * math.cos(char_ang) - box / 2.0))
        canvas.alpha_composite(rot, (px, py))
        ang += (cw + tracking) / r_s

    if draw_underline:
        dr = ImageDraw.Draw(canvas)
        arc_w = max(1, round(arc_width * S))
        r_baseline = r_s - (wh / 2.0)
        ra = r_baseline - (underline_gap * S) - (arc_w / 2.0)
        a0 = center_deg - (span_deg / 2.0) - 1.2 - 90.0
        a1 = center_deg + (span_deg / 2.0) + 1.2 - 90.0
        dr.arc(
            (CX * S - ra, CY * S - ra, CX * S + ra, CY * S + ra),
            start=a0, end=a1, fill=(*color, 255), width=arc_w,
        )

    return canvas.resize((BG_W, BG_H), Image.Resampling.LANCZOS), span_deg


def render_single_day_pill(word: str, font_path: Path, w: int = 148, h: int = 30) -> Image.Image:
    S = 4
    canvas = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    dr = ImageDraw.Draw(canvas)
    font = ImageFont.truetype(str(font_path), 17 * S)
    b = dr.textbbox((0, 0), word, font=font)
    tw, th = b[2] - b[0], b[3] - b[1]
    dr.text(((w * S - tw) / 2 - b[0], (h * S - th) / 2 - b[1] - 3 * S), word, font=font, fill=(*COL_PURPLE, 255))
    dr.rounded_rectangle(
        (w * S // 2 - tw // 2, h * S - 6 * S, w * S // 2 + tw // 2, h * S - 3 * S),
        radius=2 * S, fill=(*COL_PURPLE, 255),
    )
    return canvas.resize((w, h), Image.Resampling.LANCZOS)


def make_translucent_bubble(diameter: int, fill_rgb: tuple[int, int, int], alpha: int) -> Image.Image:
    """Renders a clean halo-free translucent circle using a separate supersampled alpha mask."""
    S = 4
    mask = Image.new("L", (diameter * S, diameter * S), 0)
    dr = ImageDraw.Draw(mask)
    pad = S
    dr.ellipse((pad, pad, diameter * S - pad - 1, diameter * S - pad - 1), fill=255)
    aa = mask.resize((diameter, diameter), Image.Resampling.LANCZOS)
    clamped = max(32, min(255, int(alpha)))
    if clamped < 255:
        aa = aa.point(lambda v: (v * clamped) // 255)
    im = Image.new("RGBA", (diameter, diameter), (*fill_rgb, 255))
    im.putalpha(aa)
    return im


def fit_font_for_box(font_path: Path, texts: list[str], max_w: int, max_h: int, start_px: int, stroke_w: int = 0):
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    px = start_px
    while px >= 8:
        f = ImageFont.truetype(str(font_path), px)
        if all(
            (b[2] - b[0]) <= max_w and (b[3] - b[1]) <= max_h
            for t in texts
            for b in [probe.textbbox((0, 0), t, font=f, stroke_width=stroke_w)]
        ):
            return f
        px -= 1
    return ImageFont.truetype(str(font_path), 8)


def render_text_sprite(
    text: str,
    w: int,
    h: int,
    font: ImageFont.FreeTypeFont,
    color: tuple[int, int, int],
    align: str = "center",
    stroke_w: int = 0,
) -> Image.Image:
    S = 4
    canvas = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    dr = ImageDraw.Draw(canvas)
    b = dr.textbbox((0, 0), text, font=font, stroke_width=stroke_w)
    tw, th = b[2] - b[0], b[3] - b[1]
    tx = (w * S - tw - 2 * S - b[0]) if align == "right" else ((w * S - tw) / 2.0 - b[0])
    ty = (h * S - th) / 2.0 - b[1]
    dr.text(
        (tx, ty), text, font=font, fill=(*color, 255),
        stroke_width=stroke_w, stroke_fill=(*color, 255) if stroke_w else None,
    )
    return canvas.resize((w, h), Image.Resampling.LANCZOS)


def main() -> None:
    ap = argparse.ArgumentParser(description="Optimized CMF-style dial with smaller translucent purple bubble")
    ap.add_argument("--template", type=Path, default=Path("digital_template.bin"))
    ap.add_argument("--output", type=Path, default=Path("cmf_bubble_wf.bin"))
    ap.add_argument("--preview-dir", type=Path, default=Path("cmf_preview"))
    ap.add_argument("--time-font", type=Path, help="DrukWide TTF/OTF (auto-detected by 'druk')")
    ap.add_argument("--font", type=Path, help="Label font TTF/OTF (auto-detected by 'archivo' then 'ntype')")
    ap.add_argument("--time-fit", choices=("soft", "keep", "stretch"), default="soft")
    ap.add_argument("--digit-size", type=parse_size, default=None, help="Main digit size WxH (default 98x86, or 90x80 with --lite)")
    ap.add_argument("--gap", type=int, default=10, help="Gap in px between stacked digits")
    ap.add_argument("--bubble", choices=("battery", "hr", "none"), default="battery")
    ap.add_argument("--bubble-size", type=int, default=58, help="Translucent bubble diameter in px (default 58)")
    ap.add_argument("--bubble-alpha", type=int, default=185, help="Bubble opacity 32..255 (default 185 = ~73%%)")
    ap.add_argument("--bubble-text", choices=("dark", "white"), default="dark", help="Digit color inside bubble")
    ap.add_argument("--day-radius", type=float, default=205.0)
    ap.add_argument("--day-font-size", type=int, default=14)
    ap.add_argument("--day-tracking", type=float, default=1.6)
    ap.add_argument("--underline-gap", type=float, default=4.0)
    ap.add_argument("--week-start", choices=("sun", "mon"), default="sun")
    ap.add_argument("--weekday-mode", choices=("split", "single"), default="split")
    ap.add_argument("--digit-fmt", choices=("rgba", "rgb565"), default="rgba", help="rgba=proven, rgb565=half digit RAM (experimental)")
    ap.add_argument("--no-leading-zero", action="store_true")
    ap.add_argument("--single-tone-min", action="store_true", help="Share white 0-9 across both minute digits (-200 KB)")
    ap.add_argument("--lite", action="store_true", help="Extra-light preset: 90x80 digits + shared minute sprites (~1.33 MB)")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()

    cwd = Path(".")
    if not args.template.exists():
        raise SystemExit(f"Template not found: {args.template}")
    tmpl = args.template.read_bytes()
    if len(tmpl) < HDR_END:
        raise SystemExit("Template file too short.")

    time_font_path = find_font_file(cwd, args.time_font, ("druk",), "DrukWide time font")
    label_font_path = find_font_file(cwd, args.font, ("archivo", "ntype", "n-type", "n_type"), "Archivo/NType label font")
    print(f"Fonts:    time={time_font_path.name} | labels={label_font_path.name}")

    single_tone_min = args.single_tone_min or args.lite
    target_dw, target_dh = args.digit_size or ((90, 80) if args.lite else (98, 86))

    # --- 1. Centered Tight-Cropped DrukWide Time Digits ---
    crops, max_cw, max_ch = measure_time_font(time_font_path, max(target_dw, target_dh))
    h_digits, dw, dh = build_tight_digit_set(crops, max_cw, max_ch, target_dw, target_dh, COL_PURPLE, args.time_fit)
    m_ones_col = COL_WHITE if single_tone_min else COL_GRAY_MIN
    m_ones, _, _ = build_tight_digit_set(crops, max_cw, max_ch, target_dw, target_dh, m_ones_col, args.time_fit)
    m_tens = m_ones[:6] if single_tone_min else build_tight_digit_set(crops, max_cw, max_ch, target_dw, target_dh, COL_WHITE, args.time_fit)[0][:6]

    gap = max(2, args.gap)
    col1_x = CX - gap // 2 - dw
    col2_x = CX + (gap - gap // 2)
    block_h = 2 * dh + gap
    row1_y = max(84, (BG_H - block_h) // 2)
    row2_y = row1_y + dh + gap

    # --- 2. Background + Tight-Cropped Curved Weekdays ---
    bg_rgba = Image.new("RGBA", (BG_W, BG_H), (*COL_BG, 255))
    week_order = (
        ["SUNDAY", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"]
        if args.week_start == "sun"
        else ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
    )
    active_days = {}
    spans = []
    if args.weekday_mode == "split":
        for name, deg in DAY_LAYOUT:
            gray_layer, span_deg = render_curved_day(
                name, deg, COL_GRAY_DAY, label_font_path,
                r_text=args.day_radius, font_px=args.day_font_size,
                tracking_px=args.day_tracking, draw_underline=False,
            )
            bg_rgba = Image.alpha_composite(bg_rgba, gray_layer)
            spans.append((name, deg, span_deg))

            act_full, _ = render_curved_day(
                name, deg, COL_PURPLE, label_font_path,
                r_text=args.day_radius, font_px=args.day_font_size,
                tracking_px=args.day_tracking, draw_underline=True,
                underline_gap=args.underline_gap, arc_width=2.6,
            )
            x0, y0, cropped = tight_crop_even(act_full)
            active_days[name] = (x0, y0, cropped)

        for (n1, d1, s1), (n2, d2, s2) in zip(spans, spans[1:]):
            gap_px = math.radians((d2 - s2 / 2.0) - (d1 + s1 / 2.0)) * args.day_radius
            if gap_px < 6.0:
                print(f"  [!] Tight weekday gap between {n1} and {n2}: {gap_px:.1f}px")
    else:
        pills = [render_single_day_pill(name, label_font_path) for name in week_order]
        pills = crop_groups_shared_y(pills)[0]
        pw = pills[0].width
        for name, pill in zip(week_order, pills):
            active_days[name] = ((BG_W - pw) // 2, 54, pill)

    bg_rgb = bg_rgba.convert("RGB")

    # --- 3. Smaller Translucent Purple Bubble (Static 01 00 + minimal live digits) ---
    bubble_d = max(44, min(80, args.bubble_size)) & ~1
    bubble_r = bubble_d // 2
    bubble_cx = col2_x + int(round(dw * 0.87))
    bubble_cy = row2_y + int(round(dh * 0.85))
    bubble_x = bubble_cx - bubble_r
    bubble_y = bubble_cy - bubble_r

    bubble_img = make_translucent_bubble(bubble_d, COL_PURPLE, args.bubble_alpha)
    b_txt_col = COL_BUBBLE_DARK if args.bubble_text == "dark" else COL_WHITE
    bd_w = max(12, int(round(bubble_d * 0.25))) & ~1
    bd_h = max(18, int(round(bubble_d * 0.40))) & ~1
    bh_w = max(10, int(round(bubble_d * 0.19))) & ~1
    b_stroke = 3
    b_font = fit_font_for_box(label_font_path, [str(i) for i in range(10)], (bd_w - 1) * 4, (bd_h - 2) * 4, int(bd_h * 0.92) * 4, stroke_w=b_stroke)
    b_digits_raw = [render_text_sprite(str(i), bd_w, bd_h, b_font, b_txt_col, "center", stroke_w=b_stroke) for i in range(10)]
    bh_1_raw = [render_text_sprite("1", bh_w, bd_h, b_font, b_txt_col, "center", stroke_w=b_stroke)]
    b_digits, bh_1_list = crop_groups_shared_y(b_digits_raw, bh_1_raw)
    bh_1_img = bh_1_list[0]
    bd_w, bd_h = b_digits[0].size
    bh_w = bh_1_img.width

    b_y = bubble_cy - bd_h // 2
    b_tens_x = bubble_cx - bd_w
    b_ones_x = bubble_cx
    b_hund_x = b_tens_x - bh_w + 1

    # --- 4. Bottom Date ("DEC 20") tight-cropped on one shared baseline ---
    date_y = min(BG_H - 54, max(392, bubble_y + bubble_d + 16))
    d_stroke = 2
    date_font = fit_font_for_box(label_font_path, MONTHS, 62 * 4, 22 * 4, 20 * 4, stroke_w=d_stroke)
    day_font = fit_font_for_box(label_font_path, [str(i) for i in range(10)], 14 * 4, 22 * 4, 20 * 4, stroke_w=d_stroke)
    use_font = date_font if date_font.size <= day_font.size else day_font
    mon_raw = [render_text_sprite(m, 68, 28, use_font, COL_WHITE, "right", stroke_w=d_stroke) for m in MONTHS]
    day_raw = [render_text_sprite(str(i), 16, 28, use_font, COL_WHITE, "center", stroke_w=d_stroke) for i in range(10)]
    month_imgs, day_imgs = crop_groups_shared_y(mon_raw, day_raw)
    mon_w, _mon_h = month_imgs[0].size
    day_w, _day_h = day_imgs[0].size

    avg_mon_w = sum((im.getbbox()[2] - im.getbbox()[0]) for im in month_imgs if im.getbbox()) / len(month_imgs)
    date_gap = 7
    mon_x = max(0, int(round(CX - mon_w - (date_gap + 2 * day_w - avg_mon_w) / 2.0)))
    day1_x = mon_x + mon_w + date_gap
    day2_x = day1_x + day_w

    # --- 5. Mockup Composite (12:15, SUNDAY underlined, translucent 85% bubble, DEC 20) ---
    comp = bg_rgba.copy()
    wx, wy, wim = active_days["SUNDAY"]
    comp.alpha_composite(wim, (wx, wy))
    comp.alpha_composite(h_digits[1], (col1_x, row1_y))
    comp.alpha_composite(h_digits[2], (col2_x, row1_y))
    comp.alpha_composite(m_tens[1], (col1_x, row2_y))
    comp.alpha_composite(m_ones[5], (col2_x, row2_y))
    if args.bubble != "none":
        comp.alpha_composite(bubble_img, (bubble_x, bubble_y))
        comp.alpha_composite(b_digits[8], (b_tens_x, b_y))
        comp.alpha_composite(b_digits[5], (b_ones_x, b_y))
    comp.alpha_composite(month_imgs[11], (mon_x, date_y))   # DEC
    comp.alpha_composite(day_imgs[2], (day1_x, date_y))
    comp.alpha_composite(day_imgs[0], (day2_x, date_y))

    prev_scaled = comp.convert("RGB").resize((PREV_W, PREV_H), Image.Resampling.LANCZOS)
    pmask = Image.new("L", (PREV_W, PREV_H), 0)
    ImageDraw.Draw(pmask).ellipse((0, 0, PREV_W - 1, PREV_H - 1), fill=255)
    prev_rgb = Image.new("RGB", (PREV_W, PREV_H), (0, 0, 0))
    prev_rgb.paste(prev_scaled, (0, 0), pmask)

    # --- 6. Pack Deduplicated Chunks Sequentially ---
    body = bytearray()
    chunk_cache: dict[tuple, int] = {}
    dedup_hits = 0

    def add_chunk(img: Image.Image, fmt: str) -> int:
        nonlocal dedup_hits
        w, h = img.size
        raw = to_rgb565_le(img) if fmt == "rgb565" else img.convert("RGBA").tobytes()
        key = (fmt, w, h, raw)
        if key in chunk_cache:
            dedup_hits += 1
            return chunk_cache[key]
        rel = len(body)
        if fmt == "rgb565":
            word = (h << 21) | (w << 10) | 0x15
            body.extend(struct.pack("<5I", word, len(raw), rel + 20, 0, word) + raw)
        else:
            word0 = (h << 21) | (w << 10) | 0x04
            word4 = (h << 21) | (w << 10) | 0x08
            body.extend(struct.pack("<5I", word0, len(raw), rel + 20, 0, word4) + raw)
        chunk_cache[key] = rel
        return rel

    def prep_digit(im: Image.Image) -> Image.Image:
        if args.digit_fmt == "rgb565":
            return Image.alpha_composite(Image.new("RGBA", im.size, (*COL_BG, 255)), im).convert("RGB")
        return im

    prev_rel = add_chunk(prev_rgb, "rgb565")
    bg_rel = add_chunk(bg_rgb, "rgb565")
    blank_rel = add_chunk(Image.new("RGBA", (2, 2), (0, 0, 0, 0)), "rgba")

    hour_rels = [add_chunk(prep_digit(im), args.digit_fmt) for im in h_digits]
    h_tens_0_rel = blank_rel if args.no_leading_zero else hour_rels[0]
    mo_rels = [add_chunk(prep_digit(im), args.digit_fmt) for im in m_ones]
    mt_rels = mo_rels[:6] if single_tone_min else [add_chunk(prep_digit(im), args.digit_fmt) for im in m_tens]

    bubble_rel = None
    b_rels, bh_rels = [], []
    if args.bubble != "none":
        bubble_rel = add_chunk(bubble_img, "rgba")
        b_rels = [add_chunk(im, "rgba") for im in b_digits]
        # Battery % hundreds only needs '1' (100%); HR allows 1-2; all other slots reuse 2x2 blank
        bh_1_rel = add_chunk(bh_1_img, "rgba")
        if args.bubble == "battery":
            bh_rels = [blank_rel, bh_1_rel] + [blank_rel] * 8
        else:
            bh_2_img = crop_groups_shared_y(
                b_digits_raw, [render_text_sprite("2", bh_w, b_digits_raw[0].height, b_font, b_txt_col, "center", stroke_w=b_stroke)]
            )[1][0]
            bh_rels = [blank_rel, bh_1_rel, add_chunk(bh_2_img, "rgba")] + [blank_rel] * 7

    day_rels = {name: add_chunk(im, "rgba") for name, (_x, _y, im) in active_days.items()}
    mon_rels = [add_chunk(im, "rgba") for im in month_imgs]
    date_digit_rels = [add_chunk(im, "rgba") for im in day_imgs]

    # --- 7. Rebuild Z-Order Descriptor Table ---
    hdr = bytearray(tmpl[:HDR_END])
    hdr[0x8C:HDR_END] = b"\x00" * (HDR_END - 0x8C)

    elems = [0x01]
    struct.pack_into("<BBHII", hdr, 0x00B4, 0x01, 0x00, 0x0000, prev_rel, bg_rel)
    cursor = 0x00C0

    def add_w01(x: int, y: int, rel: int) -> None:
        nonlocal cursor
        assert cursor + 12 <= HDR_END, "Header descriptor space full"
        elems.append(0x01)
        struct.pack_into("<BBHHHI", hdr, cursor, 0x01, 0x00, x, y, 0, rel)
        cursor += 12

    def add_w06(sub: int, x: int, y: int, ptrs: list[int]) -> None:
        nonlocal cursor
        assert len(ptrs) <= 31, f"Too many frames ({len(ptrs)}) for widget 0x{sub:02x}"
        assert cursor + 132 <= HDR_END, "Header descriptor space full"
        elems.append(0x06)
        struct.pack_into("<BBHHH", hdr, cursor, 0x06, sub, x, y, 0)
        for i, ptr in enumerate(ptrs):
            struct.pack_into("<I", hdr, cursor + 8 + 4 * i, ptr)
        cursor += 132

    # Layer 1: Curved weekdays
    if args.weekday_mode == "split":
        for name in week_order:
            wx, wy, _im = active_days[name]
            ptrs = [blank_rel] * 7
            ptrs[week_order.index(name)] = day_rels[name]
            add_w06(0x1F, wx, wy, ptrs)
    else:
        sx, sy, _im = active_days[week_order[0]]
        add_w06(0x1F, sx, sy, [day_rels[name] for name in week_order])

    # Layer 2: Stacked 12-hour time
    add_w06(0x01, col1_x, row1_y, [h_tens_0_rel, hour_rels[1]])
    add_w06(0x02, col2_x, row1_y, hour_rels)
    add_w06(0x03, col1_x, row2_y, mt_rels[:6])
    add_w06(0x04, col2_x, row2_y, mo_rels)

    # Layer 3: Smaller translucent purple bubble + live digits on top
    if args.bubble != "none":
        add_w01(bubble_x, bubble_y, bubble_rel)
        s_h, s_t, s_o = (0x29, 0x2A, 0x2B) if args.bubble == "battery" else (0x0C, 0x0D, 0x0E)
        add_w06(s_h, b_hund_x, b_y, bh_rels)
        add_w06(s_t, b_tens_x, b_y, b_rels)
        add_w06(s_o, b_ones_x, b_y, b_rels)

    # Layer 4: Bottom date ("DEC 20")
    add_w06(0x07, mon_x, date_y, mon_rels)
    add_w06(0x0A, day1_x, date_y, date_digit_rels[:4] + [blank_rel] * 6)
    add_w06(0x0B, day2_x, date_y, date_digit_rels)

    assert len(elems) <= 40, f"Too many elements ({len(elems)}) for 0x8c table"
    hdr[0x8C:0x8C + len(elems)] = bytes(elems)

    wf = bytes(hdr) + bytes(body)
    args.output.write_bytes(wf)
    crc = crc16_ccitt(wf)

    # --- 8. Save Preview ---
    args.preview_dir.mkdir(parents=True, exist_ok=True)
    bezel = Image.new("RGBA", (BG_W, BG_H), (18, 18, 22, 255))
    bmask = Image.new("L", (BG_W, BG_H), 0)
    ImageDraw.Draw(bmask).ellipse((0, 0, BG_W - 1, BG_H - 1), fill=255)
    Image.composite(comp, bezel, bmask).convert("RGB").save(args.preview_dir / "composite_preview.png")
    prev_rgb.save(args.preview_dir / "preview_280x280.png")

    # Live per-frame sprite overdraw stats
    live_px = 4 * dw * dh + mon_w * month_imgs[0].height + 2 * day_w * day_imgs[0].height
    live_px += active_days["SUNDAY"][2].width * active_days["SUNDAY"][2].height
    if args.bubble != "none":
        live_px += bubble_d * bubble_d + 2 * bd_w * bd_h

    est_sec = len(wf) / 11900.0
    print(f"Built:    {args.output} ({len(wf):,} bytes / {len(wf)/1048576:.2f} MB, ~{est_sec:.0f}s upload)")
    print(f"Memory:   {len(chunk_cache)} unique chunks ({dedup_hits} dedup hits) | live overlay={live_px:,} px/frame ({live_px/(BG_W*BG_H)*100:.1f}% of screen)")
    print(f"Layout:   digits={dw}x{dh} ({args.digit_fmt}) | bubble={bubble_d}px alpha={args.bubble_alpha}/255 ({args.bubble_text}) | date={mon_w}x{month_imgs[0].height}")
    print(f"CRC16:    0x{crc:04x} | Preview: {(args.preview_dir / 'composite_preview.png').resolve()}")

    if args.upload:
        cmd = [
            sys.executable, "upload_wf.py",
            "--send", str(args.output),
            "--f5-hi", "0x06a5",
            "--f6", "0x06a00000",
        ]
        print(f"Running:  {' '.join(cmd)}")
        subprocess.run(cmd, check=True)


if __name__ == "__main__":
    main()