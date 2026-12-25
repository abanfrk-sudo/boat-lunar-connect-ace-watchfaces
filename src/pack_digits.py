import argparse
import struct
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

HDR_END = 0x0020B4
DIGIT_TABLE_OFF = 0x00D0
DIGIT_W, DIGIT_H = 20, 44
DIGIT_PIX_BYTES = DIGIT_W * DIGIT_H * 2

DEFAULT_FONTS = [
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\consolab.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    r"C:\Windows\Fonts\impact.ttf",
]

def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc

def parse_color(text: str) -> tuple[int, int, int]:
    s = text.strip().lstrip("#")
    if len(s) != 6:
        raise argparse.ArgumentTypeError(f"Use 6-digit hex color like #00DCFF (got {text!r})")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)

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

def save_sheet(digits: list[Image.Image], path: Path) -> None:
    pad = 4
    sheet = Image.new("RGB", (10 * (DIGIT_W + pad) + pad, DIGIT_H + 2 * pad), (42, 42, 42))
    for i, im in enumerate(digits):
        sheet.paste(im.convert("RGB"), (pad + i * (DIGIT_W + pad), pad))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)

def read_digit_slots(buf: bytes) -> list[int]:
    offsets = struct.unpack_from("<10I", buf, DIGIT_TABLE_OFF)
    px_offsets = []
    for d, rel in enumerate(offsets):
        sub_off = HDR_END + rel
        word0, px_len, data_rel, _z, _word4 = struct.unpack_from("<5I", buf, sub_off)
        w = (word0 >> 10) & 0x7FF
        h = (word0 >> 21) & 0x7FF
        cf = word0 & 0x1F
        if (w, h, px_len, cf) != (DIGIT_W, DIGIT_H, DIGIT_PIX_BYTES, 0x15):
            raise SystemExit(
                f"Unexpected header for digit {d} @0x{sub_off:06x}: "
                f"{w}x{h}, len={px_len}, cf=0x{cf:x}"
            )
        px_off = HDR_END + data_rel
        if px_off != sub_off + 20:
            raise SystemExit(f"Digit {d} data offset mismatch: 0x{px_off:06x} != 0x{sub_off + 20:06x}")
        px_offsets.append(px_off)
    return px_offsets

def pick_font_path(explicit: Path | None) -> str | None:
    if explicit is not None:
        if not explicit.exists():
            raise SystemExit(f"Font file not found: {explicit}")
        return str(explicit)
    for p in DEFAULT_FONTS:
        if Path(p).exists():
            return p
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

    size = target_size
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
        print(f"Using font: {font_path} (fitted size={size}px)")
    else:
        font = ImageFont.load_default()
        print("Warning: no TTF font found, using Pillow default bitmap font.")

    usable_h = DIGIT_H - (4 if accent_bar else 0)
    digits = []
    for d in range(10):
        ch = str(d)
        im = Image.new("RGB", (DIGIT_W, DIGIT_H), bg)
        draw = ImageDraw.Draw(im)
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
    digits = []
    for d in range(10):
        p = folder / f"{d}.png"
        if not p.exists():
            raise SystemExit(f"Missing sprite file: {p}")
        src = Image.open(p).convert("RGBA")
        if src.size != (DIGIT_W, DIGIT_H):
            raise SystemExit(f"{p} is {src.size}, expected ({DIGIT_W}, {DIGIT_H})")
        canvas = Image.new("RGBA", (DIGIT_W, DIGIT_H), (*bg, 255))
        digits.append(Image.alpha_composite(canvas, src).convert("RGB"))
    return digits

def default_base() -> Path:
    for name in ("custom_hands_wf.bin", "custom_wf.bin", "watchface_dump.bin"):
        p = Path(name)
        if p.exists():
            return p
    raise SystemExit("No base .bin found (expected custom_hands_wf.bin, custom_wf.bin, or watchface_dump.bin)")

def main():
    ap = argparse.ArgumentParser(description="Export or replace 20x44 RGB565 digits in a Lunar Connect Ace .bin")
    ap.add_argument("--base", type=Path, help="Input .bin (auto-picks custom_hands_wf.bin if present)")
    ap.add_argument("--out", type=Path, default=Path("custom_full_wf.bin"))
    ap.add_argument("--export", action="store_true", help="Export existing 0.png..9.png and contact sheet")
    ap.add_argument("--demo", action="store_true", help="Render cyan digits with amber underline matching demo hands")
    ap.add_argument("--dir", type=Path, help="Folder containing custom 20x44 PNGs named 0.png .. 9.png")
    ap.add_argument("--font", type=Path, help="Path to a .ttf/.otf font file")
    ap.add_argument("--size", type=int, default=38, help="Starting font size in px (auto-fits inside 20x44)")
    ap.add_argument("--color", type=parse_color, default=(255, 255, 255), help="Digit hex color (default #FFFFFF)")
    ap.add_argument("--bg", type=parse_color, default=(0, 0, 0), help="Background hex color (default #000000)")
    ap.add_argument("--stroke-color", type=parse_color, help="Optional outline hex color")
    ap.add_argument("--stroke-width", type=int, default=0, help="Outline width in px")
    ap.add_argument("--preview", type=Path, default=Path("wf_assets/digits_preview.png"))
    args = ap.parse_args()

    base_path = args.base or default_base()
    wf = bytearray(base_path.read_bytes())
    px_offsets = read_digit_slots(wf)

    if args.export:
        exp_dir = Path("wf_assets/digits_orig")
        exp_dir.mkdir(parents=True, exist_ok=True)
        exported = []
        for d, off in enumerate(px_offsets):
            im = rgb565_le_to_image(bytes(wf[off:off + DIGIT_PIX_BYTES]), DIGIT_W, DIGIT_H)
            im.save(exp_dir / f"{d}.png")
            exported.append(im)
        save_sheet(exported, exp_dir / "digits_sheet.png")
        print(f"Exported 0.png..9.png + digits_sheet.png to {exp_dir.resolve()}")
        return

    if args.dir:
        digits = load_dir_digits(args.dir, args.bg)
    elif args.demo:
        digits = render_font_digits(
            pick_font_path(args.font), args.size,
            fg=(0, 220, 255), bg=args.bg,
            stroke_color=(0, 90, 120), stroke_width=1,
            accent_bar=(255, 165, 0),
        )
    else:
        digits = render_font_digits(
            pick_font_path(args.font), args.size,
            fg=args.color, bg=args.bg,
            stroke_color=args.stroke_color, stroke_width=args.stroke_width,
            accent_bar=None,
        )

    save_sheet(digits, args.preview)
    for d, (off, im) in enumerate(zip(px_offsets, digits)):
        raw = to_rgb565_le(im)
        assert len(raw) == DIGIT_PIX_BYTES
        wf[off:off + DIGIT_PIX_BYTES] = raw

    args.out.write_bytes(wf)
    print(f"Base: {base_path} -> Out: {args.out} ({len(wf)} bytes) | crc16_ccitt=0x{crc16_ccitt(wf):04x}")
    print(f"Preview sheet saved to {args.preview.resolve()}")

if __name__ == "__main__":
    main()