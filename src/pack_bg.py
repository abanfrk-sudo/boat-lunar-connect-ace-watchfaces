import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageOps

TEMPLATE = Path("watchface_dump.bin")
OUT_BIN = Path("custom_wf.bin")
HDR_END = 0x0020B4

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

def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc

def make_test_image() -> Image.Image:
    # Vivid red-to-blue gradient with a white ring to check cropping & colors
    img = Image.new("RGB", (466, 466))
    px = img.load()
    for y in range(466):
        for x in range(466):
            px[x, y] = (int(x * 255 / 465), 40, int(y * 255 / 465))
    ImageDraw.Draw(img).ellipse((8, 8, 458, 458), outline=(255, 255, 255), width=6)
    return img

src = Path(sys.argv[1]) if len(sys.argv) > 1 else None
img = Image.open(src).convert("RGB") if src else make_test_image()

bg = ImageOps.fit(img, (466, 466), method=Image.Resampling.LANCZOS)
prev = ImageOps.fit(img, (280, 280), method=Image.Resampling.LANCZOS)
mask = Image.new("L", (280, 280), 0)
ImageDraw.Draw(mask).ellipse((0, 0, 279, 279), fill=255)
prev_masked = Image.new("RGB", (280, 280), (0, 0, 0))
prev_masked.paste(prev, (0, 0), mask)

prev_px = to_rgb565_le(prev_masked)
bg_px = to_rgb565_le(bg)
assert len(prev_px) == 280 * 280 * 2
assert len(bg_px) == 466 * 466 * 2

wf = bytearray(TEMPLATE.read_bytes())
prev_off = HDR_END + 0x000000 + 20
bg_off = HDR_END + 0x026494 + 20
wf[prev_off:prev_off + len(prev_px)] = prev_px
wf[bg_off:bg_off + len(bg_px)] = bg_px

assert len(wf) == 641044
OUT_BIN.write_bytes(wf)
label = src.name if src else "generated_gradient"
print(f"Packed {label} -> {OUT_BIN} ({len(wf)} bytes) | crc16_ccitt=0x{crc16_ccitt(wf):04x}")