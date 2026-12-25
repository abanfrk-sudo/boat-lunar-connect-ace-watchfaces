import argparse
import struct
from pathlib import Path
from PIL import Image, ImageDraw

HDR_END = 0x0020B4
MIN_DESC_OFF = 0x014A
HOUR_DESC_OFF = 0x0162
CENTER_X = 233
CENTER_Y = 233

def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc

def parse_pivot(text: str) -> tuple[int, int]:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("Use X,Y format (e.g. 6,200)")
    return int(parts[0]), int(parts[1])

def read_hand(buf: bytes, desc_off: int) -> dict:
    x, y, _z0, rel, h, w, _z1, deg, px, py = struct.unpack_from("<HHHIHHHHHH", buf, desc_off)
    start = HDR_END + rel + 20
    raw = buf[start:start + (w * h * 4)]
    return {
        "x": x, "y": y, "rel": rel, "w": w, "h": h,
        "deg": deg, "px": px, "py": py,
        "img": Image.frombytes("RGBA", (w, h), raw),
    }

def make_demo_hands() -> tuple[Image.Image, Image.Image]:
    # Minute hand: 12x232, pivot at (6, 200), cyan + white needle
    min_img = Image.new("RGBA", (12, 232), (0, 0, 0, 0))
    d = ImageDraw.Draw(min_img)
    d.polygon([(6, 4), (9, 32), (8, 224), (4, 224), (3, 32)], fill=(0, 220, 255, 255))
    d.line([(6, 20), (6, 190)], fill=(255, 255, 255, 255), width=2)
    d.ellipse((1, 195, 11, 205), fill=(255, 255, 255, 255))
    d.ellipse((4, 198, 8, 202), fill=(0, 170, 220, 255))

    # Hour hand: 28x112, pivot at (14, 83), amber + white needle
    hour_img = Image.new("RGBA", (28, 112), (0, 0, 0, 0))
    d = ImageDraw.Draw(hour_img)
    d.polygon([(14, 4), (20, 28), (18, 105), (10, 105), (8, 28)], fill=(255, 165, 0, 255))
    d.line([(14, 18), (14, 72)], fill=(255, 255, 255, 255), width=2)
    d.ellipse((7, 76, 21, 90), fill=(255, 255, 255, 255))
    d.ellipse((11, 80, 17, 86), fill=(255, 120, 0, 255))
    return min_img, hour_img

def check_hand_bounds(label: str, w: int, h: int, px: int, py: int) -> tuple[int, int]:
    x, y = CENTER_X - px, CENTER_Y - py
    if not (0 < w < 2048 and 0 < h < 2048):
        raise SystemExit(f"{label}: width/height must be between 1 and 2047 (got {w}x{h})")
    if not (0 <= px < w and 0 <= py < h):
        raise SystemExit(f"{label}: pivot ({px},{py}) must lie inside {w}x{h}")
    if not (0 <= x < 466 and 0 <= y < 466):
        raise SystemExit(f"{label}: top-left ({x},{y}) falls outside 466x466 dial; adjust pivot")
    return x, y

def main():
    ap = argparse.ArgumentParser(description="Replace analog clock hands in a Lunar Connect Ace watch face .bin")
    ap.add_argument("--base", type=Path, help="Input .bin (defaults to custom_wf.bin if present, else watchface_dump.bin)")
    ap.add_argument("--out", type=Path, default=Path("custom_hands_wf.bin"))
    ap.add_argument("--min-hand", type=Path, help="Transparent RGBA PNG for minute hand (points straight UP)")
    ap.add_argument("--hour-hand", type=Path, help="Transparent RGBA PNG for hour hand (points straight UP)")
    ap.add_argument("--min-pivot", type=parse_pivot, help="Minute hand pivot X,Y")
    ap.add_argument("--hour-pivot", type=parse_pivot, help="Hour hand pivot X,Y")
    ap.add_argument("--demo", action="store_true", help="Generate sleek cyan/amber demo hands to test immediately")
    ap.add_argument("--resize", action="store_true", help="Allow PNG dimensions different from the base .bin")
    args = ap.parse_args()

    base_path = args.base or (Path("custom_wf.bin") if Path("custom_wf.bin").exists() else Path("watchface_dump.bin"))
    base = base_path.read_bytes()

    min_info = read_hand(base, MIN_DESC_OFF)
    hour_info = read_hand(base, HOUR_DESC_OFF)

    if args.demo:
        min_img, hour_img = make_demo_hands()
    else:
        min_img = Image.open(args.min_hand).convert("RGBA") if args.min_hand else min_info["img"]
        hour_img = Image.open(args.hour_hand).convert("RGBA") if args.hour_hand else hour_info["img"]

    if not args.resize:
        if min_img.size != (min_info["w"], min_info["h"]):
            raise SystemExit(
                f"Minute hand is {min_img.size}, expected {(min_info['w'], min_info['h'])}. "
                "Match that size or pass --resize."
            )
        if hour_img.size != (hour_info["w"], hour_info["h"]):
            raise SystemExit(
                f"Hour hand is {hour_img.size}, expected {(hour_info['w'], hour_info['h'])}. "
                "Match that size or pass --resize."
            )

    def resolve_pivot(info: dict, img: Image.Image, explicit, label: str) -> tuple[int, int]:
        if explicit is not None:
            return explicit
        if img.size == (info["w"], info["h"]):
            return info["px"], info["py"]
        px = img.width // 2
        py = min(img.height - 1, max(0, round(info["py"] * img.height / info["h"])))
        print(f"Auto-estimated {label} pivot=({px},{py}) — override with --{label}-pivot X,Y if off-center.")
        return px, py

    min_px, min_py = resolve_pivot(min_info, min_img, args.min_pivot, "min")
    hour_px, hour_py = resolve_pivot(hour_info, hour_img, args.hour_pivot, "hour")

    wf = bytearray(base[:HDR_END + min_info["rel"]])

    def append_hand(desc_off: int, label: str, img: Image.Image, px: int, py: int, deg: int):
        w, h = img.size
        x, y = check_hand_bounds(label, w, h, px, py)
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
        print(f"  {label:<6} {w}x{h}  pivot=({px},{py})  pos=({x},{y})  rel=0x{rel:06x}  bytes={len(raw)}")

    append_hand(MIN_DESC_OFF, "minute", min_img, min_px, min_py, min_info["deg"])
    append_hand(HOUR_DESC_OFF, "hour", hour_img, hour_px, hour_py, hour_info["deg"])

    args.out.write_bytes(wf)
    print(f"Base: {base_path} -> Out: {args.out} ({len(wf)} bytes) | crc16_ccitt=0x{crc16_ccitt(wf):04x}")

if __name__ == "__main__":
    main()